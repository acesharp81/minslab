"""Small, versioned projections for public committee information only."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
import logging
from pathlib import Path
import tempfile
from threading import Event
from time import monotonic, time
from typing import Any

from ..db.committee_repository import CommitteeRepository, INSIGHT_VERSION
from ..db.connection import connect
from ..domain.scope import TARGET_COMMITTEES

logger = logging.getLogger("uvicorn.error")
FORMAT = "public-committee/1"
# The document selector uses the same latest version and tie-break as the repository.
# Ignore polling timestamps when they don't change the chosen document.
DOCUMENTS = """
    SELECT e.external_id,e.meeting_id,d.id,d.publication_stage,d.utterance_count,
           d.source_document_version_id,v.source_url
    FROM meeting_external_ids e
    LEFT JOIN LATERAL (
        SELECT id,publication_stage,utterance_count,source_document_version_id
        FROM official_transcript_documents WHERE meeting_id=e.meeting_id
        ORDER BY retrieved_at DESC,id DESC LIMIT 1
    ) d ON TRUE
    LEFT JOIN source_document_versions v ON v.id=d.source_document_version_id
    WHERE e.source_system=%s AND e.id_type='CONF_ID'
    ORDER BY e.external_id,e.meeting_id
"""
TABLES = ("meeting_versions", "committee_minute_entries", "agenda_items",
          "official_utterance_rows", "official_annotation_rows", "official_text_payloads",
          "official_annotation_payloads", "official_utterance_agenda_links", "bills", "bill_versions")


def fingerprint(c: Any) -> tuple[str, list[tuple]]:
    docs = c.execute(DOCUMENTS, (CommitteeRepository.source_system,)).fetchall()
    stats = c.execute("""
        SELECT current_database(),pg_postmaster_start_time(),s.relname,s.relid,
               pg_relation_filenode(s.relid),s.n_tup_ins,s.n_tup_upd,s.n_tup_del
        FROM pg_stat_user_tables s WHERE s.schemaname='public' AND s.relname=ANY(%s)
        ORDER BY s.relname
    """, (list(TABLES),)).fetchall()
    if len(stats) != len(TABLES):
        raise RuntimeError("Incomplete committee sources")
    value = (FORMAT, INSIGHT_VERSION, TARGET_COMMITTEES, docs, stats)
    return sha256(json.dumps(value, default=str).encode()).hexdigest(), docs


@dataclass(frozen=True)
class Snapshot:
    version: str
    documents: dict[str, str]
    leaders: dict[str, list]
    flows: dict[str, dict]
    built: float


def build(repo: CommitteeRepository, key: str, docs: list[tuple]) -> Snapshot:
    documents = {row[0]: str(row[2] or "") for row in docs}
    leaders: dict[str, list] = {i: [] for i in documents}
    for conf, kind, label, count in repo.document_leaders(list(documents)):
        leaders[conf].append([kind, label, count])
    rows = repo.policy_rows()
    flows = {"": repo.aggregate_policy(rows, None)}
    for name in TARGET_COMMITTEES:
        flows[name] = repo.aggregate_policy([row for row in rows if row[1] == name], name)
    return Snapshot(key, documents, leaders, flows, time())


def save_snapshot(path: Path, snapshot: Snapshot) -> None:
    # Never expose a partially written snapshot to the next process.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        tmp = Path(out.name)
        try:
            out.write(json.dumps(vars(snapshot), default=str, ensure_ascii=False).encode())
            out.close()
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def read_snapshot(path: Path, key: str) -> Snapshot | None:
    try:
        data = Snapshot(**json.loads(path.read_bytes()))
        if (data.version == key and 0 <= time() - data.built < 21600
                and set(data.flows) == {"", *TARGET_COMMITTEES}
                and data.leaders.keys() == data.documents.keys()
                and all(isinstance(v, dict) and "items" in v for v in data.flows.values())):
            return data
    except (OSError, TypeError, ValueError, AttributeError):
        pass
    return None


class CommitteeProjections:
    def __init__(self) -> None:
        self.snapshot: Snapshot | None = None
        self.checked = 0.0

    def current(self) -> Snapshot | None:
        # If the refresh worker stops, ordinary SQL remains available.
        return self.snapshot if monotonic() - self.checked < 120 else None

    def refresh(self, database_url: str, path: Path) -> None:
        with connect(database_url) as c:
            c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            c.execute("SET LOCAL statement_timeout='90s'")
            c.execute("SET LOCAL lock_timeout='2s'")
            key, docs = fingerprint(c)
            active = self.snapshot
            if active and active.version == key and 0 <= time()-active.built < 21600:
                self.checked = monotonic()
                return
            restored = read_snapshot(path, key) if active is None else None
            candidate = restored or build(CommitteeRepository(c), key, docs)
        # Publish only complete generations. A concurrent update is picked up on the next tick.
        self.snapshot = candidate
        self.checked = monotonic()
        if not restored:
            try:
                save_snapshot(path, candidate)
            except OSError:
                logger.warning("committee.snapshot.write_failed")
        logger.info("committee.snapshot.ready documents=%d restored=%s", len(docs), bool(restored))

    def run(self, stop: Event, database_url: str, path: Path) -> None:
        while not stop.is_set():
            try:
                self.refresh(database_url, path)
            except Exception as exc:
                logger.warning("committee.snapshot.refresh_failed type=%s", type(exc).__name__)
            stop.wait(20)
