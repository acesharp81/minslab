"""Bounded HWPX package reader. No archive members are extracted to disk."""

from __future__ import annotations

import re
import zlib
from functools import lru_cache
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

from lxml import etree as ET

MAX_BYTES = 16 * 1024 * 1024
MAX_EXPANDED = 48 * 1024 * 1024
HP = "{http://www.hancom.co.kr/hwpml/2011/paragraph}"
HS = "{http://www.hancom.co.kr/hwpml/2011/section}"
SECTION = re.compile(r"Contents/section(\d+)\.xml")
SLOT = re.compile(r"\{([\w가-힣][\w .()/-]{0,79})\}")
PREVIEW_TEXT = "Preview/PrvText.txt"
PREVIEW_IMAGE = "Preview/PrvImage.png"
MANIFEST = "Contents/content.hpf"
OUTPUT_MARK = "metadoc.output.v1"
MIME = b"application/hwp+zip"


class DocumentError(ValueError):
    def __init__(self, code: str, message: str, fields=()):
        super().__init__(message)
        self.code = code
        self.fields = list(fields)

    def response(self):
        return {"ok": False, "code": self.code, "message": str(self), "fields": self.fields}


def invalid(message):
    raise DocumentError("OUTPUT_INVALID", message)


def unique_keys(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise DocumentError("INVALID_VALUE", "입력 JSON에 같은 키가 두 번 있습니다.")
    return data


def xml(data: bytes):
    parser = ET.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, recover=False)
    try:
        root = ET.fromstring(data, parser)
    except ET.XMLSyntaxError:
        invalid("문서 XML을 읽을 수 없습니다.")
    if root.getroottree().docinfo.doctype:
        invalid("DTD를 포함한 파일은 처리하지 않습니다.")
    return root


def serialize(root) -> bytes:
    return ET.tostring(root, encoding="UTF-8", xml_declaration=True, standalone=True)


def mark_output(parts):
    """Identify generated documents across jobs without embedding a user or job identifier."""
    tree = xml(parts[MANIFEST])
    meta = tree.find("./{*}metadata")
    if meta is None or not ET.QName(meta).namespace:
        invalid("생성본을 표시할 문서 속성 영역이 없습니다.")
    if not any(n.get("name") == OUTPUT_MARK for n in meta):
        tag = ET.QName(ET.QName(meta).namespace, "meta")
        ET.SubElement(meta, tag, name=OUTPUT_MARK, content="text").text = "generated"
    parts[MANIFEST] = serialize(tree)


def pack(parts: dict[str, bytes]) -> bytes:
    # Rebuild ZIP headers to avoid carrying archived comments and stale extra fields.
    out = BytesIO()
    with ZipFile(out, "w") as archive:
        for name, body in parts.items():
            archive.writestr(ZipInfo(name), body, ZIP_STORED if name == "mimetype" else ZIP_DEFLATED)
    return out.getvalue()


def unpack(data: bytes) -> dict[str, bytes]:
    if len(data) > MAX_BYTES:
        invalid("압축 파일은 16 MiB까지 지원합니다.")
    parts = {}
    try:
        with ZipFile(BytesIO(data)) as archive:
            entries = archive.infolist()
            if not entries or len(entries) > 512 or sum(x.file_size for x in entries) > MAX_EXPANDED:
                invalid("파일 수 또는 압축 해제 크기가 한도를 넘었습니다.")
            seen = set()
            for item in entries:
                name = item.filename
                if (
                    name.casefold() in seen
                    or "\\" in name
                    or ":" in name
                    or item.orig_filename != name
                    or any(p in ("", ".", "..") for p in name.rstrip("/").split("/"))
                    or item.flag_bits & 1
                    or item.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
                ):
                    invalid("중복·암호화 또는 지원하지 않는 압축 항목입니다.")
                seen.add(name.casefold())
                if not item.is_dir():
                    parts[name] = archive.read(item)
    except (BadZipFile, EOFError, RuntimeError, OSError, zlib.error, UnicodeError):
        invalid("정상적인 HWPX 압축 파일이 아닙니다.")
    if (
        parts.get("mimetype") != MIME
        or not {"Contents/header.xml", MANIFEST, "META-INF/container.xml", "version.xml"} <= parts.keys()
    ):
        invalid("필수 HWPX 항목이 없습니다.")
    return parts


def read_sections(parts: dict[str, bytes]) -> dict[str, ET._Element]:
    """Validate manifest targets and use spine order, never paragraph IDs or ZIP order."""
    sections = {}
    package = xml(parts[MANIFEST])
    targets = {}
    for item in package.findall("./{*}manifest/{*}item"):
        key, href = item.get("id"), item.get("href")
        if not key or key in targets or href not in parts:
            invalid("문서 내부 파일 참조가 올바르지 않습니다.")
        targets[key] = href
    for item in package.findall("./{*}spine/{*}itemref"):
        name = targets.get(item.get("idref"))
        if not name or name in sections:
            invalid("문서 읽기 순서에 중복 또는 잘못된 참조가 있습니다.")
        if SECTION.fullmatch(name):
            root = xml(parts[name])
            if root.tag != HS + "sec":
                invalid("지원하지 않는 HWPX 섹션입니다.")
            sections[name] = root
    if not sections or set(sections) != {n for n in parts if SECTION.fullmatch(n)}:
        invalid("섹션과 문서 목록이 일치하지 않습니다.")
    for name, body in parts.items():
        if name not in sections and name.endswith((".xml", ".rdf")):
            xml(body)
    return sections


@lru_cache(maxsize=1)
def blank_preview() -> bytes:
    # A known empty page from the pinned library, never the source thumbnail.
    from hwpx import HwpxDocument

    return unpack(HwpxDocument.new().to_bytes())[PREVIEW_IMAGE]


def check_release(parts: dict[str, bytes], forbidden: tuple[str, ...]):
    """Only accept a narrow text-only package. Unknown payloads fail closed."""
    allowed = {
        "mimetype",
        "version.xml",
        "settings.xml",
        "Contents/header.xml",
        MANIFEST,
        "META-INF/manifest.xml",
        "META-INF/container.xml",
        "META-INF/container.rdf",
        PREVIEW_TEXT,
        PREVIEW_IMAGE,
    }
    for name, content in parts.items():
        if name not in allowed and not SECTION.fullmatch(name):
            invalid("첨부·그림·이력 등 잔존 여부를 검사할 수 없는 항목이 있어 출력을 중단했습니다.")
        if name == PREVIEW_IMAGE:
            if content != blank_preview():
                invalid("이전 미리보기 이미지가 남았습니다.")
            continue
        if name == PREVIEW_TEXT:
            texts = [content.decode("utf-8")]
        elif name == "mimetype":
            continue
        else:
            root = xml(content)
            texts = ["".join(root.itertext())]
            for el in root.iter():
                if not isinstance(el.tag, str) or ET.QName(el).localname in {
                    "memo",
                    "memoShape",
                    "trackChange",
                    "trackChangeAuthor",
                    "ole",
                    "script",
                    "encrypted-data",
                }:
                    invalid("메모·변경 이력 또는 검증할 수 없는 개체가 남아 있습니다.")
                texts.extend(el.attrib.values())
        for text in texts:
            if SLOT.search(text):
                invalid("지원하지 않는 위치에 미치환 변수가 남았습니다.")
            if any(value and value in text for value in forbidden):
                invalid("제거할 이전 문구가 남아 있습니다.")
