"""Arranque del agente:  python -m agent

Primera vez (registro):
    python -m agent --server https://192.168.1.50:8443 --key CLAVE --ca cert.pem

Siguientes veces:
    python -m agent
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from pathlib import Path

from . import AGENT_VERSION, collectors
from .client import Agent


def main() -> None:
    parser = argparse.ArgumentParser(description="Agente CrossOS")
    parser.add_argument("--server", help="URL del servidor, ej. https://192.168.1.50:8443")
    parser.add_argument("--key", help="Clave de enrolamiento (solo la primera vez)")
    parser.add_argument("--ca", help="Ruta al cert.pem del servidor")
    parser.add_argument("--insecure", action="store_true", help="No verificar el certificado (solo pruebas)")
    parser.add_argument("--interval", type=float, help="Segundos entre envíos de métricas (default 5)")
    parser.add_argument("--home", help="Carpeta de trabajo del agente (default ~/CrossOS)")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    home = Path(args.home or os.environ.get("CROSSOS_HOME") or Path.home() / "CrossOS").expanduser()
    agent_dir = home / ".agent"
    agent_dir.mkdir(parents=True, exist_ok=True)
    config_path, state_path = agent_dir / "config.json", agent_dir / "state.json"

    config = json.loads(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
    if args.server:
        config["server"] = args.server
    if args.ca:
        config["ca_cert"] = str(Path(args.ca).expanduser().resolve())
    if args.insecure:
        config["insecure"] = True
    if args.interval:
        config["interval"] = args.interval
    if not config.get("server"):
        sys.exit("Falta la URL del servidor. Usa:  python -m agent --server https://IP:8443 --key CLAVE")
    config_path.write_text(json.dumps(config, indent=2), encoding="utf-8")

    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    state.setdefault("machine_id", collectors.machine_id(home))

    def save_state() -> None:
        state_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
        if os.name == "posix":
            os.chmod(state_path, 0o600)  # el token solo lo puede leer el usuario dueño

    save_state()
    print(f"CrossOS agente {AGENT_VERSION} — {collectors.os_info()['pretty_name']}")
    print(f"  Carpeta compartida: {home / 'compartido'}")
    print(f"  Carpeta de recibidos: {home / 'recibidos'}")

    async def runner() -> None:
        agent = Agent(home, config, state, save_state)
        if args.key or not state.get("token"):
            if not args.key:
                sys.exit("Este equipo no está registrado. Ejecuta con  --key <clave de enrolamiento>")
            await agent.enroll(args.key)  # la clave NO se guarda en disco
        await agent.run()

    try:
        asyncio.run(runner())
    except KeyboardInterrupt:
        print("\nAgente detenido.")


if __name__ == "__main__":
    main()
