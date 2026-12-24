"""Bounded admin video uploads and seekable public presentation responses."""

from __future__ import annotations

import asyncio
import fcntl
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from urllib.parse import quote, unquote

import presentation_loader as catalog


MAX_VIDEO_BYTES = 200 * 1024 * 1024
MAX_PART_BYTES = 16 * 1024 * 1024


class VideoTooLarge(ValueError):
    pass


def _check_video(path: Path, extension: str) -> None:
    # Force a local media demuxer and exclude audio-only files with cover art.
    webm = extension == ".webm"
    with path.open("rb") as source:
        head = source.read(128)
    if webm and not (head.startswith(b"\x1aE\xdf\xa3") and b"webm" in head):
        raise ValueError("WebM 동영상 파일을 선택하세요.")
    if not webm and head[4:8] not in (b"ftyp", b"moov", b"mdat", b"wide", b"free"):
        raise ValueError("MP4, M4V 또는 MOV 동영상 파일을 선택하세요.")
    # The systemd service PATH contains only the Python virtual environment.
    ffprobe = shutil.which("ffprobe") or shutil.which("ffprobe", path=os.defpath)
    if not ffprobe:
        raise OSError("서버에서 동영상 검사 도구(ffprobe)를 찾을 수 없습니다.")
    try:
        result = subprocess.run(
            [ffprobe, "-v", "error", "-protocol_whitelist", "file",
             "-f", "matroska" if webm else "mov", "-select_streams", "V:0",
             "-show_entries", "stream=width,height", "-of", "csv=p=0", str(path)],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError("동영상 확인 시간이 초과되었습니다.") from exc
    if result.returncode or not re.match(rb"^[1-9]\d*,[1-9]\d*", result.stdout):
        raise ValueError("영상 트랙을 확인할 수 없습니다. 동영상 파일을 확인하세요.")


def _append_part(upload_id, start, total, part, slug, title, filename):
    staging = catalog.PRESENTATIONS_DIR / ".uploads"
    staging.mkdir(parents=True, exist_ok=True)
    if start == 0:
        # Discard abandoned transfers on the next upload after a day of inactivity.
        cutoff = time.time() - 86400
        for old in staging.glob("*.part"):
            try:
                if old.stat().st_mtime < cutoff:
                    old.unlink(missing_ok=True)
            except FileNotFoundError:
                pass
    path = staging / f"{upload_id}-{total}.part"
    try:
        output = path.open("xb" if start == 0 else "r+b")
    except (FileNotFoundError, FileExistsError) as exc:
        raise ValueError("업로드를 처음부터 다시 시도하세요.") from exc
    with output:
        fcntl.flock(output, fcntl.LOCK_EX)
        if output.seek(0, os.SEEK_END) != start:
            raise ValueError("동영상 조각 순서가 맞지 않습니다.")
        try:
            output.write(part)
            output.flush()
            if output.tell() < total:
                return None
            _check_video(path, Path(filename).suffix.lower())
            return catalog.publish_video(slug, title, filename, path)
        except Exception:
            path.unlink(missing_ok=True)
            raise


async def receive_video(headers, receive, method):
    """Accept sequential Content-Range requests without buffering a full video."""
    title = catalog.validate_title(unquote(headers.get("x-presentation-title", "")))
    slug = headers.get("x-presentation-id", "") if method == "PUT" else None
    if method == "PUT" and not catalog.presentation_source(slug):
        raise ValueError("수정할 설명자료를 찾을 수 없습니다.")
    filename = Path(unquote(headers.get("x-filename", "")).replace("\\", "/")).name
    if Path(filename).suffix.lower() not in catalog.VIDEO_TYPES or len(filename) > 255:
        raise ValueError("MP4, M4V, MOV, WebM 동영상 파일을 선택하세요.")
    upload_id = headers.get("x-upload-id", "")
    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", headers.get("content-range", ""))
    if not match or not re.fullmatch(r"[a-f0-9]{32}", upload_id):
        raise ValueError("동영상 업로드 정보가 올바르지 않습니다.")
    start, end, total = map(int, match.groups())
    if total > MAX_VIDEO_BYTES:
        raise VideoTooLarge("동영상은 최대 200MB까지 등록할 수 있습니다.")
    expected = end - start + 1
    if not (start <= end < total) or expected > MAX_PART_BYTES:
        raise ValueError("동영상 전송 범위가 올바르지 않습니다.")
    part = bytearray()
    while True:
        message = await receive()
        if message["type"] != "http.request":
            raise ValueError("동영상 업로드가 중단되었습니다.")
        chunk = message.get("body", b"")
        if len(part) + len(chunk) > expected:
            raise ValueError("동영상 크기가 전송 범위를 초과했습니다.")
        part.extend(chunk)
        if not message.get("more_body"):
            break
    if len(part) != expected:
        raise ValueError("동영상 일부가 누락되었습니다.")
    return await asyncio.to_thread(_append_part, upload_id, start, total, part, slug, title, filename)


def _byte_range(value: str, size: int) -> tuple[int, int]:
    match = re.fullmatch(r"bytes=(\d{0,20})-(\d{0,20})", value.strip(), re.I)
    if not match or not any(match.groups()):
        raise ValueError
    first, last = match.groups()
    if not first:
        start, end = max(0, size - int(last)), size - 1
    else:
        start = int(first)
        end = min(int(last), size - 1) if last else size - 1
    if start > end:
        raise ValueError
    return start, end


async def stream_video(send, path, metadata, method, range_header, download):
    with path.open("rb") as source:
        size = os.fstat(source.fileno()).st_size
        headers = [
            (b"content-type", catalog.VIDEO_TYPES[path.suffix].encode()),
            (b"accept-ranges", b"bytes"),
            (b"cache-control", b"no-store"),
            (b"x-content-type-options", b"nosniff"),
            (b"cross-origin-resource-policy", b"same-origin"),
        ]
        if download:
            filename = quote(metadata.get("original_filename") or path.name, safe="")
            headers.append((b"content-disposition", f"attachment; filename*=UTF-8''{filename}".encode()))
        status, start, end = 200, 0, size - 1
        if range_header:
            try:
                start, end = _byte_range(range_header, size)
            except ValueError:
                headers.extend([(b"content-range", f"bytes */{size}".encode()), (b"content-length", b"0")])
                await send({"type": "http.response.start", "status": 416, "headers": headers})
                await send({"type": "http.response.body", "body": b""})
                return
            status = 206
            headers.append((b"content-range", f"bytes {start}-{end}/{size}".encode()))
        remaining = end - start + 1
        headers.append((b"content-length", str(remaining).encode()))
        await send({"type": "http.response.start", "status": status, "headers": headers})
        source.seek(start)
        while method != "HEAD" and remaining:
            chunk = await asyncio.to_thread(source.read, min(remaining, 512 * 1024))
            if not chunk:
                break
            remaining -= len(chunk)
            await send({"type": "http.response.body", "body": chunk, "more_body": True})
        await send({"type": "http.response.body", "body": b""})
