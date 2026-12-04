"""Manejo seguro de nombres de archivo entre Windows y Linux.

Windows y Linux tienen reglas distintas para los nombres de archivo:
- Linux solo prohíbe "/" y el carácter nulo.
- Windows prohíbe  \\ / : * ? " < > |  y los caracteres de control,
  no permite terminar en punto o espacio, y reserva nombres como CON, PRN,
  AUX, NUL, COM1..COM9 y LPT1..LPT9 (con cualquier extensión).

Como un archivo puede viajar de un sistema al otro, aplicamos SIEMPRE las
reglas más estrictas (las de Windows), así el nombre es válido en ambos.
"""
from __future__ import annotations

import re
from pathlib import Path

_FORBIDDEN = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL",
             *(f"COM{i}" for i in range(1, 10)),
             *(f"LPT{i}" for i in range(1, 10))}
MAX_NAME_LEN = 200


def sanitize_filename(name: str) -> str:
    """Convierte cualquier nombre recibido en uno seguro para Windows y Linux.

    Se queda solo con el último componente (descarta rutas como
    "../../etc/passwd" o "C:\\Windows\\x"), reemplaza caracteres prohibidos
    y evita los nombres reservados de Windows.
    """
    # Quedarse con el último componente, sin importar el separador usado.
    name = re.split(r"[\\/]", name or "")[-1]
    name = _FORBIDDEN.sub("_", name)
    name = name.strip().rstrip(". ")
    if name in {"", ".", ".."}:
        name = "archivo"
    stem, dot, ext = name.partition(".")
    if stem.upper() in _RESERVED:
        name = f"_{name}"
    if len(name) > MAX_NAME_LEN:
        p = Path(name)
        suffix = p.suffix[:20]
        name = p.stem[: MAX_NAME_LEN - len(suffix)] + suffix
    return name


def unique_path(directory: Path, name: str) -> Path:
    """Devuelve una ruta que no exista: 'a.txt', 'a (1).txt', 'a (2).txt'..."""
    candidate = directory / name
    if not candidate.exists():
        return candidate
    p = Path(name)
    i = 1
    while True:
        candidate = directory / f"{p.stem} ({i}){p.suffix}"
        if not candidate.exists():
            return candidate
        i += 1


def safe_join(base: Path, name: str) -> Path | None:
    """Une base + name y garantiza que el resultado quede DENTRO de base.

    Devuelve None si el nombre intenta salir de la carpeta (path traversal).
    """
    base = base.resolve()
    target = (base / name).resolve()
    try:
        target.relative_to(base)
    except ValueError:
        return None
    if target == base:
        return None
    return target
