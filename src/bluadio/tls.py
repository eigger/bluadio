"""Create the private key and certificate as one atomic file."""

import hashlib
import os
import ssl
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory


def server_context(directory: Path, expected: str | None) -> tuple[ssl.SSLContext, str]:
    pem = directory / "server.pem"
    if pem.is_symlink():
        raise RuntimeError("Restore the original server.pem as a regular private file.")
    if not pem.exists():
        if expected:
            raise RuntimeError(
                "Missing server.pem. Restore it from your private backup."
            )
        with TemporaryDirectory(dir=directory) as work:
            key = Path(work) / "key"
            cert = Path(work) / "certificate"
            subprocess.run(
                [
                    "openssl",
                    "req",
                    "-x509",
                    "-newkey",
                    "ec",
                    "-pkeyopt",
                    "ec_paramgen_curve:P-256",
                    "-nodes",
                    "-keyout",
                    key,
                    "-out",
                    cert,
                    "-days",
                    "3650",
                    "-subj",
                    "/CN=Bluadio",
                ],
                check=True,
                timeout=20,
                stderr=subprocess.DEVNULL,
            )
            with cert.open("ab") as out:
                os.fchmod(out.fileno(), 0o600)
                out.write(key.read_bytes())
                out.flush()
                os.fsync(out.fileno())
            os.link(cert, pem)
            fd = os.open(directory, os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    info = pem.stat()
    if not pem.is_file() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeError("Restore a private server.pem owned by this user (0600).")
    end = "-----END CERTIFICATE-----"
    der = ssl.PEM_cert_to_DER_cert(pem.read_text().split(end)[0] + end)
    pin = hashlib.sha256(der).hexdigest()
    if expected and expected != pin:
        raise RuntimeError("Certificate changed. Restore the original server.pem.")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(pem)
    return ctx, pin
