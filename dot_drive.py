"""Pull only immutable Dot JSON bytes. The Drive identity never receives the site token."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import logging
import os
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
from pydantic import ValidationError

import dot_store
from dot_web import MAX_BYTES, parse_json
from env_utils import load_project_env

ROOT = Path(__file__).resolve().parent / "data" / "dot-drive"
DRIVE = "https://www.googleapis.com/drive/v3/files"
INGRESS = "https://www.minslab.kr/api/v1/dot/reports"
SCOPE = "https://www.googleapis.com/auth/drive.readonly"
NAME = re.compile(r"([a-z0-9]+(?:-[a-z0-9]+)*)-(\d{4}-\d\d-\d\d)-r([1-9]\d{0,9})\.json")
IDENT = re.compile(r"[A-Za-z0-9_-]{10,180}")
PROJECT = re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]")
LOG = logging.getLogger("dot-drive")
BATCH = 40


class Problem(Exception):
    def __init__(self, code, *, retry=True):
        self.code = code
        self.retry = retry
        super().__init__(code)


def now():
    return int(time.time())


def folder_id():
    value = os.getenv("DOT_DRIVE_FOLDER_ID", "")
    if not IDENT.fullmatch(value):
        raise Problem("folder_not_configured")
    return value


def folder_url():
    return "https://drive.google.com/drive/folders/" + folder_id()


def folder_qr():
    # Generate the QR locally. Only the fixed folder URL belongs in it.
    import qrcode
    from qrcode.image.svg import SvgPathImage

    qr = qrcode.QRCode(border=4)
    qr.add_data(folder_url())
    return qr.make_image(image_factory=SvgPathImage).to_string()


def service_name():
    cert = (ROOT / "public.pem").read_bytes()
    return "minslab-dot-" + hashlib.sha256(cert).hexdigest()[:10]


def email(project):
    if not PROJECT.fullmatch(project):
        raise Problem("invalid_project")
    return f"{service_name()}@{project}.iam.gserviceaccount.com"


def setup_instructions():
    """Only the X.509 public certificate may enter this response."""
    from cryptography import x509
    from cryptography.hazmat.primitives.serialization import Encoding

    cert = x509.load_pem_x509_certificate((ROOT / "public.pem").read_bytes())
    pem = cert.public_bytes(Encoding.PEM).decode().strip()
    name = service_name()
    return {
        "expires_at": cert.not_valid_after_utc.isoformat(),
        "name": name,
        "script": f"""(
set -euo pipefail
PROJECT="$(gcloud config get-value project 2>/dev/null)"
if [[ -z "$PROJECT" || "$PROJECT" == "(unset)" ]]; then
  read -r -p "Google Cloud 프로젝트 ID를 입력하세요. " PROJECT </dev/tty
fi
if [[ ! "$PROJECT" =~ ^[a-z][a-z0-9-]{{4,28}}[a-z0-9]$ ]]; then
  echo "먼저 Google Cloud 프로젝트를 선택하세요."
  exit 1
fi
ACCOUNT="{name}@$PROJECT.iam.gserviceaccount.com"
echo "프로젝트 $PROJECT / 서비스 계정 $ACCOUNT"
gcloud services enable drive.googleapis.com iam.googleapis.com --project="$PROJECT"
if ! gcloud iam service-accounts describe "$ACCOUNT" --project="$PROJECT" >/dev/null 2>&1; then
  gcloud iam service-accounts create {name} --display-name="MinsLab Dot Outbox Reader" --project="$PROJECT"
  sleep 8
fi
CERT="$(mktemp)"
trap 'rm -f "$CERT"' EXIT
cat >"$CERT" <<'MINSLAB_CERT'
{pem}
MINSLAB_CERT
gcloud iam service-accounts keys upload "$CERT" --iam-account="$ACCOUNT" --project="$PROJECT"
echo "Drive 폴더에 뷰어로 추가할 주소"
echo "$ACCOUNT"
)""",
    }


def access_token(project):
    from google.auth.exceptions import GoogleAuthError
    from google.auth.transport.requests import Request
    from google.oauth2 import service_account

    account = email(project)
    key = ROOT / "private.pem"
    if key.is_symlink() or not key.is_file() or key.stat().st_mode & 0o077:
        raise Problem("private_key_unavailable")
    try:
        creds = service_account.Credentials.from_service_account_info(
            {
                "client_email": account,
                "private_key": key.read_text(),
                "token_uri": "https://oauth2.googleapis.com/token",
                "type": "service_account",
            },
            scopes=[SCOPE],
        )
        creds.refresh(Request())
        if not creds.token:
            raise Problem("authentication_failed")
        return creds.token
    except (ValueError, GoogleAuthError, OSError):
        raise Problem("authentication_failed") from None


class Drive:
    def __init__(self, client, token, folder):
        self.client = client
        self.headers = {"Authorization": "Bearer " + token}
        self.folder = folder

    def get(self, path, params):
        try:
            r = self.client.get(DRIVE + path, params=params, headers=self.headers)
            if r.status_code == 404 and path == "/" + self.folder:
                raise Problem("awaiting_share")
            if r.status_code in (401, 403, 404):
                raise Problem("check_folder_access")
            r.raise_for_status()
            return r.json()
        except (httpx.HTTPError, ValueError):
            raise Problem("drive_unavailable") from None

    def verify(self):
        obj = self.get(
            "/" + self.folder,
            {
                "fields": "id,mimeType,trashed,capabilities(canAddChildren,canEdit,canListChildren,canShare),permissions(type,role)"
            },
        )
        caps = obj.get("capabilities", {})
        if (
            obj.get("id") != self.folder
            or obj.get("trashed")
            or obj.get("mimeType") != "application/vnd.google-apps.folder"
            or not caps.get("canListChildren")
        ):
            raise Problem("check_folder_access")
        if (
            caps.get("canAddChildren") is not False
            or caps.get("canEdit") is not False
            or caps.get("canShare")
        ):
            raise Problem("reader_only")
        if any(p.get("type") in ("domain", "anyone") for p in obj.get("permissions", [])):
            raise Problem("broad_sharing")

    def files(self):
        params = {
            "q": f"'{self.folder}' in parents and trashed = false",
            "fields": "nextPageToken,incompleteSearch,files(id,name,mimeType,parents,trashed,size,sha256Checksum,version)",
            "pageSize": 1000,
            "spaces": "drive",
        }
        seen = set()
        while True:
            obj = self.get("", params)
            if obj.get("incompleteSearch"):
                raise Problem("incomplete_listing")
            for item in obj.get("files", []):
                if (
                    self.folder in item.get("parents", [])
                    and not item.get("trashed")
                    and IDENT.fullmatch(item.get("id", ""))
                    and item.get("name", "").lower().endswith(".json")
                    and not item.get("mimeType", "").startswith("application/vnd.google-apps.")
                ):
                    yield item
            page = obj.get("nextPageToken")
            if not page:
                return
            if page in seen:
                raise Problem("incomplete_listing")
            seen.add(page)
            params["pageToken"] = page

    def read(self, item):
        if int(item.get("size", 0)) > MAX_BYTES:
            raise Problem("body_too_large", retry=False)
        if not re.fullmatch(r"[0-9a-f]{64}", item.get("sha256Checksum", "")):
            raise Problem("checksum_pending")
        raw = bytearray()
        try:
            with self.client.stream(
                "GET", DRIVE + "/" + item["id"], params={"alt": "media"}, headers=self.headers
            ) as response:
                response.raise_for_status()
                for block in response.iter_bytes():
                    raw.extend(block)
                    if len(raw) > MAX_BYTES:
                        raise Problem("body_too_large", retry=False)
        except httpx.HTTPError:
            raise Problem("download_failed") from None
        if hashlib.sha256(raw).hexdigest() != item["sha256Checksum"]:
            raise Problem("file_changed")
        return bytes(raw)


def validate(name, raw):
    if len(raw) > MAX_BYTES:
        raise Problem("body_too_large", retry=False)
    parts = NAME.fullmatch(name)
    if not parts:
        raise Problem("filename_invalid", retry=False)
    try:
        body = parse_json(raw)
        if body.get("status") != "draft":
            raise Problem("draft_required", retry=False)
        report = dot_store.Report.model_validate(body)
    except (ValidationError, ValueError, OverflowError, dot_store.Failure):
        raise Problem("invalid_report", retry=False) from None
    if (report.category, report.report_date, str(report.source_revision)) != parts.groups():
        raise Problem("filename_mismatch", retry=False)
    return report


SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(
 id INTEGER PRIMARY KEY CHECK(id=1), project TEXT, started INTEGER, finished INTEGER,
 last_success INTEGER, status TEXT DEFAULT 'waiting', found INTEGER DEFAULT 0);
INSERT OR IGNORE INTO settings(id) VALUES(1);
CREATE TABLE IF NOT EXISTS jobs(
 id INTEGER PRIMARY KEY, folder TEXT NOT NULL, file_id TEXT NOT NULL, drive_version TEXT NOT NULL,
 name TEXT NOT NULL, sha256 TEXT, report_key TEXT, revision INTEGER, payload BLOB,
 status TEXT NOT NULL DEFAULT 'queued', attempts INTEGER NOT NULL DEFAULT 0,
 retry_at INTEGER DEFAULT 0, updated INTEGER NOT NULL, result TEXT, report_id TEXT, request_id TEXT,
 UNIQUE(folder,file_id,drive_version));
CREATE INDEX IF NOT EXISTS job_due ON jobs(folder,status,retry_at);
CREATE INDEX IF NOT EXISTS job_report ON jobs(report_key,revision);
CREATE TABLE IF NOT EXISTS attempts(
 id INTEGER PRIMARY KEY, job INTEGER NOT NULL REFERENCES jobs(id), at INTEGER NOT NULL,
 status TEXT NOT NULL, result TEXT NOT NULL, request_id TEXT, report_id TEXT);
"""


@contextmanager
def database():
    ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = ROOT / "queue.sqlite3"
    if not path.exists():
        path.touch(mode=0o600, exist_ok=True)
    con = sqlite3.connect(path, timeout=8, isolation_level=None)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA foreign_keys=ON")
        if not con.execute("PRAGMA user_version").fetchone()[0]:
            con.execute("PRAGMA journal_mode=WAL")
            con.executescript(SCHEMA + "PRAGMA user_version=1;")
        yield con
    finally:
        con.close()


def record(db, job, state, reason, request_id=None, report_id=None):
    delay = min(3600, 300 * (2 ** min(job["attempts"], 4)))
    due = now() + delay if state == "retry" else None
    db.execute("BEGIN IMMEDIATE")
    try:
        db.execute(
            """UPDATE jobs SET attempts=attempts+1,status=?,result=?,retry_at=?,updated=?,
            request_id=?,report_id=?,payload=CASE WHEN ?='done' THEN NULL ELSE payload END WHERE id=?""",
            (state, reason, due, now(), request_id, report_id, state, job["id"]),
        )
        db.execute(
            "INSERT INTO attempts(job,at,status,result,request_id,report_id) VALUES(?,?,?,?,?,?)",
            (job["id"], now(), state, reason, request_id, report_id),
        )
        db.commit()
    except BaseException:
        db.rollback()
        raise


def enqueue(db, drive):
    items = list(drive.files())
    rows = []
    for item in items:
        v = str(item.get("version") or item.get("sha256Checksum") or "")
        if not v:
            raise Problem("missing_version")
        rows.append((drive.folder, item["id"], v, item["name"], item.get("sha256Checksum"), now()))
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.executemany(
            """INSERT INTO jobs(folder,file_id,drive_version,name,sha256,updated)
                      VALUES(?,?,?,?,?,?) ON CONFLICT(folder,file_id,drive_version) DO NOTHING""",
            rows,
        )
    return {(f["id"], str(f.get("version") or f.get("sha256Checksum"))): f for f in items}


def send(client, token, raw, report):
    if not token or len(token) < 32:
        raise Problem("ingress_not_configured")
    try:
        response = client.post(
            INGRESS,
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json; charset=utf-8"},
            content=raw,
        )
        data = response.json()
        if not isinstance(data, dict):
            raise Problem("api_response_invalid")
    except (httpx.HTTPError, ValueError):
        raise Problem("api_unavailable") from None
    rid = data.get("request_id")
    if not isinstance(rid, str) or not re.fullmatch(r"[a-f0-9]{32}", rid):
        raise Problem("api_response_invalid")
    code = response.status_code
    if code not in (200, 201):
        known = {
            "revision_conflict",
            "category_name_conflict",
            "category_code_conflict",
            "stale_revision",
            "invalid_fields",
            "category_name_required",
            "invalid_token",
            "rate_limited",
            "storage_unavailable",
        }
        reason = data.get("error")
        state = "retry" if code in (401, 403, 408, 425, 429) or code >= 500 else "error"
        return state, reason if reason in known else f"http_{code}", rid, None
    if (
        data.get("report_key") != report.report_key
        or data.get("source_revision") != report.source_revision
        or data.get("result") not in ("created", "corrected", "duplicate")
        or not re.fullmatch(r"r_[a-f0-9]{32}", str(data.get("id", "")))
        or data.get("result") != "duplicate"
        and data.get("status") != "draft"
    ):
        raise Problem("api_response_invalid")
    return "done", data["result"], rid, data["id"]


def process(db, drive, client, token):
    items = enqueue(db, drive)
    due = db.execute(
        """SELECT id,name,updated FROM jobs WHERE folder=? AND status IN ('queued','retry')
                   AND retry_at<=? ORDER BY retry_at, id""",
        (drive.folder, now()),
    ).fetchall()

    def order(row):
        parts = NAME.fullmatch(row["name"])
        return (parts[2], parts[1], int(parts[3]), row["id"]) if parts else ("", "", 0, row["id"])

    for index in sorted(due[:BATCH], key=order):
        job = db.execute("SELECT * FROM jobs WHERE id=?", (index["id"],)).fetchone()
        raw = job["payload"]
        try:
            if raw is None:
                item = items.get((job["file_id"], job["drive_version"]))
                if not item:
                    record(db, job, "skipped", "replaced_or_removed")
                    continue
                if not NAME.fullmatch(job["name"]):
                    raise Problem("filename_invalid", retry=False)
                raw = drive.read(item)
            digest = hashlib.sha256(raw).hexdigest()
            if job["sha256"] and digest != job["sha256"]:
                raise Problem("file_changed")
            report = validate(job["name"], raw)
            # Commit original validated bytes before first dispatch. An interrupted run can safely replay.
            if job["payload"] is None:
                db.execute(
                    "UPDATE jobs SET payload=?,sha256=?,report_key=?,revision=? WHERE id=?",
                    (raw, digest, report.report_key, report.source_revision, job["id"]),
                )
            if report.source_revision > 1:
                with dot_store.connection() as archive:
                    prior = archive.execute(
                        """SELECT 1 FROM reports r JOIN versions v USING(id)
                         WHERE r.report_key=? AND v.revision IS NOT NULL AND v.revision<? LIMIT 1""",
                        (report.report_key, report.source_revision),
                    ).fetchone()
                if not prior:
                    raise Problem("waiting_for_original")
            # The existing API owns the transactional (report_key, source_revision) comparison.
            state, result, req, rid = send(client, token, raw, report)
            if state == "done" and os.getenv("DOT_DRIVE_AUTO_PUBLISH") == "1":
                dot_store.publish_drive_version(rid, report.source_revision, req)
            record(db, job, state, result, req, rid)
            if result in ("rate_limited", "invalid_token"):
                break
        except Problem as exc:
            record(db, job, "retry" if exc.retry else "error", exc.code)
    return len(items)


def status():
    with database() as db:
        config = dict(db.execute("SELECT * FROM settings WHERE id=1").fetchone())
        folder = os.getenv("DOT_DRIVE_FOLDER_ID", "")
        config.update(folder=folder, token_from_env=bool(os.getenv("DOT_REPORT_TOKEN")))
        config["auto_publish"] = os.getenv("DOT_DRIVE_AUTO_PUBLISH") == "1"
        if IDENT.fullmatch(folder):
            config["folder_url"] = folder_url()
        if config["project"]:
            config["account"] = email(config["project"])
        config["counts"] = {
            r[0]: r[1]
            for r in db.execute("SELECT status,count(*) FROM jobs WHERE folder=? GROUP BY status", (folder,))
        }
        config["jobs"] = [
            dict(x)
            for x in db.execute(
                """SELECT id,file_id,drive_version,name,sha256,report_key,revision,
            status,attempts,retry_at,updated,result,report_id,request_id FROM jobs WHERE folder=?
            ORDER BY status IN ('error','retry') DESC,updated DESC,id DESC LIMIT 80""",
                (folder,),
            )
        ]
    if (ROOT / "public.pem").is_file():
        config["setup"] = setup_instructions()
    return config


def configure(body):
    if set(body) == {"retry"} and type(body["retry"]) is int:
        with database() as db:
            changed = db.execute(
                """UPDATE jobs SET retry_at=0,status='queued',updated=?
                    WHERE id=? AND folder=? AND status IN ('error','retry')""",
                (now(), body["retry"], folder_id()),
            )
            if not changed.rowcount:
                raise Problem("not_retryable")
        return {"queued": True}
    if set(body) != {"project"} or not isinstance(body["project"], str):
        raise Problem("invalid_project")
    project = body["project"].strip()
    # Restrict to the dedicated account corresponding to this server's public certificate.
    folder = folder_id()
    with httpx.Client(timeout=12, trust_env=False, follow_redirects=False) as client:
        drive = Drive(client, access_token(project), folder)
        try:
            drive.verify()
        except Problem as exc:
            if exc.code != "awaiting_share":
                raise
            # Remember a verified identity at first setup, but never replace an active
            # connection with an unshared account. Each poll still verifies the ACL.
            with database() as db:
                saved = db.execute(
                    """UPDATE settings SET project=?,status='awaiting_share'
                       WHERE id=1 AND last_success IS NULL AND (project IS NULL OR project=?)""",
                    (project, project),
                )
                if not saved.rowcount:
                    raise
            return {"confirmed": False, "account": email(project)}
    with database() as db:
        db.execute("UPDATE settings SET project=?,status='ready' WHERE id=1", (project,))
    return {"confirmed": True, "account": email(project)}


def run():
    load_project_env()
    with database() as db, (ROOT / "poll.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return "busy"
        db.execute("UPDATE settings SET started=?,status='scanning' WHERE id=1", (now(),))
        try:
            folder = folder_id()
            project = db.execute("SELECT project FROM settings WHERE id=1").fetchone()[0]
            if not project:
                raise Problem("waiting")
            with httpx.Client(timeout=15, trust_env=False, follow_redirects=False) as client:
                drive = Drive(client, access_token(project), folder)
                drive.verify()
                n = process(db, drive, client, os.getenv("DOT_REPORT_TOKEN"))
            db.execute(
                "UPDATE settings SET finished=?,last_success=?,status='ok',found=? WHERE id=1",
                (now(), now(), n),
            )
            return "ok"
        except (Problem, ValueError, KeyError, OSError, sqlite3.Error, TypeError) as exc:
            code = exc.code if isinstance(exc, Problem) else "worker_error"
            db.execute("UPDATE settings SET finished=?,status=? WHERE id=1", (now(), code))
            if code == "awaiting_share" and not db.execute("SELECT last_success FROM settings").fetchone()[0]:
                return "waiting"
            if code != "waiting":
                LOG.error("Dot Drive scan %s (%s)", code, type(exc).__name__)
            return code


def init_key():
    """Generate once on the host. Never export a private signing key to the browser or Drive."""
    from datetime import datetime, timedelta, timezone

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    if ROOT.stat().st_mode & 0o077:
        raise PermissionError("dot-drive must be owner-only")
    private, public = ROOT / "private.pem", ROOT / "public.pem"
    if private.exists() or public.exists():
        raise FileExistsError("refusing to replace existing identity")
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Drive Reader")])
    utc = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(utc - timedelta(minutes=5))
        .not_valid_after(utc + timedelta(days=365))
        .sign(key, hashes.SHA256())
    )
    with os.fdopen(os.open(private, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
        f.write(
            key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
        )
    public.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--init-key", action="store_true")
    if parser.parse_args().init_key:
        init_key()
    else:
        result = run()
        print("Dot Drive", result)
        raise SystemExit(0 if result in ("ok", "waiting", "busy") else 1)
