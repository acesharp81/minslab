"""Provision local PoC7 runtime logins. Run as the deployment account using its admin .env.
The normal app containers receive one restricted URL, never the provisioning credentials.
"""
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
import os
import secrets
import subprocess

ROOT = Path(__file__).resolve().parents[1]
DIRECTORY = ROOT / ".runtime-db"
GROUPS = ("capture", "api", "watch", "processing")


def provision() -> None:
    os.umask(0o077)
    DIRECTORY.mkdir(mode=0o700, exist_ok=True)
    if DIRECTORY.is_symlink() or DIRECTORY.stat().st_mode & 0o077:
        raise RuntimeError("Private runtime directory required")
    settings = dict(line.split("=", 1) for line in (ROOT / ".env").read_text().splitlines()
                    if line.startswith("DATABASE_URL="))
    base = urlsplit(settings["DATABASE_URL"].strip().strip('"').strip("'"))
    if not base.hostname or not base.path or base.query:
        raise RuntimeError("Check database address and options before provisioning")
    statements = ["BEGIN", "SET LOCAL lock_timeout = '2s'"]
    pending = []
    for group in GROUPS:
        role = "poc07_runtime_" + group
        path = DIRECTORY / (group + ".env")
        creating = not path.exists()
        if creating:
            password = secrets.token_urlsafe(36)
            # Send the SCRAM verifier over stdin. Do not log plaintext passwords.
            import base64
            import hashlib
            import hmac
            salt = os.urandom(16)
            key = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 4096)
            def encode(value: bytes) -> str:
                return base64.b64encode(value).decode()
            stored = hashlib.sha256(hmac.digest(key, b"Client Key", "sha256")).digest()
            server = hmac.digest(key, b"Server Key", "sha256")
            verifier = f"SCRAM-SHA-256$4096:{encode(salt)}${encode(stored)}:{encode(server)}"
            statements.append(f"CREATE ROLE {role} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD '{verifier}'")
            address = base.netloc.rsplit("@", 1)[-1]
            url = urlunsplit((base.scheme, f"{role}:{password}@{address}", base.path, "", ""))
            pending.append((path, f"DATABASE_URL={url}\n"))
        statements.extend([
            f"GRANT USAGE ON SCHEMA public TO {role}",
            f"GRANT SELECT ON schema_migrations TO {role}",
        ])
    sql = (ROOT / "scripts/runtime_permissions.sql").read_text()
    statements.extend([sql, "COMMIT"])
    result = subprocess.run(
        ["sudo", "docker", "exec", "-i", "poc07-national-assembly-db", "sh", "-c",
         'psql -Xq -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"'],
        input=";\n".join(statements) + ";\n", text=True, capture_output=True,
    )
    if result.returncode:
        raise RuntimeError("Role transaction failed. Existing service configuration unchanged")
    for path, content in pending:
        with path.open("x") as stream:
            stream.write(content)
    print("Runtime role grants verified for", ", ".join(GROUPS))


if __name__ == "__main__":
    provision()
