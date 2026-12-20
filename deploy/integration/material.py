"""Local-only bootstrap material. Publish the complete bundle atomically."""

import os
import secrets
import subprocess
import tempfile
from pathlib import Path
from uuid import uuid4

from errors import StandError


def prepare(runtime: Path) -> None:
    if runtime.exists():
        # A partially restored bundle must never rotate credentials on a restart.
        required = ["instance", "ca.crt", "job", "producer", "consumer"]
        required += [
            f"{s}/{f}"
            for s in ("postgres", "rabbitmq")
            for f in ("password", "ca.crt", "server.key", "server.crt")
        ]
        if runtime.is_symlink() or not all((runtime / f).is_file() for f in required):
            raise StandError("Incomplete stand material. Restore its original bundle.")
        return

    def openssl(*args):
        subprocess.run(["openssl", *args], cwd=stage, capture_output=True, check=True, timeout=60)

    # The directory stays private even if the caller has a permissive umask.
    with tempfile.TemporaryDirectory(prefix=".runtime-", dir=runtime.parent) as tmp:
        stage = Path(tmp)
        bundle = stage / "bundle"
        bundle.mkdir(mode=0o700)
        (bundle / "instance").write_text(uuid4().hex)
        for role in ("job", "producer", "consumer"):
            (bundle / role).write_text(secrets.token_hex(32))
        openssl(
            "req",
            "-x509",
            "-newkey",
            "rsa:3072",
            "-nodes",
            "-sha256",
            "-days",
            "730",
            "-subj",
            "/CN=Kube Advisor integration CA",
            "-addext",
            "basicConstraints=critical,CA:TRUE",
            "-addext",
            "keyUsage=critical,keyCertSign,cRLSign",
            "-keyout",
            "ca.key",
            "-out",
            "bundle/ca.crt",
        )
        for service in ("postgres", "rabbitmq"):
            dest = bundle / service
            dest.mkdir(mode=0o700)
            (dest / "password").write_text(secrets.token_hex(32))
            (dest / "ca.crt").write_bytes((bundle / "ca.crt").read_bytes())
            (stage / "ext").write_text(
                "basicConstraints=critical,CA:FALSE\nextendedKeyUsage=serverAuth\n"
                "keyUsage=critical,digitalSignature,keyEncipherment\n"
                f"subjectAltName=IP:127.0.0.1,DNS:localhost,DNS:{service}\n"
            )
            openssl(
                "req",
                "-new",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-subj",
                f"/CN={service}",
                "-keyout",
                str(dest / "server.key"),
                "-out",
                "server.csr",
            )
            openssl(
                "x509",
                "-req",
                "-in",
                "server.csr",
                "-CA",
                "bundle/ca.crt",
                "-CAkey",
                "ca.key",
                "-CAcreateserial",
                "-extfile",
                "ext",
                "-days",
                "365",
                "-sha256",
                "-out",
                str(dest / "server.crt"),
            )
        for f in bundle.rglob("*"):
            if f.is_file():
                os.chmod(f, 0o600)
        bundle.rename(runtime)
