"""Aplicación FastAPI: API REST, WebSockets y la interfaz web."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from shared import protocol as P
from shared.filenames import sanitize_filename

from . import db
from .config import settings
from .hub import AgentConnection, AgentError, hub
from .security import (SESSION_COOKIE, check_credentials, create_session, hash_token, new_token,
                       require_admin, tokens_match, ws_admin)

WEB_DIR = Path(__file__).resolve().parent / "web"
BLOB_DIR = settings.data_path / "transfers"
BLOB_DIR.mkdir(parents=True, exist_ok=True)
MAX_BYTES = settings.max_file_mb * 1024 * 1024
TERMINAL = ("completada", "fallida")


# ---------------------------------------------------------------------------
# Tareas de fondo: detectar equipos caídos, limpiar métricas viejas y
# cancelar transferencias que se quedaron colgadas.
# ---------------------------------------------------------------------------
async def housekeeping() -> None:
    tick = 0
    while True:
        await asyncio.sleep(5)
        tick += 1
        now = time.time()
        for conn in list(hub.agents.values()):
            if now - conn.last_seen > settings.offline_after_seconds:
                db.log_event("warn", "Sin señal del equipo; se cierra la conexión", conn.agent_id)
                try:
                    await conn.ws.close()
                except Exception:
                    pass
                hub.unregister(conn)
                await hub.broadcast("agent_offline", {"id": conn.agent_id})
        if tick % 12 == 0:  # cada minuto
            db.execute("DELETE FROM metrics WHERE ts < ?", (now - settings.metrics_retention_hours * 3600,))
            stale = db.query(
                "SELECT id FROM transfers WHERE status NOT IN ('completada','fallida') AND updated_at < ?",
                (now - settings.transfer_timeout_seconds,))
            for t in stale:
                await fail_transfer(t["id"], "Tiempo de espera agotado")


@asynccontextmanager
async def lifespan(app: FastAPI):
    task = asyncio.create_task(housekeeping())
    db.log_event("info", "Servidor iniciado")
    yield
    task.cancel()


app = FastAPI(title="CrossOS", version="1.0", lifespan=lifespan)


# ---------------------------------------------------------------------------
# Modelos de entrada (validación con Pydantic)
# ---------------------------------------------------------------------------
class EnrollIn(BaseModel):
    enroll_key: str = Field(max_length=200)
    machine_id: str = Field(min_length=8, max_length=128)
    hostname: str = Field(max_length=255)


class LoginIn(BaseModel):
    username: str = Field(max_length=100)
    password: str = Field(max_length=200)


class TransferIn(BaseModel):
    src_agent_id: str = Field(max_length=64)
    filename: str = Field(max_length=255)
    dst_agent_id: str = Field(max_length=64)


def client_ip(conn: Request | WebSocket) -> str:
    return conn.client.host if conn.client else "?"


def agent_summary(row: dict[str, Any]) -> dict[str, Any]:
    data = db.agent_public(row)
    data["online"] = hub.is_online(row["id"])
    data["metrics"] = hub.latest_metrics.get(row["id"])
    return data


def get_agent_or_404(agent_id: str) -> dict[str, Any]:
    row = db.query_one("SELECT * FROM agents WHERE id = ?", (agent_id,))
    if not row:
        raise HTTPException(404, "Equipo no encontrado")
    return row


# ---------------------------------------------------------------------------
# Registro (enrolamiento) de agentes
# ---------------------------------------------------------------------------
@app.post("/api/agents/enroll")
async def enroll(body: EnrollIn, request: Request):
    if not hmac.compare_digest(body.enroll_key.encode(), settings.enroll_key.encode()):
        db.log_event("warn", f"Intento de registro con clave inválida desde {client_ip(request)}")
        await asyncio.sleep(1)  # frena intentos de fuerza bruta
        raise HTTPException(403, "Clave de enrolamiento inválida")
    token = new_token()
    existing = db.query_one("SELECT id FROM agents WHERE machine_id = ?", (body.machine_id,))
    if existing:
        agent_id = existing["id"]
        db.execute("UPDATE agents SET token_hash = ?, hostname = ? WHERE id = ?",
                   (hash_token(token), body.hostname, agent_id))
        db.log_event("info", f"Equipo {body.hostname} volvió a registrarse", agent_id)
    else:
        agent_id = P.new_id()[:12]
        db.execute(
            "INSERT INTO agents(id, machine_id, hostname, token_hash, enrolled_at) VALUES (?,?,?,?,?)",
            (agent_id, body.machine_id, body.hostname, hash_token(token), time.time()))
        db.log_event("info", f"Nuevo equipo registrado: {body.hostname}", agent_id)
    return {"agent_id": agent_id, "token": token}


# ---------------------------------------------------------------------------
# WebSocket de los agentes
# ---------------------------------------------------------------------------
@app.websocket("/ws/agent")
async def ws_agent(ws: WebSocket):
    await ws.accept()
    try:
        hello = json.loads(await asyncio.wait_for(ws.receive_text(), timeout=10))
    except Exception:
        await ws.close(code=P.CLOSE_AUTH_FAILED)
        return
    agent_id = str(hello.get("agent_id", ""))
    row = db.query_one("SELECT * FROM agents WHERE id = ?", (agent_id,))
    if hello.get("type") != P.HELLO or not row or not tokens_match(str(hello.get("token", "")), row["token_hash"]):
        db.log_event("warn", f"Conexión de agente rechazada desde {client_ip(ws)}")
        await ws.close(code=P.CLOSE_AUTH_FAILED)
        return

    info = hello.get("info") or {}
    save_system_info(agent_id, info, client_ip(ws))
    conn = AgentConnection(agent_id=agent_id, ws=ws)
    await hub.register(conn)
    await conn.send(P.make_msg(P.WELCOME, agent_id=agent_id, protocol=P.PROTOCOL_VERSION))
    db.log_event("info", "Equipo conectado", agent_id)
    await hub.broadcast("agent_online", agent_summary(get_agent_or_404(agent_id)))

    try:
        while True:
            msg = json.loads(await ws.receive_text())
            conn.last_seen = time.time()
            mtype = msg.get("type")
            if mtype == P.METRICS:
                await handle_metrics(agent_id, msg.get("data") or {})
            elif mtype == P.RESPONSE:
                hub.resolve(conn, msg)
            elif mtype == P.TRANSFER_RESULT:
                await handle_transfer_result(agent_id, msg)
    except (WebSocketDisconnect, RuntimeError):
        pass
    except Exception as exc:  # mensaje malformado, etc.
        db.log_event("error", f"Error en la conexión: {exc}", agent_id)
    finally:
        hub.unregister(conn)
        db.execute("UPDATE agents SET last_seen = ? WHERE id = ?", (conn.last_seen, agent_id))
        if not hub.is_online(agent_id):
            db.log_event("info", "Equipo desconectado", agent_id)
            await hub.broadcast("agent_offline", {"id": agent_id})


def save_system_info(agent_id: str, info: dict, ip: str) -> None:
    os_info = info.get("os") or {}
    db.execute(
        "UPDATE agents SET hostname = COALESCE(?, hostname), os_family = ?, os_name = ?, "
        "info_json = ?, last_seen = ?, last_ip = ? WHERE id = ?",
        (info.get("hostname"), os_info.get("family"), os_info.get("pretty_name"),
         json.dumps(info), time.time(), ip, agent_id))


def _num(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


async def handle_metrics(agent_id: str, data: dict) -> None:
    now = time.time()
    hub.latest_metrics[agent_id] = {**data, "received_at": now}
    ram = data.get("ram") or {}
    net = data.get("net") or {}
    db.execute(
        "INSERT INTO metrics(agent_id, ts, cpu, ram_pct, disk_pct, net_up, net_down) VALUES (?,?,?,?,?,?,?)",
        (agent_id, now, _num(data.get("cpu_percent")), _num(ram.get("percent")),
         _num(data.get("disk_main_percent")), _num(net.get("up_bps")), _num(net.get("down_bps"))))
    db.execute("UPDATE agents SET last_seen = ? WHERE id = ?", (now, agent_id))
    await hub.broadcast("metrics", {"agent_id": agent_id, "data": hub.latest_metrics[agent_id]})


# ---------------------------------------------------------------------------
# Sesión del administrador
# ---------------------------------------------------------------------------
@app.post("/api/login")
async def login(body: LoginIn, request: Request, response: Response):
    if not check_credentials(body.username, body.password):
        db.log_event("warn", f"Inicio de sesión fallido desde {client_ip(request)}")
        await asyncio.sleep(1)
        raise HTTPException(401, "Usuario o contraseña incorrectos")
    response.set_cookie(SESSION_COOKIE, create_session(body.username), httponly=True, samesite="strict",
                        secure=bool(settings.tls_cert), max_age=settings.session_hours * 3600)
    db.log_event("info", f"Inicio de sesión de {body.username} desde {client_ip(request)}")
    return {"username": body.username}


@app.post("/api/logout")
async def logout(response: Response):
    response.delete_cookie(SESSION_COOKIE)
    return {"ok": True}


@app.get("/api/me")
async def me(user: str = Depends(require_admin)):
    return {"username": user}


# ---------------------------------------------------------------------------
# Consulta de equipos
# ---------------------------------------------------------------------------
@app.get("/api/agents")
async def list_agents(_: str = Depends(require_admin)):
    rows = db.query("SELECT * FROM agents ORDER BY hostname")
    return [agent_summary(r) for r in rows]


@app.get("/api/agents/{agent_id}")
async def get_agent(agent_id: str, _: str = Depends(require_admin)):
    return agent_summary(get_agent_or_404(agent_id))


@app.delete("/api/agents/{agent_id}")
async def delete_agent(agent_id: str, user: str = Depends(require_admin)):
    """Revoca un equipo: su token deja de servir y desaparece del panel."""
    row = get_agent_or_404(agent_id)
    conn = hub.agents.get(agent_id)
    db.execute("DELETE FROM agents WHERE id = ?", (agent_id,))
    db.execute("DELETE FROM metrics WHERE agent_id = ?", (agent_id,))
    hub.latest_metrics.pop(agent_id, None)
    if conn:
        try:
            await conn.ws.close(code=P.CLOSE_AUTH_FAILED)
        except Exception:
            pass
        hub.unregister(conn)
    db.log_event("warn", f"{user} revocó el equipo {row['hostname']}", agent_id)
    await hub.broadcast("agent_removed", {"id": agent_id})
    return {"ok": True}


@app.get("/api/agents/{agent_id}/metrics")
async def agent_metrics(agent_id: str, minutes: int = 15, _: str = Depends(require_admin)):
    minutes = max(1, min(minutes, 24 * 60))
    rows = db.query(
        "SELECT ts, cpu, ram_pct, disk_pct, net_up, net_down FROM metrics "
        "WHERE agent_id = ? AND ts >= ? ORDER BY ts", (agent_id, time.time() - minutes * 60))
    return rows


async def ask_agent(agent_id: str, msg_type: str, timeout: float = 20) -> Any:
    get_agent_or_404(agent_id)
    try:
        return await hub.request(agent_id, msg_type, timeout=timeout)
    except AgentError as exc:
        raise HTTPException(503, str(exc))


@app.get("/api/agents/{agent_id}/processes")
async def agent_processes(agent_id: str, _: str = Depends(require_admin)):
    return await ask_agent(agent_id, P.GET_PROCESSES)


@app.get("/api/agents/{agent_id}/shared")
async def agent_shared(agent_id: str, _: str = Depends(require_admin)):
    return await ask_agent(agent_id, P.LIST_SHARED)


@app.post("/api/agents/{agent_id}/refresh")
async def agent_refresh(agent_id: str, request: Request, _: str = Depends(require_admin)):
    info = await ask_agent(agent_id, P.GET_SYSTEM_INFO)
    conn = hub.agents.get(agent_id)
    save_system_info(agent_id, info, client_ip(conn.ws) if conn else "?")
    return agent_summary(get_agent_or_404(agent_id))


@app.get("/api/events")
async def events(limit: int = 50, _: str = Depends(require_admin)):
    limit = max(1, min(limit, 500))
    return db.query(
        "SELECT e.ts, e.level, e.agent_id, e.message, a.hostname FROM events e "
        "LEFT JOIN agents a ON a.id = e.agent_id ORDER BY e.ts DESC LIMIT ?", (limit,))


# ---------------------------------------------------------------------------
# Transferencia de archivos
#
#  Equipo A --(PUT /data)--> Servidor --(GET /data)--> Equipo B
#
#  1. El administrador elige archivo de origen y equipo destino.
#  2. El servidor pide al equipo A que suba el archivo (mensaje send_file)
#     con un token de un solo uso. Mientras se recibe se calcula el SHA-256
#     y se compara con el que calculó A.
#  3. El servidor avisa al equipo B (receive_file) con el hash esperado.
#  4. B descarga, recalcula el SHA-256 y solo guarda el archivo si coincide.
# ---------------------------------------------------------------------------
def transfer_public(row: dict[str, Any]) -> dict[str, Any]:
    hosts = {a["id"]: a["hostname"] for a in db.query("SELECT id, hostname FROM agents")}
    return {
        k: row[k] for k in ("id", "src_agent", "dst_agent", "filename", "size", "sha256", "status",
                            "error", "saved_as", "created_by", "created_at", "updated_at")
    } | {"src_hostname": hosts.get(row["src_agent"]) if row["src_agent"] else "Navegador",
         "dst_hostname": hosts.get(row["dst_agent"], "(eliminado)")}


async def update_transfer(transfer_id: str, **fields) -> dict[str, Any] | None:
    fields["updated_at"] = time.time()
    cols = ", ".join(f"{k} = ?" for k in fields)
    db.execute(f"UPDATE transfers SET {cols} WHERE id = ?", (*fields.values(), transfer_id))
    row = db.query_one("SELECT * FROM transfers WHERE id = ?", (transfer_id,))
    if row:
        await hub.broadcast("transfer", transfer_public(row))
    return row


def blob_path(transfer_id: str) -> Path:
    return BLOB_DIR / f"{transfer_id}.bin"


async def fail_transfer(transfer_id: str, error: str) -> None:
    blob_path(transfer_id).unlink(missing_ok=True)
    await update_transfer(transfer_id, status="fallida", error=error, upload_token=None, download_token=None)
    db.log_event("error", f"Transferencia {transfer_id[:8]} fallida: {error}")


async def deliver(transfer_id: str) -> None:
    """Paso 3: avisar al equipo destino que descargue el archivo."""
    row = db.query_one("SELECT * FROM transfers WHERE id = ?", (transfer_id,))
    token = new_token()
    await update_transfer(transfer_id, status="entregando", download_token=token)
    try:
        await hub.notify(row["dst_agent"], P.RECEIVE_FILE, transfer_id=transfer_id, filename=row["filename"],
                         size=row["size"], sha256=row["sha256"],
                         path=f"/api/transfers/{transfer_id}/data", token=token)
    except AgentError as exc:
        await fail_transfer(transfer_id, f"Destino: {exc}")


@app.get("/api/transfers")
async def list_transfers(limit: int = 100, _: str = Depends(require_admin)):
    rows = db.query("SELECT * FROM transfers ORDER BY created_at DESC LIMIT ?", (max(1, min(limit, 500)),))
    return [transfer_public(r) for r in rows]


@app.post("/api/transfers")
async def create_transfer(body: TransferIn, user: str = Depends(require_admin)):
    """Transferencia de un equipo a otro."""
    src = get_agent_or_404(body.src_agent_id)
    dst = get_agent_or_404(body.dst_agent_id)
    for a in (src, dst):
        if not hub.is_online(a["id"]):
            raise HTTPException(409, f"{a['hostname']} no está conectado")
    transfer_id, token, now = P.new_id(), new_token(), time.time()
    db.execute(
        "INSERT INTO transfers(id, src_agent, dst_agent, filename, status, upload_token, created_by, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (transfer_id, src["id"], dst["id"], body.filename, "pendiente", token, user, now, now))
    db.log_event("info", f"{user} inició transferencia de '{body.filename}': {src['hostname']} → {dst['hostname']}")
    row = await update_transfer(transfer_id)
    try:
        await hub.notify(src["id"], P.SEND_FILE, transfer_id=transfer_id, filename=body.filename,
                         path=f"/api/transfers/{transfer_id}/data", token=token)
    except AgentError as exc:
        await fail_transfer(transfer_id, f"Origen: {exc}")
    return transfer_public(row)


@app.post("/api/transfers/upload")
async def upload_transfer(dst_agent_id: str = Form(...), file: UploadFile = File(...),
                          user: str = Depends(require_admin)):
    """Transferencia desde el navegador del administrador hacia un equipo."""
    dst = get_agent_or_404(dst_agent_id)
    if not hub.is_online(dst["id"]):
        raise HTTPException(409, f"{dst['hostname']} no está conectado")
    transfer_id, now = P.new_id(), time.time()
    filename = sanitize_filename(file.filename or "archivo")
    digest, size = hashlib.sha256(), 0
    with blob_path(transfer_id).open("wb") as out:
        while chunk := await file.read(P.CHUNK_SIZE):
            size += len(chunk)
            if size > MAX_BYTES:
                out.close()
                blob_path(transfer_id).unlink(missing_ok=True)
                raise HTTPException(413, f"El archivo supera {settings.max_file_mb} MB")
            digest.update(chunk)
            out.write(chunk)
    db.execute(
        "INSERT INTO transfers(id, src_agent, dst_agent, filename, size, sha256, status, created_by, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (transfer_id, None, dst["id"], filename, size, digest.hexdigest(), "en_servidor", user, now, now))
    db.log_event("info", f"{user} subió '{filename}' desde el navegador hacia {dst['hostname']}")
    await deliver(transfer_id)
    return transfer_public(db.query_one("SELECT * FROM transfers WHERE id = ?", (transfer_id,)))


def find_by_token(transfer_id: str, column: str, token: str | None) -> dict[str, Any]:
    row = db.query_one("SELECT * FROM transfers WHERE id = ?", (transfer_id,))
    if not row or not token or not row[column] or not hmac.compare_digest(row[column], token):
        raise HTTPException(403, "Transferencia no autorizada")
    return row


@app.put("/api/transfers/{transfer_id}/data")
async def receive_upload(transfer_id: str, request: Request):
    """Paso 2: el equipo de origen sube el contenido del archivo."""
    row = find_by_token(transfer_id, "upload_token", request.headers.get("x-transfer-token"))
    if row["status"] != "pendiente":
        raise HTTPException(409, "La transferencia no está esperando datos")
    await update_transfer(transfer_id, status="subiendo", upload_token=None)  # token de un solo uso
    digest, size = hashlib.sha256(), 0
    try:
        with blob_path(transfer_id).open("wb") as out:
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_BYTES:
                    raise ValueError(f"El archivo supera {settings.max_file_mb} MB")
                digest.update(chunk)
                out.write(chunk)
    except Exception as exc:
        await fail_transfer(transfer_id, f"Error al recibir del origen: {exc}")
        raise HTTPException(400, str(exc))
    sha = digest.hexdigest()
    claimed = (request.headers.get("x-content-sha256") or "").lower()
    if claimed and claimed != sha:
        await fail_transfer(transfer_id, "El SHA-256 no coincide con el calculado por el origen")
        raise HTTPException(422, "Integridad comprometida")
    filename = sanitize_filename(request.headers.get("x-filename") or row["filename"])
    await update_transfer(transfer_id, status="en_servidor", size=size, sha256=sha, filename=filename)
    asyncio.create_task(deliver(transfer_id))
    return {"ok": True, "sha256": sha, "size": size}


@app.get("/api/transfers/{transfer_id}/data")
async def serve_download(transfer_id: str, request: Request):
    """Paso 4: el equipo destino descarga el archivo."""
    row = find_by_token(transfer_id, "download_token", request.headers.get("x-transfer-token"))
    if row["status"] != "entregando" or not blob_path(transfer_id).exists():
        raise HTTPException(409, "El archivo no está disponible")
    return FileResponse(blob_path(transfer_id), media_type="application/octet-stream")


async def handle_transfer_result(agent_id: str, msg: dict) -> None:
    transfer_id = str(msg.get("transfer_id", ""))
    row = db.query_one("SELECT * FROM transfers WHERE id = ?", (transfer_id,))
    if not row or row["status"] in TERMINAL:
        return
    stage = msg.get("stage")
    expected_agent = row["src_agent"] if stage == "send" else row["dst_agent"]
    if agent_id != expected_agent:
        db.log_event("warn", "Un equipo reportó una transferencia que no le corresponde", agent_id)
        return
    if not msg.get("ok"):
        who = "Origen" if stage == "send" else "Destino"
        await fail_transfer(transfer_id, f"{who}: {msg.get('error') or 'error desconocido'}")
        return
    if stage == "receive":
        if (msg.get("sha256") or "").lower() != row["sha256"]:
            await fail_transfer(transfer_id, "El SHA-256 calculado por el destino no coincide")
            return
        blob_path(transfer_id).unlink(missing_ok=True)
        await update_transfer(transfer_id, status="completada", saved_as=msg.get("saved_as"),
                              download_token=None, error=None)
        db.log_event("info", f"Transferencia de '{row['filename']}' completada e íntegra (SHA-256 verificado)",
                     agent_id)


# ---------------------------------------------------------------------------
# WebSocket de la interfaz (actualizaciones en vivo)
# ---------------------------------------------------------------------------
@app.websocket("/ws/ui")
async def ws_ui(ws: WebSocket):
    if not ws_admin(ws):
        await ws.close(code=P.CLOSE_AUTH_FAILED)
        return
    await ws.accept()
    hub.ui_clients.add(ws)
    try:
        while True:
            await ws.receive_text()  # la interfaz no envía nada; solo mantenemos viva la conexión
    except WebSocketDisconnect:
        pass
    finally:
        hub.ui_clients.discard(ws)


# La interfaz web se sirve desde la raíz (debe ir al final).
app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
