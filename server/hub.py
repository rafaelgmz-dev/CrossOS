"""Registro en memoria de las conexiones activas.

- Guarda el WebSocket de cada agente conectado.
- Permite hacer "solicitudes" a un agente y esperar su respuesta
  (cada solicitud lleva un request_id; la respuesta lo trae de vuelta).
- Reenvía eventos en vivo a las interfaces web conectadas.
"""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from typing import Any

from fastapi import WebSocket

from shared import protocol as P


class AgentError(Exception):
    """El agente no está conectado, no respondió o respondió con error."""


@dataclass
class AgentConnection:
    agent_id: str
    ws: WebSocket
    connected_at: float = field(default_factory=time.time)
    last_seen: float = field(default_factory=time.time)
    pending: dict[str, asyncio.Future] = field(default_factory=dict)
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def send(self, text: str) -> None:
        async with self.send_lock:
            await self.ws.send_text(text)


class Hub:
    def __init__(self) -> None:
        self.agents: dict[str, AgentConnection] = {}
        self.latest_metrics: dict[str, dict[str, Any]] = {}
        self.ui_clients: set[WebSocket] = set()

    # --- agentes --------------------------------------------------------
    def is_online(self, agent_id: str) -> bool:
        return agent_id in self.agents

    async def register(self, conn: AgentConnection) -> None:
        old = self.agents.get(conn.agent_id)
        if old is not None:
            # El mismo agente se reconectó: cerramos la conexión vieja.
            try:
                await old.ws.close(code=P.CLOSE_REPLACED)
            except Exception:
                pass
            self._fail_pending(old, "Conexión reemplazada")
        self.agents[conn.agent_id] = conn

    def unregister(self, conn: AgentConnection) -> None:
        if self.agents.get(conn.agent_id) is conn:
            del self.agents[conn.agent_id]
        self._fail_pending(conn, "El agente se desconectó")

    @staticmethod
    def _fail_pending(conn: AgentConnection, reason: str) -> None:
        for fut in conn.pending.values():
            if not fut.done():
                fut.set_exception(AgentError(reason))
        conn.pending.clear()

    def resolve(self, conn: AgentConnection, msg: dict[str, Any]) -> None:
        fut = conn.pending.pop(msg.get("request_id", ""), None)
        if fut and not fut.done():
            if msg.get("ok"):
                fut.set_result(msg.get("data"))
            else:
                fut.set_exception(AgentError(msg.get("error") or "Error en el agente"))

    async def request(self, agent_id: str, msg_type: str, timeout: float = 15, **fields) -> Any:
        """Envía una solicitud a un agente y espera su respuesta."""
        conn = self.agents.get(agent_id)
        if conn is None:
            raise AgentError("El equipo no está conectado")
        request_id = P.new_id()
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        conn.pending[request_id] = fut
        try:
            await conn.send(P.make_msg(msg_type, request_id=request_id, **fields))
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            raise AgentError("El equipo no respondió a tiempo")
        finally:
            conn.pending.pop(request_id, None)

    async def notify(self, agent_id: str, msg_type: str, **fields) -> None:
        """Envía un mensaje sin esperar respuesta."""
        conn = self.agents.get(agent_id)
        if conn is None:
            raise AgentError("El equipo no está conectado")
        await conn.send(P.make_msg(msg_type, **fields))

    # --- interfaz web ---------------------------------------------------
    async def broadcast(self, event: str, data: Any) -> None:
        if not self.ui_clients:
            return
        text = json.dumps({"event": event, "data": data})
        dead = []
        for ws in list(self.ui_clients):
            try:
                await ws.send_text(text)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.ui_clients.discard(ws)


hub = Hub()
