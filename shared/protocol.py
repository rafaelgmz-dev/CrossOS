"""Protocolo de mensajes de CrossOS.

Todos los mensajes que viajan por el WebSocket agente <-> servidor son objetos
JSON con un campo "type". Esta lista es CERRADA: el agente ignora cualquier
tipo que no esté aquí, por lo que no existe forma de ejecutar comandos
arbitrarios en un equipo.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

PROTOCOL_VERSION = 1

# --- Agente -> Servidor ---------------------------------------------------
HELLO = "hello"                    # autenticación + información del sistema
METRICS = "metrics"                # métricas periódicas
RESPONSE = "response"              # respuesta a una solicitud del servidor
TRANSFER_RESULT = "transfer_result"  # resultado de recibir/enviar un archivo

# --- Servidor -> Agente ---------------------------------------------------
WELCOME = "welcome"                # autenticación aceptada
GET_SYSTEM_INFO = "get_system_info"
GET_PROCESSES = "get_processes"
LIST_SHARED = "list_shared"        # listar la carpeta compartida
SEND_FILE = "send_file"            # subir un archivo de "compartido" al servidor
RECEIVE_FILE = "receive_file"      # descargar un archivo a "recibidos"

# Solicitudes que el agente acepta (lista blanca)
AGENT_ALLOWED_REQUESTS = {GET_SYSTEM_INFO, GET_PROCESSES, LIST_SHARED, SEND_FILE, RECEIVE_FILE}

# Códigos de cierre del WebSocket
CLOSE_AUTH_FAILED = 4001
CLOSE_REPLACED = 4002

SHARED_DIRNAME = "compartido"
RECEIVED_DIRNAME = "recibidos"
CHUNK_SIZE = 256 * 1024


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id() -> str:
    return uuid.uuid4().hex


def make_msg(msg_type: str, **fields) -> str:
    return json.dumps({"type": msg_type, "ts": now_iso(), **fields})
