"""Create portable HWPX forms from reviewed spans. Never store the author's original."""

import base64
import hashlib
import json
import subprocess
import sys
from functools import lru_cache
from itertools import pairwise

from lxml import etree as ET

from .demo import fixture
from .document import _scan, inspect_template, render, rewrite
from .evidence import _READERS, ROOT, clean
from .metadata import MAX_SPANS, check_rules, defaults, recommend
from .package import (
    MANIFEST,
    OUTPUT_MARK,
    SLOT,
    DocumentError,
    pack,
    serialize,
    unique_keys,
    unpack,
    xml,
)
from .source_reader import FILE_BYTES, MAX_BLOCKS, MAX_TEXT

META_NAME = "metadoc.fields.v1"
MAX_REQUEST = 1800000


def encode(data):
    return base64.b64encode(data).decode("ascii")


def reject(msg):
    raise DocumentError("INVALID_VALUE", msg)


def decode(value):
    if not isinstance(value, str):
        reject("HWPX 파일을 선택하세요.")
    try:
        data = base64.b64decode(value, validate=True)
    except ValueError:
        reject("파일을 읽을 수 없습니다.")
    if not 0 < len(data) <= FILE_BYTES:
        reject("양식 HWPX는 1 MiB까지 지원합니다.")
    return data


def bounded(data):
    info = inspect_template(data)
    if (
        len(info["blocks"]) > MAX_BLOCKS
        or sum(len(p["text"]) for p in info["blocks"]) > MAX_TEXT
        or len(info["bindings"]) > MAX_SPANS
        or len(info["fields"]) > 40
    ):
        reject("400문단, 16,000자, 변수 40개, 삽입 120곳 이내의 양식을 사용하세요.")
    return info


def manifest(parts):
    tree = xml(parts[MANIFEST])
    meta = tree.find("./{*}metadata")
    if meta is None:
        reject("문서 속성 영역이 없는 파일입니다.")
    return tree, meta


def read_spec(data):
    _, meta = manifest(unpack(data))
    items = [n for n in meta if n.get("name") == META_NAME]
    if not items:
        return None
    if len(items) != 1 or len(items[0].text or "") > 100000:
        reject("양식 설정이 중복되었거나 너무 큽니다.")
    try:
        spec = json.loads(
            base64.b64decode(items[0].text or "", validate=True), object_pairs_hook=unique_keys
        )
    except (ValueError, RecursionError):
        reject("양식의 작성 조건을 읽을 수 없습니다.")
    validate_spec(spec)
    return spec


def validate_spec(spec):
    if not isinstance(spec, dict) or set(spec) != {"name", "version", "rules"}:
        reject("양식 이름과 버전, 변수를 확인하세요.")
    clean(spec["name"], 60, "양식 이름은 60자 이내로 입력하세요.")
    if type(spec["version"]) is not int or not 1 <= spec["version"] <= 9999:
        reject("양식 버전을 확인하세요.")
    check_rules(spec["rules"])


def set_spec(parts, spec=None):
    """Clear descriptive metadata. Keep instructions in the form only, never in the final document."""
    tree, meta = manifest(parts)
    for node in list(meta):
        if node.get("name") in (META_NAME, OUTPUT_MARK):
            meta.remove(node)
        elif (
            isinstance(node.tag, str)
            and ET.QName(node).localname == "title"
            or node.get("name", "").casefold()
            in (
                "creator",
                "subject",
                "description",
                "lastsaveby",
                "keyword",
                "author",
                "keywords",
            )
        ):
            node.text = None
    if spec is not None:
        ns = ET.QName(meta).namespace
        if not ns:
            reject("지원하지 않는 HWPX 문서 속성입니다.")
        item = ET.SubElement(meta, "{" + ns + "}meta", name=META_NAME, content="text")
        item.text = encode(json.dumps(spec, ensure_ascii=False, separators=(",", ":")).encode())
    parts[MANIFEST] = serialize(tree)


def draft(params):
    if not isinstance(params, dict) or set(params) not in ({"text", "purpose"}, {"hwpx", "purpose"}):
        reject("양식 본문이나 HWPX를 선택하세요.")
    purpose = clean(params["purpose"], 200, "활용 목적을 200자 이내로 적어 주세요.", optional=True)
    if "text" in params:
        text = params["text"]
        if (
            not isinstance(text, str)
            or not text.strip()
            or len(text) > MAX_TEXT
            or len(text.splitlines()) > MAX_BLOCKS
        ):
            reject("양식 본문을 400줄, 16,000자 이내로 작성하세요.")
        lines = text.splitlines()
        for line in lines:
            clean(line, MAX_TEXT, "제어 문자 대신 공백을 사용하세요.", optional=True)
        data = fixture(lines)
    else:
        data = decode(params["hwpx"])
    info = bounded(data)
    spec = read_spec(data)
    if spec and {r["label"] for r in spec["rules"].values()} != set(info["fields"]):
        spec = None
    rules = (
        spec["rules"] if spec else {f"f{i}": defaults(name) for i, name in enumerate(info["fields"], 1)}
    )
    by_label = {r["label"]: key for key, r in rules.items()}
    spans = [
        {"id": by_label[b["field"]], "block": b["block"], "range": b["range"], "expect": b["expect"]}
        for b in info["bindings"]
    ]
    return {
        "hwpx": encode(data),
        "sha256": info["sha256"],
        "blocks": info["blocks"],
        "rules": rules,
        "spans": spans,
        "name": spec["name"] if spec else "",
        "version": spec["version"] if spec else 0,
        "suggestions": recommend(info, purpose),
    }


def checked_spans(places, raw, rules, initial):
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_SPANS:
        reject("양식에 삽입 위치를 1~120곳 지정하세요.")
    edits = []
    seen = set()
    for span in raw:
        if not isinstance(span, dict) or set(span) != {"id", "block", "range", "expect"}:
            reject("선택 범위를 확인하세요.")
        key, path, pos = span["id"], span["block"], span["range"]
        if (
            not isinstance(key, str)
            or key not in rules
            or not isinstance(path, str)
            or path not in places
            or not isinstance(pos, list)
            or len(pos) != 2
            or any(type(v) is not int for v in pos)
        ):
            reject("변수와 선택 위치가 맞지 않습니다.")
        a, b = pos
        p = places[path]
        if not (0 <= a < b <= len(p.text) and p.text[a:b] == span["expect"] and span["expect"].strip()):
            raise DocumentError("AMBIGUOUS_BINDING", "선택한 글자와 원문이 다릅니다.", [key])
        p.locate(a, b)
        seen.add(key)
        edits.append({**span, "field": key})
    if seen != set(rules):
        reject("연결된 위치가 없는 변수가 있습니다.")
    edits.sort(key=lambda e: (e["block"], e["range"][0]))
    for left, right in pairwise(edits):
        if left["block"] == right["block"] and left["range"][1] > right["range"][0]:
            raise DocumentError("AMBIGUOUS_BINDING", "겹치는 변수 범위를 해제하고 다시 지정하세요.")
    original = {(b["block"], *b["range"]) for b in initial}
    chosen = {(b["block"], *b["range"]) for b in edits}
    if original - chosen:
        reject("기존 중괄호 변수는 전체 범위를 한 항목에 연결해야 합니다.")
    return edits


def stripped(data):
    parts = unpack(data)
    set_spec(parts)
    return pack(parts)


def verify(data, forbidden=()):
    info = bounded(data)
    spec = read_spec(data)
    if not spec or {r["label"] for r in spec["rules"].values()} != set(info["fields"]):
        reject("양식의 변수와 작성 조건이 다릅니다. 양식 만들기에서 다시 저장하세요.")
    # Re-open from the portable file alone. A dry run detects unsupported objects and stale content.
    bare = stripped(data)
    _, report = render(
        bare,
        {label: "●" for label in info["fields"]},
        hashlib.sha256(bare).hexdigest(),
        forbidden=forbidden,
    )
    if report["binding_count"] != len(info["bindings"]):
        reject("재연결한 위치 수가 다릅니다.")
    return {**spec, **info}


def publish(params):
    if not isinstance(params, dict) or set(params) != {"hwpx", "sha256", "spans", "spec", "forbid"}:
        reject("양식의 저장 항목을 확인하세요.")
    data = decode(params["hwpx"])
    if hashlib.sha256(data).hexdigest() != params["sha256"]:
        raise DocumentError("VERSION_MISMATCH", "양식 원본이 변경되었습니다.")
    spec = params["spec"]
    validate_spec(spec)
    banned = params["forbid"]
    if not isinstance(banned, list) or len(banned) > 20:
        reject("제외 문구는 20개까지 지정하세요.")
    for word in banned:
        clean(word, 100, "제외 문구는 100자까지 지정하세요.")
    bounded(data)
    parts, sections, places, info = _scan(data)
    rules = spec["rules"]
    edits = checked_spans(places, params["spans"], rules, info["bindings"])
    # Examples must not leak through a duplicate in a header, note or a forgotten paragraph.
    old = {
        m["expect"] for m in edits if len(m["expect"].strip()) >= 4 and not SLOT.fullmatch(m["expect"])
    }
    values = {key: "{" + r["label"] + "}" for key, r in rules.items()}
    set_spec(parts, spec)
    form, _ = rewrite(parts, sections, places, edits, values)
    if len(form) > FILE_BYTES:
        reject("저장한 양식의 크기가 1 MiB를 넘었습니다.")
    forbidden = tuple(old.union(banned))
    if any(word in json.dumps(spec, ensure_ascii=False) for word in forbidden):
        reject("양식 이름이나 작성 조건에 삭제할 예시 문구가 들어 있습니다.")
    final = verify(form, forbidden)
    if len(final["bindings"]) != len(edits):
        reject("저장한 양식에 예상하지 못한 위치가 있습니다.")
    return {"hwpx": encode(form), "info": final}


@lru_cache(maxsize=1)
def example_form():
    item = draft(
        {
            "text": "{사업명} 추진 보고\n사업명: {사업명}\n담당부서: {담당부서}\n예산: {예산}",
            "purpose": "사업별 추진 보고",
        }
    )
    package = publish(
        {
            "hwpx": item["hwpx"],
            "sha256": item["sha256"],
            "spans": item["spans"],
            "forbid": [],
            "spec": {"name": "사업 추진 보고", "rules": item["rules"], "version": 1},
        }
    )
    return decode(package["hwpx"])


def task(action, params):
    if action == "context":
        from . import proposals

        if not isinstance(params, dict) or params.keys() != {
            "hwpx",
            "sha256",
            "purpose",
            "protected",
            "selection",
        }:
            reject("양식과 문맥 추천 범위를 확인하세요.")
        original = draft({"hwpx": params["hwpx"], "purpose": params["purpose"]})
        return proposals.analyze(original, params)
    if action == "inspect":
        return draft(params)
    if action == "publish":
        return publish(params)
    if action == "load":
        return verify(decode(params["hwpx"]))
    if action == "generate":
        data = decode(params["hwpx"])
        if hashlib.sha256(data).hexdigest() != params["sha256"]:
            raise DocumentError("VERSION_MISMATCH", "저장한 양식이 변경되었습니다.")
        rules = read_spec(data)["rules"]
        bare = stripped(data)
        optional = [r["label"] for r in rules.values() if not r["required"]]
        result, report = render(
            bare, params["values"], hashlib.sha256(bare).hexdigest(), optional=optional
        )
        report["source_sha256"] = params["sha256"]
        return {"hwpx": encode(result), "report": report}
    reject("양식 작업을 확인하세요.")


def run(action, params):
    """Bound parsing and rendering of uploaded packages outside of the web process."""
    raw = json.dumps([action, params], ensure_ascii=False).encode()
    if len(raw) > MAX_REQUEST:
        reject("양식 요청 크기가 한도를 넘었습니다.")
    if not _READERS.acquire(blocking=False):
        raise DocumentError("BUSY", "다른 문서를 처리하고 있습니다. 잠시 후 다시 시도하세요.")
    try:
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "meta_mcp.forms"],
            input=raw,
            env={"LANG": "C.UTF-8", "PYTHONNOUSERSITE": "1"},
            cwd=ROOT,
            capture_output=True,
            timeout=10,
            check=True,
        )
        result = json.loads(proc.stdout)
    except (ValueError, OSError, subprocess.SubprocessError):
        reject("양식을 처리할 수 없습니다. 본문과 일반 표로 구성된 작은 HWPX를 사용하세요.")
    finally:
        _READERS.release()
    if not result["ok"]:
        raise DocumentError(result["code"], result["message"], result["fields"])
    return result["data"]


if __name__ == "__main__":
    import resource

    resource.setrlimit(resource.RLIMIT_CPU, (5, 6))
    resource.setrlimit(resource.RLIMIT_AS, (384 << 20, 384 << 20))
    try:
        verb, payload = json.loads(sys.stdin.buffer.read(MAX_REQUEST + 1), object_pairs_hook=unique_keys)
        print(json.dumps({"ok": True, "data": task(verb, payload)}, ensure_ascii=False))
    except DocumentError as exc:
        print(json.dumps(exc.response(), ensure_ascii=False))
