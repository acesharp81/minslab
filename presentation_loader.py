"""File-backed presentation catalog and administrator upload helper."""

from __future__ import annotations

import json
import logging
import re
import threading
import unicodedata
import uuid
from datetime import datetime, timezone
from pathlib import Path


BASE_DIR = Path(__file__).parent
PRESENTATIONS_DIR = BASE_DIR / "presentations"
VIDEO_TYPES = {".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm"}
_catalog_lock = threading.Lock()


def _safe_slug(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", str(value or ""))
    ascii_value = normalized.encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_value).strip("-")[:64]
    return slug or "presentation"


def _unique_slug(title: str) -> str:
    base = _safe_slug(title)
    candidate = base
    suffix = 2
    while (PRESENTATIONS_DIR / candidate).exists():
        candidate = f"{base[:56]}-{suffix}"
        suffix += 1
    return candidate


def presentation_source(slug: str) -> tuple[Path, dict] | None:
    """Only resolve known, local catalog files. Legacy records default to HTML."""
    if not isinstance(slug, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,70}", slug):
        return None
    folder = PRESENTATIONS_DIR / slug
    metadata_path = folder / "presentation.json"
    if folder.is_symlink() or metadata_path.is_symlink():
        return None
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(metadata, dict):
        return None
    name = metadata.get("video_file", "index.html")
    if name != "index.html" and not (
        isinstance(name, str) and re.fullmatch(r"video-[a-f0-9]{32}\.[a-z0-9]+", name)
        and Path(name).suffix in VIDEO_TYPES
    ):
        return None
    target = folder / name
    if target.is_symlink() or not target.is_file():
        return None
    return target, metadata


def presentation_file(slug: str) -> Path | None:
    source = presentation_source(slug)
    return source[0] if source else None


def _metadata_for(folder: Path) -> dict | None:
    source = presentation_source(folder.name)
    if not source:
        return None
    target, metadata = source
    try:
        stat = target.stat()
    except FileNotFoundError:
        return None
    video = target.suffix in VIDEO_TYPES
    slug = folder.name
    title = str(metadata.get("title") or slug).strip()[:120]
    created_at = str(metadata.get("created_at") or "")
    position = metadata.get("position")
    if type(position) is not int or position < 1:
        position = None
    return {
        "id": slug,
        "title": title,
        "date": created_at[:10] or datetime.fromtimestamp(
            stat.st_mtime, tz=timezone.utc
        ).date().isoformat(),
        "kind": "video" if video else "html",
        "summary": "동영상 설명자료" if video else "업로드한 HTML 설명자료",
        "description": "관리자 화면에서 등록한 프레젠테이션 자료입니다.",
        "tags": [target.suffix[1:].upper() if video else "HTML", "PRESENTATION"],
        "url": f"/presentations/view/{slug}/",
        "created_at": created_at,
        "position": position,
        "size_bytes": stat.st_size,
    }


def load_presentations() -> list[dict]:
    """Return newest-first presentations with optional one-based pinned positions."""
    if not PRESENTATIONS_DIR.exists():
        return []
    items = []
    for folder in PRESENTATIONS_DIR.iterdir():
        if folder.is_dir() and not folder.name.startswith("."):
            item = _metadata_for(folder)
            if item:
                items.append(item)
    items.sort(key=lambda item: (item.get("created_at", ""), item["title"]), reverse=True)
    pinned = [item for item in items if item["position"] is not None]
    items = [item for item in items if item["position"] is None]
    for item in sorted(pinned, key=lambda item: (item["position"], item["id"])):
        items.insert(min(item["position"] - 1, len(items)), item)
    for index, item in enumerate(items, start=1):
        item["no"] = f"{index:02d}"
    return items


def presentations_as_json() -> str:
    value = json.dumps(load_presentations(), ensure_ascii=False)
    return value.replace("</", "<\\/")


def validate_title(title: str) -> str:
    clean_title = str(title or "").strip()
    if not clean_title:
        raise ValueError("왼쪽 목록에 표시할 제목을 입력하세요.")
    if len(clean_title) > 120:
        raise ValueError("제목은 120자 이하여야 합니다.")
    return clean_title


def _html_bytes(html: str, filename: str) -> bytes:
    if filename and not str(filename).lower().endswith((".html", ".htm")):
        raise ValueError("HTML 파일만 업로드할 수 있습니다.")
    if not isinstance(html, str) or not html.strip():
        raise ValueError("업로드할 HTML 파일이 비어 있습니다.")
    lowered = html[:100_000].lower()
    if "<html" not in lowered and "<!doctype html" not in lowered:
        raise ValueError("완전한 HTML 문서 파일을 선택하세요.")
    return html.encode("utf-8")


def save_presentation(title: str, html: str, filename: str = "") -> dict:
    return _publish(None, validate_title(title), filename, html=_html_bytes(html, filename))


def update_presentation(slug: str, title: str, html: str | None = None, filename: str = "") -> dict:
    replacement = _html_bytes(html, filename) if html is not None else None
    return _publish(slug or "", validate_title(title), filename, html=replacement)


def publish_video(slug: str | None, title: str, filename: str, staged: Path) -> dict:
    return _publish(slug, validate_title(title), filename, video=staged)


def _publish(slug, title, filename, *, html=None, video=None) -> dict:
    """Publish completed files under a stable URL, preserving dates and pinned positions."""
    with _catalog_lock:
        now = datetime.now(timezone.utc).isoformat()
        old_file = None
        if slug is None:
            PRESENTATIONS_DIR.mkdir(parents=True, exist_ok=True)
            folder = PRESENTATIONS_DIR / _unique_slug(title)
            folder.mkdir()
            metadata = {"created_at": now}
        else:
            source = presentation_source(slug)
            if not source:
                raise ValueError("수정할 설명자료를 찾을 수 없습니다.")
            old_file, metadata = source
            folder = old_file.parent
            metadata["updated_at"] = now

        metadata["title"] = title
        target = old_file
        html_temp = folder / ".index.html.tmp"
        metadata_temp = folder / ".presentation.json.tmp"
        try:
            if video is not None:
                target = folder / f"video-{uuid.uuid4().hex}{Path(filename).suffix.lower()}"
                metadata["video_file"] = target.name
                video.replace(target)
            elif html is not None:
                target = folder / "index.html"
                metadata.pop("video_file", None)
                html_temp.write_bytes(html)
            if video is not None or html is not None:
                metadata["original_filename"] = Path(str(filename or "presentation.html")).name[:255]
            metadata_temp.write_text(
                json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            if html is not None:
                html_temp.replace(target)
            metadata_temp.replace(folder / "presentation.json")
        except Exception:
            html_temp.unlink(missing_ok=True)
            metadata_temp.unlink(missing_ok=True)
            if target and target != old_file:
                target.unlink(missing_ok=True)
            if slug is None:
                folder.rmdir()
            raise
        if old_file and old_file != target:
            try:
                old_file.unlink(missing_ok=True)
            except OSError:
                logging.exception("Replaced presentation file could not be removed")
        return _metadata_for(folder) or {}
