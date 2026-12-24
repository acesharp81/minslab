"""Short-lived per-job storage and the transport boundary for the review workflow."""

import hashlib
import json
import secrets
import sqlite3
import time
from contextlib import contextmanager

from . import forms, operations, proposals, reuse, review
from .advice import advise
from .budget import MODELS, ROOT
from .evidence import SAMPLES
from .package import DocumentError

ACTIONS = {
    "create": {"project_id", "version"},
    "custom": {"project_id", "hwpx"},
    "cite": {"field", "selection"},
    "open": {"job_id"},
    "register": {"source"},
    "remove": {"source_id"},
    "suggest": {"model"},
    "context": {"source_ids"},
    "assist": {"task", "model", "options", "approval"},
    "save": {"field", "edits"},
    "confirm": {"field", "edits"},
    "generate": {"snapshot_id", "version", "template_id"},
    "reuse": {"snapshot_id", "hwpx", "mapping"},
    "clone_rule": {"inputs", "limit", "value"},
    "restore_rule": {"version", "value"},
    "connect": set(),
    "revoke": set(),
    "bridge": {"job_id", "tool", "arguments"},
    "discard": set(),
}


def catalog(allow_ai):
    return {
        "templates": [
            {"version": v, "name": f"행사 개최계획 · v{v}" + (" 수정안" if v == 2 else "")}
            for v in (1, 2)
        ],
        "samples": [{k: item[k] for k in ("id", "title", "note")} for item in SAMPLES.values()],
        "models": list(MODELS) if allow_ai else [],
        "max_sources": review.MAX_SOURCES,
    }


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def denied():
    raise DocumentError("ACCESS_DENIED", "작업을 열 수 없습니다. 접근 권한과 보관 기한을 확인하세요.")


def stale():
    raise DocumentError(
        "VERSION_MISMATCH", "다른 화면에서 작업이 변경되었습니다. 최신 작업을 다시 여세요."
    )


def origin_status(db, job):
    """Follow snapshot references only. Do not expose another job's data or owner."""
    origin = job.get("origin")
    visited = set()
    while origin:
        parent = origin["job_id"]
        if parent in visited:
            return "missing"
        visited.add(parent)
        row = db.execute(
            """SELECT json_extract(body,'$.snapshot.id'),json_extract(body,'$.origin.job_id'),
                      json_extract(body,'$.origin.snapshot_id') FROM jobs WHERE id=? AND expires>?""",
            (parent, int(time.time())),
        ).fetchone()
        if not row:
            return "missing"
        if row[0] != origin["snapshot_id"]:
            return "changed"
        origin = {"job_id": row[1], "snapshot_id": row[2]} if row[1] else None
    return "same" if visited else None


def require_current(state):
    if state in ("changed", "missing"):
        raise DocumentError(
            "VERSION_MISMATCH",
            "이전 작업이 변경되었거나 삭제됐습니다. 화면을 새로 고친 후 과거본을 받거나 최신 작업에서 다시 연결하세요.",
        )


class Workspace:
    def __init__(self, directory=ROOT / "data" / "review"):
        self.path = directory / "jobs.sqlite3"

    @contextmanager
    def connection(self):
        self.path.parent.mkdir(exist_ok=True, mode=0o700, parents=True)
        db = sqlite3.connect(self.path, timeout=3)
        try:
            with db:
                db.execute("PRAGMA secure_delete=ON")
                db.execute("""CREATE TABLE IF NOT EXISTS jobs(
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL, expires INTEGER NOT NULL,
                    revision INTEGER NOT NULL, body TEXT NOT NULL)""")
                db.execute(
                    "CREATE TABLE IF NOT EXISTS approvals (id TEXT PRIMARY KEY, binding TEXT NOT NULL, expires INTEGER NOT NULL)"
                )
                yield db
        finally:
            db.close()

    def expire(self):
        if self.path.exists():
            with self.connection() as db:
                db.execute("DELETE FROM jobs WHERE expires<=?", (int(time.time()),))
                db.execute("DELETE FROM approvals WHERE expires<=?", (int(time.time()),))

    def create(self, project_id, version=None, hwpx=None):
        job = review.create(project_id, version, hwpx)
        return self.insert(job)

    def insert(self, job, parent=None):
        token = secrets.token_urlsafe(32)
        with self.connection() as db:
            db.execute("DELETE FROM jobs WHERE expires<=?", (int(time.time()),))
            if (
                parent
                and not db.execute(
                    "SELECT 1 FROM jobs WHERE id=? AND owner=? AND revision=?", parent
                ).fetchone()
            ):
                stale()
            if db.execute("SELECT count(*) FROM jobs").fetchone()[0] >= 512:
                raise DocumentError(
                    "BUSY", "시험 공간이 가득 찼습니다. 사용하지 않는 작업을 삭제하세요."
                )
            state = origin_status(db, job)
            if parent:
                require_current(state)
            db.execute(
                "INSERT INTO jobs VALUES(?,?,?,?,?)",
                (job["job_id"], digest(token), job["expires"], 1, json.dumps(job, ensure_ascii=False)),
            )
        return {"ok": True, "job": review.view(job) | {"origin_status": state}, "token": token}

    def execute(self, action, params, token="", *, allow_ai=False, admin=None):
        expected = ACTIONS.get(action)
        historical = (
            action == "generate" and isinstance(params, dict) and params.get("historical") is True
        )
        if historical:
            expected = expected | {"historical"}
        if action not in ("create", "custom", "open", "bridge") and expected is not None:
            expected = expected | {"job_id", "revision"}
        if not isinstance(params, dict) or expected is None or params.keys() != expected:
            raise DocumentError("INVALID_VALUE", "요청 항목을 확인하세요.")
        if action in ("create", "custom"):
            return self.create(**params)
        if (
            not isinstance(params["job_id"], str)
            or len(params["job_id"]) != 32
            or not isinstance(token, str)
            or len(token) != 43
        ):
            denied()
        owner = digest(token)
        ref = (params["job_id"], owner)
        with self.connection() as db:
            credential = "json_extract(body,'$.grant')" if action == "bridge" else "owner"
            row = db.execute(
                f"SELECT body,owner FROM jobs WHERE id=? AND {credential}=? AND expires>?",
                (*ref, int(time.time())),
            ).fetchone()
            if not row:
                denied()
            job = json.loads(row[0])
            review.check_summary_version(job)
            state = origin_status(db, job)
        if action in ("bridge", "connect", "reuse", "generate") and not historical:
            require_current(state)
        bridge = action == "bridge"
        if bridge:
            if not job.get("grant"):
                denied()
            tool, args = params["tool"], params["arguments"]
            operations.check(job, tool, args)
            if tool != "document_generate":
                return operations.query(job, tool, args)
            action = "generate"
            params = {**args, "revision": job["revision"]}
            ref = (job["job_id"], row[1])
        if action == "open":
            return {"ok": True, "job": review.view(job) | {"origin_status": state}}
        revision = params["revision"]
        if type(revision) is not int or revision != job["revision"]:
            stale()
        if action == "discard":
            with self.connection() as db:
                if not db.execute(
                    "DELETE FROM jobs WHERE id=? AND owner=? AND revision=?", (*ref, revision)
                ).rowcount:
                    stale()
            return {"ok": True}
        review.template_for(job)
        if "origin" in job and action in ("register", "remove"):
            raise DocumentError(
                "INVALID_VALUE", "연결한 원자료는 첫 작업에서 변경한 뒤 다시 연결하세요."
            )
        if action == "reuse":
            child = reuse.derive(job, params["snapshot_id"], params["hwpx"], params["mapping"])
            return self.insert(child, (*ref, revision))
        message = ""
        citation = None
        result = None
        grant = None
        extra = {}
        if action == "assist":
            from . import assistance

            extra = assistance.run(self, admin, params, job)
            if "ticket" in extra:
                return extra
            message = extra.pop("message")
        elif action == "register":
            review.register(job, params["source"])
        elif action == "remove":
            review.remove_source(job, params["source_id"])
        elif action == "cite":
            citation = review.cite(job, params["field"], params["selection"])
        elif action == "context":
            message = proposals.find(job, params["source_ids"])
        elif action == "suggest":
            if (
                "form" in job
                or not allow_ai
                or not isinstance(params["model"], str)
                or params["model"] not in MODELS
            ):
                denied()
            message = advise(job, params["model"])
        elif action in ("save", "confirm"):
            review.review_field(job, params["field"], params["edits"], confirm=action == "confirm")
        elif action == "clone_rule":
            reuse.change_rule(job, inputs=params["inputs"], limit=params["limit"], value=params["value"])
        elif action == "restore_rule":
            reuse.change_rule(job, restore=True, version=params["version"], value=params["value"])
        elif action == "connect":
            grant = secrets.token_urlsafe(32)
            job["grant"] = digest(grant)
        elif action == "revoke":
            job.pop("grant", None)
        elif action == "generate":
            result = review.generate(
                job, params["template_id"], params["version"], params["snapshot_id"]
            )
        if action not in ("generate", "connect", "revoke"):
            job.pop("grant", None)
            review.seal(job)
        if not result:
            job["revision"] += 1
        with self.connection() as db:
            # Keep the review revision stable on a repeat download. Atomically count simultaneous reads.
            if result:
                change = db.execute(
                    """UPDATE jobs SET body=json_set(body,
                  '$.metrics.downloads',json_extract(body,'$.metrics.downloads')+1,
                  '$.metrics.first_completion_seconds',coalesce(json_extract(body,'$.metrics.first_completion_seconds'),?))
                  WHERE id=? AND owner=? AND revision=? AND expires>?""",
                    (job["metrics"]["first_completion_seconds"], *ref, revision, int(time.time())),
                )
            else:
                change = db.execute(
                    """UPDATE jobs SET revision=?,body=?
                         WHERE id=? AND owner=? AND revision=? AND expires>?""",
                    (
                        job["revision"],
                        json.dumps(job, ensure_ascii=False),
                        *ref,
                        revision,
                        int(time.time()),
                    ),
                )
            if change.rowcount != 1:
                stale()
            state = origin_status(db, job)
            if (result or grant) and not historical:
                require_current(state)
        if result:
            if bridge:
                content, report = result
                return {**report, "hwpx": forms.encode(content)}
            return result
        response = {"ok": True, "job": review.view(job), "message": message, "citation": citation}
        response["job"]["origin_status"] = state
        response.update(extra)
        if grant:
            response["grant"] = grant
        return response
