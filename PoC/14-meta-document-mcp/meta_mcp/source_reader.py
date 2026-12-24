"""Parse HWPX in a short-lived worker. Receive bytes on stdin, never a user path."""

import json
import sys

from .document import blocks
from .package import MANIFEST, OUTPUT_MARK, DocumentError, read_sections, unpack, xml

FILE_BYTES = 1024 * 1024
MAX_TEXT = 16000
MAX_BLOCKS = 400


def read_document(data):
    if len(data) > FILE_BYTES:
        raise DocumentError("INVALID_VALUE", "HWPX는 한 파일에 1 MiB까지 등록할 수 있습니다.")
    result = []
    size = 0
    parts = unpack(data)
    if any(n.get("name") == OUTPUT_MARK for n in xml(parts[MANIFEST]).iter()):
        raise DocumentError(
            "INVALID_VALUE",
            "메타문서MCP 생성본은 근거로 등록할 수 없습니다. 원본 업무자료를 선택하세요.",
        )
    for block in blocks(read_sections(parts)):
        if not block.text.strip() or block.locked:
            continue
        size += len(block.text)
        if len(result) >= MAX_BLOCKS or size > MAX_TEXT:
            raise DocumentError("INVALID_VALUE", "자료를 400개 문단, 16,000자 이내로 줄여 주세요.")
        result.append({"block": block.path, "text": block.text})
    return result


if __name__ == "__main__":
    import resource

    resource.setrlimit(resource.RLIMIT_CPU, (3, 4))
    resource.setrlimit(resource.RLIMIT_AS, (256 << 20, 256 << 20))
    try:
        print(json.dumps(read_document(sys.stdin.buffer.read(FILE_BYTES + 1))))
    except DocumentError as exc:
        print(json.dumps(exc.response()))
    except (MemoryError, OverflowError, ValueError, TypeError):
        sys.exit(1)
