"""Self-signed TLS certificate generation for local and port-forwarded HTTPS."""

from __future__ import annotations

import datetime as dt
import ipaddress
import socket
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from backend.config import detect_lan_ips


def _build_san_entries(extra_hosts: list[str] | None = None) -> list[x509.GeneralName]:
    """Collect DNS and IP SubjectAlternativeName entries for the certificate."""
    dns_names: set[str] = {"localhost", socket.gethostname()}
    ip_addrs: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = {
        ipaddress.ip_address("127.0.0.1"),
        ipaddress.ip_address("::1"),
    }

    for ip_str in detect_lan_ips():
        try:
            ip_addrs.add(ipaddress.ip_address(ip_str))
        except ValueError:
            pass

    for item in extra_hosts or []:
        cleaned = item.strip()
        if not cleaned:
            continue
        try:
            ip_addrs.add(ipaddress.ip_address(cleaned))
        except ValueError:
            dns_names.add(cleaned)

    entries: list[x509.GeneralName] = [x509.DNSName(name) for name in sorted(dns_names)]
    entries.extend(x509.IPAddress(addr) for addr in sorted(ip_addrs, key=str))
    return entries


def ensure_self_signed_cert(
    cert_path: Path,
    key_path: Path,
    extra_hosts: list[str] | None = None,
    force_regenerate: bool = False,
) -> tuple[Path, Path]:
    """Generate a self-signed RSA X.509 certificate if missing."""
    if not force_regenerate and cert_path.exists() and key_path.exists():
        return cert_path, key_path

    cert_path.parent.mkdir(parents=True, exist_ok=True)
    key_path.parent.mkdir(parents=True, exist_ok=True)

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.COUNTRY_NAME, "HU"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Citera RPG Soundscape"),
            x509.NameAttribute(NameOID.COMMON_NAME, "Citera Local Server"),
        ]
    )

    now = dt.datetime.now(dt.timezone.utc)
    san = x509.SubjectAlternativeName(_build_san_entries(extra_hosts))

    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=825))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(san, critical=False)
        .sign(private_key, hashes.SHA256())
    )

    key_bytes = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    cert_bytes = cert.public_bytes(serialization.Encoding.PEM)

    key_path.write_bytes(key_bytes)
    cert_path.write_bytes(cert_bytes)
    return cert_path, key_path
