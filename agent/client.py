"""Conexión del agente con el servidor."""
from __future__ import annotations

import asyncio
import json
import logging
import socket
import ssl
from pathlib import Path

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from shared import protocol as P

from . import collectors, transfers

log = logging.getLogger("crossos.agent")


class AuthRejected(Exception):
    """El servidor rechazó el token (equipo revocado o servidor reinstalado)."""


class Agent:
    def __init__(self, home: Path, config: dict, state: dict, save_state) -> None:
        self.home = home
        self.config = config
        self.state = state
        self.save_state = save_state
        self.shared_dir = home / P.SHARED_DIRNAME
        self.received_dir = home / P.RECEIVED_DIRNAME
        for d in (self.shared_dir, self.received_dir):
            d.mkdir(parents=True, exist_ok=True)
        self.server = config["server"].rstrip("/")
        self.ssl_ctx = self._ssl_context()
        self.http = httpx.AsyncClient(base_url=self.server, verify=self.ssl_ctx or True, timeout=30)
        self.sampler = collectors.MetricsSampler()
        self.interval = float(config.get("interval", 5))
        self._send_lock = asyncio.Lock()
        self._tasks: set[asyncio.Task] = set()

    def _ssl_context(self) -> ssl.SSLContext | None:
        if not self.server.startswith("https"):
            return None
        ca = self.config.get("ca_cert")
        ctx = ssl.create_default_context(cafile=ca) if ca else ssl.create_default_context()
        if self.config.get("insecure"):
            log.warning("Verificación TLS desactivada (--insecure): úsalo solo para pruebas")
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        return ctx

    # --- registro -------------------------------------------------------
    async def enroll(self, enroll_key: str) -> None:
        try:
            r = await self.http.post("/api/agents/enroll", json={
                "enroll_key": enroll_key, "machine_id": self.state["machine_id"], "hostname": socket.gethostname()})
        except httpx.ConnectError as exc:
            hint = (" ¿Copiaste el cert.pem del servidor y usaste --ca?"
                    if "CERTIFICATE" in str(exc).upper() else " Revisa la IP, el puerto y el firewall.")
            raise SystemExit(f"No se pudo conectar con {self.server}: {exc}.{hint}")
        if r.status_code == 403:
            raise SystemExit("Clave de enrolamiento incorrecta.")
        r.raise_for_status()
        data = r.json()
        self.state.update(agent_id=data["agent_id"], token=data["token"])
        self.save_state()
        log.info("Equipo registrado con id %s", data["agent_id"])

    # --- ciclo principal ------------------------------------------------
    async def run(self) -> None:
        backoff = 1
        while True:
            try:
                await self._session()
                backoff = 1
            except AuthRejected:
                self.state.pop("token", None)
                self.save_state()
                raise SystemExit("El servidor rechazó este equipo (revocado o servidor nuevo). "
                                 "Vuelve a registrarlo con:  python -m agent --key <clave>")
            except (OSError, ConnectionClosed, InvalidStatus, asyncio.TimeoutError, httpx.HTTPError) as exc:
                log.warning("Sin conexión con el servidor (%s). Reintentando en %ss…", exc.__class__.__name__, backoff)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30)

    async def _session(self) -> None:
        ws_url = self.server.replace("https://", "wss://", 1).replace("http://", "ws://", 1) + "/ws/agent"
        info = await asyncio.to_thread(collectors.system_info, self.home)
        async with connect(ws_url, ssl=self.ssl_ctx, max_size=16 * 1024 * 1024,
                           ping_interval=20, open_timeout=10) as ws:
            self.ws = ws
            await ws.send(P.make_msg(P.HELLO, agent_id=self.state.get("agent_id"),
                                     token=self.state.get("token"), info=info))
            try:
                welcome = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
            except ConnectionClosed as exc:
                if exc.rcvd and exc.rcvd.code == P.CLOSE_AUTH_FAILED:
                    raise AuthRejected() from exc
                raise
            if welcome.get("type") != P.WELCOME:
                raise AuthRejected()
            log.info("Conectado a %s como %s (%s)", self.server, info["hostname"], info["os"]["pretty_name"])
            metrics = asyncio.create_task(self._metrics_loop())
            try:
                await self._receive_loop()
            except ConnectionClosed as exc:
                if exc.rcvd and exc.rcvd.code == P.CLOSE_AUTH_FAILED:
                    raise AuthRejected() from exc
                raise
            finally:
                metrics.cancel()

    async def _send(self, text: str) -> None:
        async with self._send_lock:
            await self.ws.send(text)

    async def _metrics_loop(self) -> None:
        while True:
            data = await asyncio.to_thread(self.sampler.sample)
            await self._send(P.make_msg(P.METRICS, agent_id=self.state["agent_id"], data=data))
            await asyncio.sleep(self.interval)

    async def _receive_loop(self) -> None:
        async for raw in self.ws:
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            mtype = msg.get("type")
            if mtype not in P.AGENT_ALLOWED_REQUESTS:
                log.warning("Solicitud no permitida ignorada: %r", mtype)
                continue
            task = asyncio.create_task(self._handle(mtype, msg))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _handle(self, mtype: str, msg: dict) -> None:
        if mtype in (P.SEND_FILE, P.RECEIVE_FILE):
            stage = "send" if mtype == P.SEND_FILE else "receive"
            try:
                if stage == "send":
                    result = await transfers.send_file(self.http, self.shared_dir, msg)
                else:
                    result = await transfers.receive_file(self.http, self.received_dir, msg)
            except Exception as exc:
                log.exception("Error en transferencia")
                result = {"ok": False, "error": str(exc)}
            await self._send(P.make_msg(P.TRANSFER_RESULT, transfer_id=msg.get("transfer_id"), stage=stage, **result))
            return

        handlers = {
            P.GET_SYSTEM_INFO: lambda: collectors.system_info(self.home),
            P.GET_PROCESSES: collectors.processes,
            P.LIST_SHARED: lambda: collectors.list_shared(self.shared_dir),
        }
        try:
            data = await asyncio.to_thread(handlers[mtype])
            reply = {"ok": True, "data": data}
        except Exception as exc:
            log.exception("Error atendiendo %s", mtype)
            reply = {"ok": False, "error": str(exc)}
        await self._send(P.make_msg(P.RESPONSE, request_id=msg.get("request_id"), **reply))
