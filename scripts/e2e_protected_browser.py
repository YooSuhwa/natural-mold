"""Ephemeral TLS trust for the isolated browser only. Never modify the host trust store."""

from __future__ import annotations

import ipaddress
import secrets
import socket
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from postgres_runner_runtime import (
    OWNER_LABEL,
    OwnedContainer,
    inspect_identity,
    mapped_port,
    run_command,
)

ROOT = Path(__file__).resolve().parents[1]
VERSION = "1.60.0"
IMAGE = f"moldy-protected-browser:{VERSION}"


def issue_certificates(directory: Path, hostname: str = "localhost") -> None:
    directory.mkdir(mode=0o700)
    issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Moldy isolated test")])
    ca = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    server = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(UTC)
    builder = (
        x509.CertificateBuilder()
        .issuer_name(issuer)
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=2))
    )
    root = (
        builder.subject_name(issuer)
        .serial_number(x509.random_serial_number())
        .public_key(ca.public_key())
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(ca, hashes.SHA256())
    )
    leaf = (
        builder.subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)]))
        .serial_number(x509.random_serial_number())
        .public_key(server.public_key())
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
                    x509.DNSName(hostname),
                ]
            ),
            critical=False,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(ca, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    (directory / "ca.crt").write_bytes(root.public_bytes(pem))
    (directory / "server.crt").write_bytes(leaf.public_bytes(pem))
    (directory / "server.key").write_bytes(
        server.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )


def start_browser(owner: OwnedContainer, run_root: Path) -> dict[str, str]:
    directory = run_root / "tls"
    issue_certificates(directory)
    core = ROOT / f"node_modules/.bun/playwright-core@{VERSION}/node_modules/playwright-core"
    if not (core / "cli.js").is_file():
        raise RuntimeError("protected_browser_version_mismatch")
    endpoint = secrets.token_hex(24)
    ca = directory / "ca.crt"
    result = run_command(
        [
            "docker",
            "run",
            "-d",
            "--name",
            owner.name,
            "--label",
            f"{OWNER_LABEL}={owner.owner_token}",
            "--shm-size=1g",
            "--publish",
            "127.0.0.1::3000",
            "--volume",
            f"{ca}:/usr/local/share/ca-certificates/moldy.crt:ro",
            "--volume",
            f"{core}:/pw:ro",
            IMAGE,
            "sh",
            "-ec",
            (
                "update-ca-certificates >/dev/null; "
                "for dir in ~/.pki/nssdb ~/.local/share/pki/nssdb; do "
                'mkdir -p "$dir"; certutil -N --empty-password -d sql:"$dir"; '
                'certutil -A -d sql:"$dir" -t C,, -n moldy '
                "-i /usr/local/share/ca-certificates/moldy.crt; done; "
                "export NODE_EXTRA_CA_CERTS=/usr/local/share/ca-certificates/moldy.crt; "
                f"exec node /pw/cli.js run-server --port 3000 --host 0.0.0.0 --path /{endpoint}"
            ),
        ],
        timeout=180,
    )
    if result.returncode:
        raise RuntimeError("protected_browser_start_failed")
    owner.container_id = result.stdout.strip()
    if inspect_identity(owner.container_id) != (owner.container_id, owner.owner_token):
        raise RuntimeError("protected_browser_ownership_changed")
    port = mapped_port(owner.container_id, 3000)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1) as client:
                client.sendall(b"GET / HTTP/1.0\r\n\r\n")
                if client.recv(12).startswith(b"HTTP/"):
                    return {
                        "E2E_BROWSER_WS": f"ws://127.0.0.1:{port}/{endpoint}",
                        "NODE_EXTRA_CA_CERTS": str(ca),
                    }
        except OSError:
            pass
        time.sleep(0.2)
    raise RuntimeError("protected_browser_not_ready")
