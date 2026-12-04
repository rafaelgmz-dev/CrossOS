"""Genera un certificado TLS autofirmado para el servidor.

Uso:
    python -m server.gen_cert                    # detecta las IPs del equipo
    python -m server.gen_cert --ip 192.168.1.50  # agrega IPs extra

Crea server/certs/cert.pem y server/certs/key.pem y los activa en config.json.
El archivo cert.pem se copia a cada agente para que confíe en el servidor.
"""
from __future__ import annotations

import argparse
import datetime as dt
import ipaddress
import json
import socket

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from .__main__ import lan_ips
from .config import CONFIG_PATH, SERVER_DIR


def main() -> None:
    parser = argparse.ArgumentParser(description="Genera certificado TLS autofirmado")
    parser.add_argument("--ip", action="append", default=[], help="IP adicional (se puede repetir)")
    parser.add_argument("--days", type=int, default=825)
    args = parser.parse_args()

    hostname = socket.gethostname()
    ips = sorted(set(lan_ips() + ["127.0.0.1"] + args.ip))
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"CrossOS {hostname}"),
                      x509.NameAttribute(NameOID.ORGANIZATION_NAME, "CrossOS")])
    san = x509.SubjectAlternativeName(
        [x509.DNSName("localhost"), x509.DNSName(hostname)] + [x509.IPAddress(ipaddress.ip_address(i)) for i in ips])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder()
            .subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(days=args.days))
            .add_extension(san, critical=False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))

    certs = SERVER_DIR / "certs"
    certs.mkdir(exist_ok=True)
    (certs / "key.pem").write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()))
    (certs / "cert.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))

    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    cfg["tls_cert"] = str(certs / "cert.pem")
    cfg["tls_key"] = str(certs / "key.pem")
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")

    print(f"Certificado creado para: localhost, {hostname}, {', '.join(ips)}")
    print(f"  {certs / 'cert.pem'}  <- copia este archivo a cada agente")
    print(f"  {certs / 'key.pem'}   <- NO lo compartas")
    print("TLS activado en config.json. Reinicia el servidor.")


if __name__ == "__main__":
    main()
