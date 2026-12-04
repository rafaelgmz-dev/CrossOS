"""Arranque del servidor:  python -m server"""
from __future__ import annotations

import socket

import uvicorn

from .config import CONFIG_PATH, FIRST_RUN, settings


def lan_ips() -> list[str]:
    ips = set()
    try:
        import psutil
        for addrs in psutil.net_if_addrs().values():
            for a in addrs:
                if a.family == socket.AF_INET and not a.address.startswith("127."):
                    ips.add(a.address)
    except Exception:
        pass
    return sorted(ips) or ["127.0.0.1"]


def main() -> None:
    scheme = "https" if settings.tls_cert else "http"
    print("=" * 64)
    print(" CrossOS — Servidor central")
    print("=" * 64)
    for ip in lan_ips():
        print(f"  Interfaz web:  {scheme}://{ip}:{settings.port}")
    print(f"  Configuración: {CONFIG_PATH}")
    if FIRST_RUN:
        print("\n  Primera ejecución: se generaron credenciales nuevas")
        print(f"    Usuario administrador : {settings.admin_user}")
        print(f"    Contraseña            : {settings.admin_password}")
        print(f"    Clave de enrolamiento : {settings.enroll_key}")
        print("  (Quedan guardadas en config.json; ahí puedes cambiarlas.)")
    if not settings.tls_cert:
        print("\n  AVISO: TLS desactivado. Ejecuta  python -m server.gen_cert  para cifrar.")
    print("=" * 64)
    uvicorn.run(
        "server.app:app",
        host=settings.host,
        port=settings.port,
        ssl_certfile=settings.tls_cert or None,
        ssl_keyfile=settings.tls_key or None,
        log_level="info",
        ws_max_size=16 * 1024 * 1024,
    )


if __name__ == "__main__":
    main()
