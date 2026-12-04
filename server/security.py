"""Autenticación de agentes y del administrador."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time

from fastapi import HTTPException, Request, WebSocket

from .config import settings

SESSION_COOKIE = "crossos_session"


# --- Tokens de agentes ------------------------------------------------------
def new_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    """Los tokens se guardan hasheados: si alguien roba la BD no puede usarlos."""
    return hashlib.sha256(token.encode()).hexdigest()


def tokens_match(token: str, token_hash: str) -> bool:
    return hmac.compare_digest(hash_token(token), token_hash)


# --- Sesión del administrador (cookie firmada con HMAC) ---------------------
def _sign(payload: bytes) -> str:
    return hmac.new(settings.session_secret.encode(), payload, hashlib.sha256).hexdigest()


def create_session(username: str) -> str:
    payload = json.dumps({"u": username, "exp": time.time() + settings.session_hours * 3600}).encode()
    return base64.urlsafe_b64encode(payload).decode() + "." + _sign(payload)


def read_session(token: str | None) -> str | None:
    if not token or "." not in token:
        return None
    b64, sig = token.rsplit(".", 1)
    try:
        payload = base64.urlsafe_b64decode(b64.encode())
    except Exception:
        return None
    if not hmac.compare_digest(_sign(payload), sig):
        return None
    data = json.loads(payload)
    if data.get("exp", 0) < time.time():
        return None
    return data.get("u")


def check_credentials(user: str, password: str) -> bool:
    ok_user = hmac.compare_digest(user.encode(), settings.admin_user.encode())
    ok_pass = hmac.compare_digest(password.encode(), settings.admin_password.encode())
    return ok_user and ok_pass


def require_admin(request: Request) -> str:
    """Dependencia de FastAPI: exige sesión de administrador válida."""
    user = read_session(request.cookies.get(SESSION_COOKIE))
    if not user:
        raise HTTPException(status_code=401, detail="Sesión no válida")
    return user


def ws_admin(ws: WebSocket) -> str | None:
    return read_session(ws.cookies.get(SESSION_COOKIE))
