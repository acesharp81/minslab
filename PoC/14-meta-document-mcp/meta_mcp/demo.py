"""Reproducible synthetic documents and manual Hancom acceptance kit."""

import json
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from hwpx import HwpxDocument

from .document import inspect_template, render
from .package import HP, PREVIEW_TEXT, mark_output, pack, serialize, unpack, xml

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "phase1.json"


def fixture(lines):
    doc = HwpxDocument.new()
    doc.paragraphs[0].add_run(lines[0], bold=True, size=16)
    for line in lines[1:]:
        doc.add_paragraph(line)
    parts = unpack(doc.to_bytes())
    section = "Contents/section0.xml"
    tree = xml(parts[section])
    # The fixture generator normally assigns random paragraph IDs.
    for i, node in enumerate(tree.iter(HP + "p"), 1):
        node.set("id", str(i))
    parts[section] = serialize(tree)
    parts[PREVIEW_TEXT] = "\r\n".join(lines).encode()
    return pack(parts)


@lru_cache(maxsize=2)
def example(version=1):
    data = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    lines = data["template"].copy()
    if version == 2:
        lines[0] = "수정안 · " + lines[0]
    source = fixture(lines)
    info = inspect_template(source)
    values = data["values"]
    return source, {**info, "version": version, "values": values}


@lru_cache(maxsize=1)
def kit():
    data = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    source, info = example()
    files = {"A-template.hwpx": source, "B-source.hwpx": fixture(data["evidence"])}
    reports = {}
    for label, key in [
        ("C-result", "values"),
        ("restore", "original"),
        ("short", "short"),
        ("long", "long"),
    ]:
        files[label + ".hwpx"], reports[label] = render(source, data[key], info["sha256"])
    # Reference original is built directly, independently of the production replacement code.
    lines = data["template"].copy()
    for key, value in data["original"].items():
        lines = [line.replace("{" + key + "}", value) for line in lines]
    reference = unpack(fixture(lines))
    mark_output(reference)
    files["original.hwpx"] = pack(reference)
    files["reviewed.json"] = json.dumps(
        {"sha256": info["sha256"], "values": data["values"]}, ensure_ascii=False, indent=2
    ).encode()
    files["report.json"] = json.dumps(reports, indent=2).encode()
    files["CHECK.txt"] = (
        "가상 자료 · 한글 실기 확인용\r\n"
        "1. 한글 제품명과 버전을 기록하고 모든 파일을 엽니다. 복구 경고가 있으면 실패로 기록합니다.\r\n"
        "2. original과 restore의 본문, 글자 속성, 줄과 페이지 배치를 대조합니다.\r\n"
        "3. A와 C를 비교해 제목과 명칭, 날짜와 장소, 고정 문구를 확인합니다.\r\n"
        "4. short와 long에서 잘림·겹침을 확인합니다. 문구를 수정하고 다른 이름으로 저장한 뒤 다시 엽니다.\r\n"
        "5. 미리보기에 원본 문구가 남았는지 확인합니다. 검사 결과와 파일별 결함을 기록합니다.\r\n"
    ).encode("utf-8-sig")
    return files


@lru_cache(maxsize=1)
def verification_zip():
    buf = BytesIO()
    with ZipFile(buf, "w", ZIP_DEFLATED) as bundle:
        for name, content in kit().items():
            bundle.writestr(name, content)
    return buf.getvalue()
