"""Dot archive. A report has independent latest-draft and approved revision pointers."""

import hashlib
import json
import re
import sqlite3
import unicodedata
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

import dot_magazine

DB = Path(__file__).resolve().parent / "data" / "dot.sqlite3"
BASE = "https://www.minslab.kr/dot/reports/"
SLUG = r"^[a-z0-9]+(?:-[a-z0-9]+)*$"
Slug = Annotated[str, Field(pattern=SLUG, max_length=64)]
Key = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$")]
Name = Annotated[str, Field(min_length=1, max_length=70)]
Text = Annotated[str, Field(min_length=1, max_length=300)]
Day = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]


class Failure(Exception):
    def __init__(self, status, code, field=None):
        self.status, self.code, self.field = status, code, field


def normalized(text):
    return unicodedata.normalize("NFKC", text).casefold().strip()


def stamp(value):
    if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)", value):
        raise ValueError("timezone_required")
    return (
        datetime.fromisoformat(value.replace("Z", "+00:00"))
        .astimezone(timezone.utc)
        .isoformat(timespec="microseconds")
    )


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    @field_validator("url", check_fields=False)
    @classmethod
    def safe_link(cls, value):
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or re.search(r"[\s\\\x00-\x1f]", value)
            or parsed.port not in (None, 443)
        ):
            raise ValueError("https_required")
        return value

    @field_validator("event_date", "published_date", "as_of", "report_date", check_fields=False)
    @classmethod
    def valid_day(cls, value):
        if value is not None:
            date.fromisoformat(value)
        return value

    @field_validator("verified_at", "generated_at", check_fields=False)
    @classmethod
    def valid_time(cls, value):
        if value is not None:
            stamp(value)
        return value


class Source(Strict):
    id: Key
    url: str = Field(max_length=2048)
    title: Text
    event_date: Day | None = None
    published_date: Day | None = None
    verified_at: str | None = None


class Metric(Strict):
    code: Key
    subject: Name
    value: str | int | None
    unit: Name
    as_of: Day
    kind: Literal["observed", "reported", "forecast"]
    source_id: Key
    market_timezone: Name | None = None

    @field_validator("value")
    @classmethod
    def exact(cls, value):
        if value is None:
            return None
        if not re.fullmatch(r"-?\d{1,16}(\.\d{1,10})?", str(value)):
            raise ValueError("send_decimal_string")
        return format(Decimal(value), "f")


class Image(Strict):
    url: str = Field(max_length=2048)
    alt: Text
    rights: Text
    source_id: Key


class Report(Strict):
    report_key: Key
    category: Slug
    category_name: Name | None = None
    title: Text
    report_date: Day
    generated_at: str
    body_markdown: str = Field(min_length=1, max_length=350000)
    summary: str = Field(default="", max_length=3000)
    source_revision: int = Field(default=1, ge=1, le=2147483647)
    sources: list[Source] = Field(default_factory=list, max_length=300)
    metrics: list[Metric] = Field(default_factory=list, max_length=600)
    tags: list[Name] = Field(default_factory=list, max_length=60)
    image: Image | None = None
    status: Literal["draft"] = "draft"

    @model_validator(mode="after")
    def references(self):
        ids = {s.id for s in self.sources}
        if (
            len(ids) != len(self.sources)
            or any(m.source_id not in ids for m in self.metrics)
            or self.image
            and self.image.source_id not in ids
        ):
            raise ValueError("invalid_source")
        return self


class Category(Strict):
    code: Slug
    name: Name
    position: int = Field(default=100, ge=0, le=100000)
    active: bool = True


class Action(Strict):
    action: Literal["publish", "hide", "edit"]
    expected: int = Field(ge=1)
    change: Report | None = None
    rights_checked: bool = False


class Filters(Strict):
    category: Slug | None = None
    start: Day | None = None
    end: Day | None = None
    q: str = Field(default="", max_length=120)
    sort: Literal["asc", "desc"] = "desc"
    page: int = Field(default=1, ge=1, le=1000000)
    size: Literal[20, 50, 100] = 20

    @model_validator(mode="after")
    def dates(self):
        for day in (self.start, self.end):
            if day:
                date.fromisoformat(day)
        if self.start and self.end and self.start > self.end:
            raise ValueError("invalid_range")
        return self


SCHEMA = """
CREATE TABLE IF NOT EXISTS categories(
 code TEXT PRIMARY KEY, name TEXT NOT NULL, norm TEXT UNIQUE NOT NULL,
 position INTEGER NOT NULL DEFAULT 100, active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS reports(
 id TEXT PRIMARY KEY, report_key TEXT UNIQUE NOT NULL, latest INTEGER NOT NULL DEFAULT 0,
 published INTEGER, hidden INTEGER NOT NULL DEFAULT 0, lock_version INTEGER NOT NULL DEFAULT 0,
 updated TEXT);
CREATE TABLE IF NOT EXISTS versions(
 id TEXT REFERENCES reports, version INTEGER NOT NULL, revision INTEGER, digest TEXT NOT NULL,
 payload TEXT NOT NULL, category TEXT REFERENCES categories, title TEXT NOT NULL,
 report_date TEXT NOT NULL, generated_at TEXT NOT NULL, search TEXT NOT NULL,
 created TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(id,version), UNIQUE(id,revision));
CREATE INDEX IF NOT EXISTS dot_order ON versions(generated_at DESC,id DESC);
CREATE INDEX IF NOT EXISTS dot_period ON versions(category,report_date);
CREATE TABLE IF NOT EXISTS report_sources(
 id TEXT, version INTEGER, ref TEXT, url TEXT, published_date TEXT, event_date TEXT, verified_at TEXT,
 PRIMARY KEY(id,version,ref), FOREIGN KEY(id,version) REFERENCES versions);
CREATE TABLE IF NOT EXISTS report_metrics(
 id TEXT, version INTEGER, code TEXT, subject TEXT, value TEXT, unit TEXT, as_of TEXT, kind TEXT, source_id TEXT,
 FOREIGN KEY(id,version,source_id) REFERENCES report_sources);
CREATE INDEX IF NOT EXISTS dot_facts ON report_metrics(subject,code,as_of);
CREATE TABLE IF NOT EXISTS events(
 seq INTEGER PRIMARY KEY, at TEXT DEFAULT CURRENT_TIMESTAMP, request TEXT, result TEXT, report_id TEXT, version INTEGER);
CREATE VIEW IF NOT EXISTS visible AS
 SELECT v.*,c.name AS category_name FROM reports r JOIN versions v ON v.id=r.id AND v.version=r.published
 JOIN categories c ON c.code=v.category WHERE c.active=1 AND r.hidden=0;
"""


@contextmanager
def connection(write=False):
    DB.parent.mkdir(parents=True, exist_ok=True)
    if not DB.exists():
        DB.touch(mode=0o600, exist_ok=True)
    db = sqlite3.connect(DB, timeout=8)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys=ON")
        if not db.execute("PRAGMA user_version").fetchone()[0]:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA + "PRAGMA user_version=1;")
        if not write:
            db.execute("PRAGMA query_only=ON")
        with db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
    finally:
        db.close()


def audit(db, req, result, rid=None, version=None):
    db.execute(
        "INSERT INTO events(request,result,report_id,version) VALUES(?,?,?,?)", (req, result, rid, version)
    )


def fail_log(req, result):
    with connection(True) as db:
        audit(db, req, result)


def category(db, code, name, update=None):
    old = db.execute("SELECT * FROM categories WHERE code=?", (code,)).fetchone()
    if old and update is None:
        if name and normalized(name) != old["norm"]:
            raise Failure(409, "category_name_conflict")
        return
    if not name:
        raise Failure(422, "category_name_required")
    try:
        db.execute(
            """INSERT INTO categories(code,name,norm,position,active) VALUES(?,?,?,?,?)
          ON CONFLICT(code) DO UPDATE SET name=excluded.name,norm=excluded.norm,
          position=excluded.position,active=excluded.active""",
            (
                code,
                name,
                normalized(name),
                update.position if update else 100,
                update.active if update else True,
            ),
        )
    except sqlite3.IntegrityError:
        raise Failure(409, "category_code_conflict") from None


def add_version(db, rid, n, data, raw, digest, editor=False):
    category(db, data.category, data.category_name)
    search = normalized(" ".join([data.title, data.summary, data.body_markdown, *data.tags]))
    db.execute(
        """INSERT INTO versions(id,version,revision,digest,payload,category,title,report_date,generated_at,search)
        VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (
            rid,
            n,
            None if editor else data.source_revision,
            digest,
            raw,
            data.category,
            data.title,
            data.report_date,
            stamp(data.generated_at),
            search,
        ),
    )
    db.executemany(
        "INSERT INTO report_sources VALUES(?,?,?,?,?,?,?)",
        [(rid, n, s.id, s.url, s.published_date, s.event_date, s.verified_at) for s in data.sources],
    )
    db.executemany(
        "INSERT INTO report_metrics VALUES(?,?,?,?,?,?,?,?,?)",
        [(rid, n, m.code, m.subject, m.value, m.unit, m.as_of, m.kind, m.source_id) for m in data.metrics],
    )
    db.execute(
        "UPDATE reports SET latest=?,updated=CURRENT_TIMESTAMP,lock_version=lock_version+1 WHERE id=?",
        (n, rid),
    )


def encode(data):
    raw = json.dumps(data.model_dump(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return raw, hashlib.sha256(raw.encode()).hexdigest()


def auto_publish_allowed(report):
    return not (
        report.report_key.lower().startswith(("test-", "example-", "sample-"))
        or re.match(r"^\[(비공개|테스트|연동 확인|샘플|시험)", report.title)
        or report.image is not None
    )


def receive(data, req, *, replace_existing=False):
    raw, digest = encode(data)
    with connection(True) as db:
        row = db.execute("SELECT * FROM reports WHERE report_key=?", (data.report_key,)).fetchone()
        if not row:
            if replace_existing:
                raise Failure(404, "not_found")
            rid = "r_" + uuid.uuid4().hex
            db.execute("INSERT INTO reports(id,report_key) VALUES(?,?)", (rid, data.report_key))
            version, result = 1, "created"
        else:
            rid = row["id"]
            if replace_existing:
                latest = db.execute(
                    "SELECT revision,category,report_date FROM versions WHERE id=? AND version=?",
                    (rid, row["latest"]),
                ).fetchone()
                if (latest["category"], latest["report_date"]) != (data.category, data.report_date):
                    raise Failure(409, "report_identity_mismatch")
                if latest["revision"] is None:
                    raise Failure(409, "editor_review_required")
                if data.source_revision < latest["revision"]:
                    raise Failure(409, "stale_revision")
                if data.source_revision > latest["revision"] + 1:
                    raise Failure(409, "revision_gap")
            previous = db.execute(
                "SELECT * FROM versions WHERE id=? AND revision=?", (rid, data.source_revision)
            ).fetchone()
            if previous:
                if previous["digest"] != digest:
                    raise Failure(409, "revision_conflict")
                version, result = previous["version"], "duplicate"
            else:
                if (
                    db.execute("SELECT max(revision) FROM versions WHERE id=?", (rid,)).fetchone()[0]
                    > data.source_revision
                ):
                    raise Failure(409, "stale_revision")
                version, result = row["latest"] + 1, "corrected"
        if result != "duplicate":
            add_version(db, rid, version, data, raw, digest)
        audit(db, req, result, rid, version)
        published = row["published"] if row else None
        # Only replace an already visible, unedited source version. Preserve review holds.
        if (
            replace_existing
            and result == "corrected"
            and published == row["latest"]
            and auto_publish_allowed(data)
            and db.execute("SELECT 1 FROM visible WHERE id=?", (rid,)).fetchone()
        ):
            db.execute("UPDATE reports SET published=? WHERE id=?", (version, rid))
            published = version
            audit(db, req, "api_replace", rid, version)
        return {
            "id": rid,
            "report_key": data.report_key,
            "source_revision": data.source_revision,
            "version": version,
            "result": result,
            "status": "published" if published == version else "draft",
            "published_version": published,
            "url": BASE + rid,
            "request_id": req,
        }


def find(db, rid):
    row = db.execute("SELECT * FROM reports WHERE id=?", (rid,)).fetchone()
    if row is None:
        raise Failure(404, "not_found")
    return row


def publish_drive_version(rid, revision, req):
    """Publish only the exact revision acknowledged by the Drive worker's API receipt."""
    with connection(True) as db:
        row = db.execute(
            """SELECT v.version,v.payload FROM reports r
               JOIN versions v ON v.id=r.id AND v.version=r.latest
               JOIN categories c ON c.code=v.category
               WHERE r.id=? AND v.revision=? AND r.hidden=0 AND c.active=1
               AND r.published IS NOT r.latest
               AND EXISTS (SELECT 1 FROM events e WHERE e.request=? AND e.report_id=r.id
                 AND e.version=v.version AND e.result IN ('created','corrected','duplicate'))""",
            (rid, revision, req),
        ).fetchone()
        if not row:
            return False
        report = Report.model_validate_json(row["payload"])
        if not auto_publish_allowed(report):
            return False
        db.execute(
            """UPDATE reports SET published=latest,updated=CURRENT_TIMESTAMP,
               lock_version=lock_version+1 WHERE id=?""",
            (rid,),
        )
        audit(db, req, "drive_publish", rid, row["version"])
        return True


def update(rid, action, req):
    with connection(True) as db:
        row = find(db, rid)
        if row["lock_version"] != action.expected:
            raise Failure(409, "reload_report")
        n = row["latest"]
        payload = db.execute("SELECT payload FROM versions WHERE id=? AND version=?", (rid, n)).fetchone()[0]
        current = Report.model_validate_json(payload)
        if action.action == "edit":
            data = action.change
            if (
                not data
                or data.report_key != row["report_key"]
                or data.source_revision != current.source_revision
            ):
                raise Failure(422, "invalid_edit")
            n += 1
            add_version(db, rid, n, data, *encode(data), editor=True)
        else:
            publish = action.action == "publish"
            if publish and row["report_key"].lower().startswith("test-"):
                raise Failure(422, "test_report")
            if publish and current.image and not action.rights_checked:
                raise Failure(422, "image_rights_required")
            if (
                publish
                and not db.execute(
                    "SELECT active FROM categories WHERE code=?", (current.category,)
                ).fetchone()[0]
            ):
                raise Failure(409, "inactive_category")
            db.execute(
                """UPDATE reports SET hidden=?,published=?,updated=CURRENT_TIMESTAMP,
                         lock_version=lock_version+1 WHERE id=?""",
                (not publish, n if publish else None, rid),
            )
        audit(db, req, action.action, rid, n)
    return {"ok": True}


def save_category(change, req):
    with connection(True) as db:
        category(db, change.code, change.name, change)
        audit(db, req, "category", change.code)
    return {"ok": True}


def categories(db, admin=False):
    if admin:
        return [
            dict(x)
            for x in db.execute("SELECT code,name,position,active FROM categories ORDER BY position,name")
        ]
    return [
        dict(x)
        for x in db.execute("""SELECT c.code,c.name,count(*) AS count FROM visible v
            JOIN categories c ON c.code=v.category GROUP BY c.code ORDER BY c.position,c.name""")
    ]


def conditions(filters):
    terms, params = [], []
    for clause, value in [
        ("v.category=?", filters.category),
        ("v.report_date>=?", filters.start),
        ("v.report_date<=?", filters.end),
        ("instr(v.search,?)>0", normalized(filters.q)),
    ]:
        if value:
            terms.append(clause)
            params.append(value)
    return (" AND ".join(terms) or "1"), params


def listing(filters, admin=False):
    where, args = conditions(filters)
    order = "DESC" if filters.sort == "desc" else "ASC"
    source = "visible v"
    fields = "v.id,v.category,v.title,v.generated_at,v.report_date,v.version"
    if admin:
        source = "reports r JOIN versions v ON r.id=v.id AND r.latest=v.version"
        # Keep test deliveries in the audit history without counting them as editorial work.
        where += " AND r.report_key NOT LIKE 'test-%'"
        fields += ",r.published,r.hidden,r.report_key,r.lock_version"
    else:
        fields += ",v.category_name"
    with connection() as db:
        total = db.execute(f"SELECT count(*) FROM {source} WHERE {where}", args).fetchone()[0]
        page = min(filters.page, max(1, (total + filters.size - 1) // filters.size))
        items = db.execute(
            f"""SELECT {fields} FROM {source} WHERE {where}
                ORDER BY v.generated_at {order},v.id {order} LIMIT ? OFFSET ?""",
            [*args, filters.size, (page - 1) * filters.size],
        ).fetchall()
        result = {
            "total": total,
            "page": page,
            "size": filters.size,
            "items": [dict(r) for r in items],
            "categories": categories(db, admin),
        }
        if admin:
            result["events"] = [
                dict(e) for e in db.execute("SELECT * FROM events ORDER BY seq DESC LIMIT 40")
            ]
        return result


def check_visible(rid):
    with connection() as db:
        if not db.execute("SELECT 1 FROM visible WHERE id=?", (rid,)).fetchone():
            raise Failure(404, "not_found")


def detail(rid, admin=False, version=None):
    with connection() as db:
        if admin:
            report = dict(find(db, rid))
            n = version or report["latest"]
            row = db.execute("SELECT payload FROM versions WHERE id=? AND version=?", (rid, n)).fetchone()
            if row is None:
                raise Failure(404, "not_found")
            report["data"] = json.loads(row[0])
            report["sections"] = dot_magazine.sections(report["data"])
            report["data"]["category_name"] = db.execute(
                "SELECT name FROM categories WHERE code=?", (report["data"]["category"],)
            ).fetchone()[0]
            report["history"] = [
                dict(x)
                for x in db.execute(
                    "SELECT version,revision,created FROM versions WHERE id=? ORDER BY version DESC", (rid,)
                )
            ]
            return report
        row = db.execute("SELECT payload,version,category_name FROM visible WHERE id=?", (rid,)).fetchone()
        if not row:
            raise Failure(404, "not_found")
        data = json.loads(row["payload"])
        for field in ("report_key", "source_revision"):
            data.pop(field)
        data.update(id=rid, version=row["version"], category_name=row["category_name"], status="published")
        data["sections"] = dot_magazine.sections(data)
        if data["category"] == "nvda-investment":
            data["sessions"] = dot_magazine.prices(db, data, stamp(data["generated_at"]))
        return data
