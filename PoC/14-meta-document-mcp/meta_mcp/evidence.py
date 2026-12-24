"""Evidence collection for the event template. Positions are original Unicode code points."""

import base64
import hashlib
import json
import re
import subprocess
import sys
import threading
from datetime import date
from pathlib import Path
from uuid import uuid4

from .demo import fixture
from .package import SLOT, DocumentError
from .source_reader import FILE_BYTES, MAX_BLOCKS, MAX_TEXT, read_document

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = {s["id"]: s for s in json.loads((ROOT / "examples/phase2.json").read_text("utf-8"))}
FIELDS = {
    "name": ("행사명", "연도를 포함한 공식 행사명을 확인하세요."),
    "date": ("행사일시", "기간과 구분해 하루의 개최일을 입력하세요. 예) 2027. 4. 9."),
    "place": ("행사장소", "확인한 시설명과 회의실을 적으세요."),
}
MAX_CHARS = 100
_READERS = threading.BoundedSemaphore(2)
DAY = re.compile(r"(\d{4})\s*(?:[./-]|년)\s*(\d{1,2})\s*(?:[./-]|월)\s*(\d{1,2})(?!\d)(?:\.|일)?")
LABEL = re.compile(
    r"(?:^|[\s○•·(□\-])(?P<label>행사\s*명칭|행사\s*명|명칭|과정\s*명|교육\s*기간|행사\s*기간|기간|"
    r"(?:행사\s*)?일시\s*/\s*장소|개최\s*일시|개최\s*일|행사\s*일시|행사\s*일|일시|일자|"
    r"개최\s*장소|행사\s*장소|장소|회의장)"
    r"(?:\s*\)|\s*[：:]|\s*[은는]|\s+(?=\S))\s*"
)
PERIOD = re.compile(r"^\s*(?:\([^)]{1,8}\)\s*)?(?:[~∼～–—−-]|부터|에서|까지)")
CELL = re.compile(r"(.+/t\d+/r\d+)/c(\d+)/p0")
UNKNOWN = re.compile(r"미정|추후|미확정|미상|없음|별도\s*(?:안내|통보)|확인\s*필요|미기재")
MODE = re.compile(
    r"온[·/ ]?오프라인|온라인|오프라인|비대면|화상\s*회의|대면|원격|zoom|\d+\s*회(?!의)", re.IGNORECASE
)


def identifier():
    return uuid4().hex


def clean(value, limit, message, *, optional=False):
    if (
        not isinstance(value, str)
        or len(value) > limit
        or (not optional and not value.strip())
        or re.search(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff\ufffe\uffff\u2028\u2029]", value)
    ):
        raise DocumentError("INVALID_VALUE", message)
    return value


def parse_day(value):
    match = DAY.fullmatch(value.strip())
    if match:
        try:
            return date(*map(int, match.groups())).isoformat()
        except ValueError:
            return None


def plausible(key, value):
    if not value.strip() or UNKNOWN.search(value) or "{" in value or "}" in value:
        return False
    if key == "date":
        return bool(parse_day(value))
    if key == "place":
        return not MODE.search(value) and bool(re.search(r"[^\d\s\W_]", value))
    return True


def parse_upload(encoded, duplicates=()):
    if not isinstance(encoded, str) or len(encoded) > (FILE_BYTES + 2) // 3 * 4:
        raise DocumentError("INVALID_VALUE", "HWPX는 한 파일에 1 MiB까지 등록할 수 있습니다.")
    try:
        data = base64.b64decode(encoded, validate=True)
    except ValueError:
        raise DocumentError("INVALID_VALUE", "HWPX를 읽을 수 없습니다.") from None
    if hashlib.sha256(data).hexdigest() in duplicates:
        raise DocumentError("INVALID_VALUE", "같은 기준일의 자료가 등록되어 있습니다.")
    if not _READERS.acquire(blocking=False):
        raise DocumentError("BUSY", "다른 파일을 읽는 중입니다. 잠시 후 다시 시도하세요.")
    try:
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "meta_mcp.source_reader"],
            cwd=ROOT,
            input=data,
            env={"LANG": "C.UTF-8", "PYTHONNOUSERSITE": "1"},
            capture_output=True,
            timeout=6,
            check=True,
        )
        result = json.loads(proc.stdout)
    except (ValueError, OSError, subprocess.SubprocessError):
        raise DocumentError(
            "INVALID_VALUE", "처리할 수 없는 HWPX입니다. 작은 합성 자료를 사용하세요."
        ) from None
    finally:
        _READERS.release()
    if isinstance(result, dict):
        raise DocumentError(result["code"], result["message"])
    return data, result


def collect(spec, project, existing=()):
    if not isinstance(spec, dict) or spec.get("project_id") != project:
        raise DocumentError("ACCESS_DENIED", "현재 사업의 자료만 등록할 수 있습니다.")
    keys = spec.keys() - {"project_id", "as_of"}
    as_of = spec.get("as_of")
    if not isinstance(as_of, str) or parse_day(as_of) != as_of or not as_of:
        raise DocumentError("INVALID_VALUE", "자료 기준일을 연도-월-일 형식으로 지정하세요.")
    sample = spec.get("sample")
    if keys == {"sample"} and isinstance(sample, str) and sample in SAMPLES:
        item = SAMPLES[sample]
        name = item["title"] + ".hwpx"
        raw = fixture(item["lines"])
        lines = read_document(raw)
    elif keys in ({"name", "text"}, {"name", "hwpx"}):
        name = clean(spec["name"], 100, "자료 이름을 100자 이내로 작성하세요.")
        if "hwpx" in spec:
            if not name.lower().endswith(".hwpx"):
                raise DocumentError("INVALID_VALUE", "HWPX 파일만 등록할 수 있습니다.")
            raw, lines = parse_upload(
                spec["hwpx"], {s["sha256"] for s in existing if s["as_of"] == as_of}
            )
        else:
            text = spec["text"]
            if not isinstance(text, str) or len(text) > MAX_TEXT or len(text.splitlines()) > MAX_BLOCKS:
                raise DocumentError("INVALID_VALUE", "자료를 400개 문단, 16,000자 이내로 줄여 주세요.")
            lines = [
                {"block": f"s0/p{i}", "text": clean(t, MAX_TEXT, "자료의 제어 문자를 확인하세요.")}
                for i, t in enumerate(text.splitlines())
                if t.strip()
            ]
            raw = text.encode()
    else:
        raise DocumentError("INVALID_VALUE", "업무자료 종류와 내용을 확인하세요.")
    if not lines or any(SLOT.search(p["text"]) for p in lines):
        raise DocumentError("INVALID_VALUE", "변수가 없는 업무자료의 본문이나 일반 셀을 등록하세요.")
    return {
        "id": identifier(),
        "project_id": project,
        "as_of": as_of,
        "name": name,
        "sample": sample,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "blocks": lines,
    }


def fact(source, line, key, start, end, method="rule"):
    return {
        "id": identifier(),
        "key": "event." + key,
        "source": source["id"],
        "block": line["block"],
        "range": [start, end],
        "quote": line["text"][start:end],
        "method": method,
        "project_id": source["project_id"],
        "as_of": source["as_of"],
        "version": 1,
    }


def phrase(text):
    value = re.split(
        r"(?:입니다|이다|입니다만|로\s*확정|에서\s*개최)(?:[.。]|$)|[。;\n]|\.(?=\s|$)", text, 1
    )[0]
    return value.rstrip(" ,·/")


def labeled_values(lines):
    """Keep the value's own coordinates even for a label in the adjacent cell."""
    by_path = {p["block"]: p["text"] for p in lines}
    for line in lines:
        text = line["text"]
        matches = list(LABEL.finditer(text))
        for index, match in enumerate(matches):
            start = match.end()
            end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
            yield line, match["label"], start, text[start:end]
        cell = CELL.fullmatch(line["block"])
        if not matches and cell and int(cell[2]) > 0:
            left = by_path.get(f"{cell[1]}/c{int(cell[2]) - 1}/p0", "").strip().rstrip("：:")
            label = LABEL.fullmatch(left + ":")
            if label:
                yield line, label["label"], len(text) - len(text.lstrip()), text.lstrip()


def extract(source):
    for line, raw_label, start, raw in labeled_values(source["blocks"]):
        label = re.sub(r"\s", "", raw_label)
        if label.endswith("기간") or label == "과정명":
            key = "period" if label.endswith("기간") else "course"
            value = raw.rstrip() if key == "period" else phrase(raw)
        elif "/" in label or label.endswith(("일", "일시", "일자")):
            day = DAY.match(raw)
            if not day:
                continue
            rest = raw[day.end() :]
            if PERIOD.match(rest) or DAY.search(rest):
                yield fact(source, line, "period", start, start + len(raw.rstrip()))
                continue
            sep = re.match(r"\s*/\s*", rest)
            if parse_day(day[0]) and (("/" in label and sep) or not UNKNOWN.search(rest)):
                yield fact(source, line, "date", start, start + day.end())
            if "/" not in label or not sep:
                continue
            key = "place"
            start += day.end() + sep.end()
            value = phrase(rest[sep.end() :])
        else:
            key = "place" if label.endswith(("장소", "회의장")) else "name"
            value = phrase(raw)
        if plausible(key, value):
            yield fact(source, line, key, start, start + len(value))


def matches_for(job, key):
    prefix = "custom." if "form" in job else "event."
    return [f for f in job["facts"] if f["key"] == prefix + key]


def distinct_values(job, key):
    kind = job.get("form", {}).get("rules", {}).get(key, {}).get("kind", key)
    return {
        (parse_day(f["quote"]) if kind == "date" else f["quote"], f["as_of"])
        for f in matches_for(job, key)
    }


def status(job, key):
    distinct = distinct_values(job, key)
    if job.get("notices", {}).get(key) or len(distinct) > 1:
        return "conflict"
    return "candidate" if distinct else "missing"


def grounded_suggestions(sources, allowed, rows):
    """Only exact, unambiguous quotes from submitted passages can become candidates."""
    lines = {(s["id"], p["block"]): (s, p) for s in sources for p in s["blocks"]}
    used = set()
    for row in rows[:16]:
        if not isinstance(row, dict) or not all(
            isinstance(row.get(k), str) for k in ("field", "source", "block", "quote")
        ):
            continue
        key, quote = row["field"], row["quote"]
        ref = (row["source"], row["block"])
        if (
            key not in allowed
            or ref not in lines
            or not plausible(key, quote)
            or (ref, key, quote) in used
        ):
            continue
        source, line = lines[ref]
        text = line["text"]
        if text.count(quote) != 1:
            continue
        if key == "date" and (
            "기간" in text or re.search(r"[~∼～–—]|부터|까지", text) or len(DAY.findall(text)) != 1
        ):
            continue
        if key == "name" and "과정명" in text:
            continue
        start = text.index(quote)
        used.add((ref, key, quote))
        yield fact(source, line, key, start, start + len(quote), "model")
