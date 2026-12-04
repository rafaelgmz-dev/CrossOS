"""Envío y recepción de archivos con verificación SHA-256."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import shutil
from pathlib import Path

import httpx

from shared import protocol as P
from shared.filenames import safe_join, sanitize_filename, unique_path

log = logging.getLogger("crossos.transfer")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(P.CHUNK_SIZE):
            h.update(chunk)
    return h.hexdigest()


async def _file_chunks(path: Path):
    with path.open("rb") as f:
        while chunk := await asyncio.to_thread(f.read, P.CHUNK_SIZE):
            yield chunk


async def send_file(http: httpx.AsyncClient, shared_dir: Path, msg: dict) -> dict:
    """Sube un archivo de la carpeta compartida al servidor."""
    name = str(msg.get("filename", ""))
    # Solo se pueden enviar archivos que estén DIRECTAMENTE en "compartido".
    path = safe_join(shared_dir, name)
    if path is None or path.parent != shared_dir.resolve() or not path.is_file():
        return {"ok": False, "error": f"'{name}' no existe en la carpeta compartida"}
    digest = await asyncio.to_thread(sha256_file, path)
    log.info("Enviando %s (%d bytes, sha256 %s…)", path.name, path.stat().st_size, digest[:12])
    try:
        r = await http.put(msg["path"], content=_file_chunks(path), timeout=None, headers={
            "X-Transfer-Token": msg["token"], "X-Content-SHA256": digest,
            "X-Filename": path.name, "Content-Type": "application/octet-stream"})
        if r.status_code != 200:
            return {"ok": False, "error": f"El servidor rechazó el archivo ({r.status_code}): {r.text[:200]}"}
    except httpx.HTTPError as exc:
        return {"ok": False, "error": f"Error de red al enviar: {exc}"}
    return {"ok": True, "sha256": digest}


async def receive_file(http: httpx.AsyncClient, received_dir: Path, msg: dict) -> dict:
    """Descarga un archivo, verifica su SHA-256 y lo guarda en "recibidos"."""
    expected = str(msg.get("sha256", "")).lower()
    size = int(msg.get("size") or 0)
    if shutil.disk_usage(received_dir).free < size + 50 * 1024 * 1024:
        return {"ok": False, "error": "Espacio en disco insuficiente en el destino"}

    # Se descarga a un archivo temporal; solo se renombra si el hash coincide.
    tmp = received_dir / f".crossos-{msg['transfer_id']}.part"
    h = hashlib.sha256()
    try:
        async with http.stream("GET", msg["path"], headers={"X-Transfer-Token": msg["token"]}, timeout=None) as r:
            if r.status_code != 200:
                return {"ok": False, "error": f"El servidor no entregó el archivo ({r.status_code})"}
            with tmp.open("wb") as out:
                async for chunk in r.aiter_bytes(P.CHUNK_SIZE):
                    h.update(chunk)
                    await asyncio.to_thread(out.write, chunk)
    except (httpx.HTTPError, OSError) as exc:
        tmp.unlink(missing_ok=True)
        return {"ok": False, "error": f"Error al descargar: {exc}"}

    actual = h.hexdigest()
    if actual != expected:
        tmp.unlink(missing_ok=True)
        log.warning("SHA-256 no coincide: esperado %s, obtenido %s", expected[:12], actual[:12])
        return {"ok": False, "error": "El SHA-256 no coincide: el archivo llegó dañado y se descartó",
                "sha256": actual}

    # Nombre válido en Windows y Linux, y sin sobrescribir archivos existentes
    final = unique_path(received_dir, sanitize_filename(str(msg.get("filename", "archivo"))))
    os.replace(tmp, final)
    log.info("Recibido %s (sha256 verificado)", final)
    return {"ok": True, "sha256": actual, "saved_as": str(final)}
