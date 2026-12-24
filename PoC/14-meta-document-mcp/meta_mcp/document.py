"""Position-based editing for manual HWPX templates. No network, storage or model SDK."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

from lxml import etree as ET

from .package import (
    HP,
    PREVIEW_IMAGE,
    PREVIEW_TEXT,
    SECTION,
    SLOT,
    DocumentError,
    blank_preview,
    check_release,
    invalid,
    mark_output,
    pack,
    read_sections,
    serialize,
    unpack,
    xml,
)

MARKS = {
    HP + name: char
    for name, char in (
        ("fwSpace", "\u3000"),
        ("nbSpace", "\u00a0"),
        ("tab", "\t"),
        ("lineBreak", "\n"),
        ("hyphen", "\u00ad"),
    )
}


@dataclass
class Piece:
    start: int
    end: int
    element: ET._Element
    attr: str
    style: str


@dataclass
class Block:
    path: str
    paragraph: ET._Element
    text: str = ""
    pieces: list[Piece] = field(default_factory=list)
    stops: set[int] = field(default_factory=set)
    locked: str = ""

    def add(self, element, attr, style):
        text = getattr(element, attr)
        if text:
            pos = len(self.text)
            self.text += text
            self.pieces.append(Piece(pos, len(self.text), element, attr, style))

    def locate(self, start: int, end: int):
        spans = [p for p in self.pieces if p.start < end and p.end > start]
        covered = sum(min(p.end, end) - max(start, p.start) for p in spans)
        if self.locked or any(start < i < end for i in self.stops) or covered != end - start:
            raise DocumentError(
                "AMBIGUOUS_BINDING", self.locked or "제어 요소를 가로지르는 범위입니다.", [self.path]
            )
        return spans

    def slots(self):
        matches = list(SLOT.finditer(self.text))
        rest = SLOT.sub("", self.text)
        if "{" in rest or "}" in rest:
            raise DocumentError(
                "AMBIGUOUS_BINDING", "잘못되었거나 문단을 넘는 변수가 있습니다.", [self.path]
            )
        for m in matches:
            start, end = m.span()
            if m[1] != m[1].strip():
                raise DocumentError("AMBIGUOUS_BINDING", "변수명 앞뒤 공백을 제거하세요.", [self.path])
            spans = self.locate(start, end)
            yield {
                "field": m[1],
                "block": self.path,
                "range": [start, end],
                "expect": m[0],
                "before": self.text[max(0, start - 12) : start],
                "after": self.text[end : end + 12],
                "styles": [p.style for p in spans],
            }

    def replace(self, binding, value):
        start, end = binding["range"]
        if self.text[start:end] != binding["expect"]:
            raise DocumentError("AMBIGUOUS_BINDING", "원문 위치를 확인할 수 없습니다.", [self.path])
        pieces = self.locate(start, end)
        # Preserve each run and its attributes. Overflow belongs to the final run.
        for piece in pieces:
            current = getattr(piece.element, piece.attr)
            left, right = max(start - piece.start, 0), min(end, piece.end) - piece.start
            n = right - left if piece is not pieces[-1] else len(value)
            setattr(piece.element, piece.attr, current[:left] + value[:n] + current[right:])
            value = value[n:]
        # Recompute line positions on open instead of using stale offsets.
        for cache in self.paragraph.findall(HP + "linesegarray"):
            self.paragraph.remove(cache)


def paragraph(path, element, locked=""):
    b = Block(path, element, locked=locked)
    for run in element:
        if run.tag != HP + "run":
            b.stops.add(len(b.text))
            continue
        style = run.get("charPrIDRef", "")
        for node in run:
            if node.tag != HP + "t":
                b.stops.add(len(b.text))
                if node.tag == HP + "ctrl" and any(
                    ET.QName(n).localname in ("fieldBegin", "fieldEnd")
                    for n in node.iter()
                    if isinstance(n.tag, str)
                ):
                    b.locked = "필드 제어가 있는 문단은 지원하지 않습니다."
                continue
            b.add(node, "text", style)
            for child in node:
                if child.tag in MARKS:
                    b.text += MARKS[child.tag]
                else:
                    b.stops.add(len(b.text))
                    b.locked = "알 수 없는 문자 제어 요소가 있습니다."
                b.add(child, "tail", style)
    return b


def blocks(sections):
    for name, root in sections.items():
        section = SECTION.fullmatch(name)[1]
        for pi, p in enumerate(root.findall(HP + "p")):
            path = f"s{section}/p{pi}"
            yield paragraph(path, p)
            # Only direct cells of top-level tables. Never flatten cell text into the host.
            for ti, table in enumerate(p.findall(f"./{HP}run/{HP}tbl")):
                for ri, row in enumerate(table.findall(HP + "tr")):
                    for ci, cell in enumerate(row.findall(HP + "tc")):
                        ps = cell.findall(f"./{HP}subList/{HP}p")
                        span = cell.find(HP + "cellSpan")
                        complex_cell = (
                            len(ps) != 1
                            or cell.get("protect", "0") not in {"0", "false"}
                            or cell.find(f".//{HP}tbl") is not None
                            or span is None
                            or any(span.get(k) != "1" for k in ("rowSpan", "colSpan"))
                        )
                        lock = "병합·중첩·보호·다문단 셀은 수정할 수 없습니다." if complex_cell else ""
                        for i, nested in enumerate(ps):
                            yield paragraph(f"{path}/t{ti}/r{ri}/c{ci}/p{i}", nested, lock)


def _scan(data):
    parts = unpack(data)
    sections = read_sections(parts)
    places = {b.path: b for b in blocks(sections)}
    bindings = [slot for b in places.values() for slot in b.slots()]
    info = {
        "sha256": hashlib.sha256(data).hexdigest(),
        "blocks": [
            {"block": b.path, "text": b.text, "locked": b.locked, "stops": sorted(b.stops)}
            for b in places.values()
            if b.text
        ],
        "fields": list(dict.fromkeys(m["field"] for m in bindings)),
        "bindings": bindings,
    }
    return parts, sections, places, info


def inspect_template(data: bytes) -> dict:
    return _scan(data)[3]


def _protected_content(sections, edited):
    """Compare copies after masking the only permitted edits. Text is checked separately."""
    for b in blocks(sections):
        if b.path in edited:
            for piece in b.pieces:
                setattr(piece.element, piece.attr, None)
            for cache in b.paragraph.findall(HP + "linesegarray"):
                b.paragraph.remove(cache)
    return {name: serialize(root) for name, root in sections.items()}


def check_selection(info: dict, selection: dict):
    if not isinstance(selection, dict) or selection.get("sha256") != info["sha256"]:
        raise DocumentError("VERSION_MISMATCH", "원본 버전이 바뀌었습니다. 위치를 다시 선택하세요.")
    b = next((b for b in info["blocks"] if b["block"] == selection.get("block")), None)
    span = selection.get("range")
    if (
        b
        and not b["locked"]
        and isinstance(span, list)
        and len(span) == 2
        and all(type(i) is int for i in span)
    ):
        start, end = span
        text = b["text"]
        if (
            0 <= start < end <= len(text)
            and text[start:end] == selection.get("expect")
            and text[max(0, start - 12) : start] == selection.get("before")
            and text[end : end + 12] == selection.get("after")
            and not any(start < i < end for i in b["stops"])
        ):
            return
    raise DocumentError("AMBIGUOUS_BINDING", "선택 위치와 원문이 일치하지 않습니다.")


def render(
    data: bytes, values: dict, sha256: str, *, forbidden=(), selection=None, optional=()
) -> tuple[bytes, dict]:
    """Render one reviewed manual value set against a freshly scanned immutable version."""
    if hashlib.sha256(data).hexdigest() != sha256:
        raise DocumentError("VERSION_MISMATCH", "서식이 변경되었습니다. 최신 버전에서 다시 확인하세요.")
    parts, sections, places, info = _scan(data)
    if selection is not None:
        check_selection(info, selection)
    if not info["fields"]:
        raise DocumentError("AMBIGUOUS_BINDING", "지원하는 위치에 중괄호 변수가 없습니다.")
    if not isinstance(values, dict) or values.keys() - set(info["fields"]):
        raise DocumentError("INVALID_VALUE", "서식에 정의한 변수만 입력하세요.")
    missing = [
        k
        for k in info["fields"]
        if k not in values or (k not in optional and not str(values[k]).strip())
    ]
    if missing:
        raise DocumentError("REVIEW_REQUIRED", "필수값을 확인하세요.", missing)
    for k, v in values.items():
        if (
            not isinstance(v, str)
            or len(v) > 500
            or any(c in v for c in "{}")
            or any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF or ord(c) in (0xFFFE, 0xFFFF) for c in v)
        ):
            raise DocumentError(
                "INVALID_VALUE", "중괄호·제어 문자 없이 한 줄에 500자까지 입력하세요.", [k]
            )
    mark_output(parts)
    result, checked = rewrite(parts, sections, places, info["bindings"], values)
    check_release(checked, tuple(forbidden))
    return result, {
        "ok": True,
        "field_count": len(info["fields"]),
        "binding_count": len(info["bindings"]),
        "source_sha256": sha256,
        "output_sha256": hashlib.sha256(result).hexdigest(),
        "unresolved": [],
        "model_calls": 0,
        "hancom_verified": False,
    }


def rewrite(parts, sections, places, bindings, values):
    """Apply checked, non-overlapping spans to a copy and compare its untouched structure."""
    expected = {key: b.text for key, b in places.items()}
    for m in reversed(bindings):
        key, (start, end) = m["block"], m["range"]
        value = values[m["field"]]
        places[key].replace(m, value)
        expected[key] = expected[key][:start] + value + expected[key][end:]
    edited = {m["block"] for m in bindings}
    changed = {path.split("/")[0] for path in edited}
    output = parts.copy()
    for name, section in sections.items():
        if "s" + SECTION.fullmatch(name)[1] in changed:
            output[name] = serialize(section)
    if PREVIEW_TEXT in parts:
        output[PREVIEW_TEXT] = "\r\n".join(t for t in expected.values() if t).encode()
    if PREVIEW_IMAGE in parts:
        output[PREVIEW_IMAGE] = blank_preview()
    result = pack(output)
    checked = unpack(result)
    new_sections = read_sections(checked)
    if checked != output or {b.path: b.text for b in blocks(new_sections)} != expected:
        invalid("저장한 본문 또는 표를 재검증하지 못했습니다.")
    original_sections = {name: xml(parts[name]) for name in new_sections}
    if _protected_content(original_sections, edited) != _protected_content(new_sections, edited):
        invalid("문서 구조 또는 보호 영역이 바뀌었습니다.")
    return result, checked
