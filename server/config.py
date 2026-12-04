"""Configuración del servidor.

La primera vez que se ejecuta se crea server/config.json con valores
aleatorios (clave de enrolamiento, contraseña del administrador y secreto de
sesión) y se imprimen en consola. Después se pueden editar a mano.
"""
from __future__ import annotations

import json
import secrets
from dataclasses import asdict, dataclass, field
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parent
CONFIG_PATH = SERVER_DIR / "config.json"


@dataclass
class Settings:
    host: str = "0.0.0.0"
    port: int = 8443
    enroll_key: str = field(default_factory=lambda: secrets.token_urlsafe(18))
    admin_user: str = "admin"
    admin_password: str = field(default_factory=lambda: secrets.token_urlsafe(9))
    session_secret: str = field(default_factory=lambda: secrets.token_hex(32))
    session_hours: int = 12
    data_dir: str = str(SERVER_DIR / "data")
    tls_cert: str = ""           # ruta a cert.pem (vacío = HTTP sin cifrar)
    tls_key: str = ""            # ruta a key.pem
    offline_after_seconds: int = 20
    metrics_retention_hours: int = 24
    max_file_mb: int = 1024
    transfer_timeout_seconds: int = 900

    @property
    def data_path(self) -> Path:
        p = Path(self.data_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p


def load_settings() -> tuple[Settings, bool]:
    """Devuelve (settings, creado_por_primera_vez)."""
    if CONFIG_PATH.exists():
        raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        known = {k: v for k, v in raw.items() if k in Settings.__dataclass_fields__}
        s = Settings(**known)
        # Completa campos nuevos que no estuvieran en un config viejo
        CONFIG_PATH.write_text(json.dumps(asdict(s), indent=2), encoding="utf-8")
        return s, False
    s = Settings()
    CONFIG_PATH.write_text(json.dumps(asdict(s), indent=2), encoding="utf-8")
    return s, True


settings, FIRST_RUN = load_settings()
