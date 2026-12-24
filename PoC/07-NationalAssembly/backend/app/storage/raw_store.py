from __future__ import annotations

import hashlib
import json
import os
import tempfile
from zipfile import ZipFile
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from ..adapters.national_assembly.base import SourcePayload


@dataclass(frozen=True, slots=True)
class RawArtifact:
    content_hash: str
    content_path: Path
    manifest_path: Path
    duplicate: bool


class RawStore:
    def __init__(self, root: Path):
        self.root = Path(root)

    @staticmethod
    def read_bytes(path: Path) -> bytes:
        """Resolve a stored content_path unchanged, including archived responses."""
        path = Path(path)
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            with ZipFile(path.parent / "payloads.zip") as archive:
                try:
                    data = archive.read(path.name)
                except KeyError as exc:
                    raise FileNotFoundError(path) from exc
        if hashlib.sha256(data).hexdigest() != path.stem:
            raise ValueError("raw content hash mismatch")
        return data

    def save(self, payload: SourcePayload, *, parser_version: str) -> RawArtifact:
        content_hash = hashlib.sha256(payload.content).hexdigest()
        day = payload.retrieved_at.strftime("%Y/%m/%d")
        directory = self.root / payload.source_key / day
        directory.mkdir(parents=True, exist_ok=True)

        detected_format = self._detect_format(payload.content, payload.content_type)
        extension = f".{detected_format}"
        content_path = directory / f"{content_hash}{extension}"
        manifest_path = directory / f"{content_hash}.manifest.json"
        duplicate = content_path.exists()
        if not duplicate and (directory / "payloads.zip").is_file():
            try:
                duplicate = self.read_bytes(content_path) == payload.content
            except FileNotFoundError:
                pass

        if not duplicate:
            # Only immutable, byte-identical list responses can share local blocks.
            # Every dated path and its retrieval metadata remain independent.
            shared = False
            if payload.source_key in {
                "assembly_live_list", "assembly_live_play", "assembly_schedule",
                "executive_ministry_briefing_list", "executive_ministry_press_release_list",
                "executive_state_council_list", "president_state_council_list",
                "ktv_broadcast_schedule", "ktv_onair_schedule",
            }:
                previous = (payload.retrieved_at - timedelta(days=1)).strftime("%Y/%m/%d")
                candidate = self.root / payload.source_key / previous / content_path.name
                try:
                    if (candidate.is_file() and not candidate.is_symlink()
                            and candidate.read_bytes() == payload.content):
                        os.link(candidate, content_path, follow_symlinks=False)
                        shared = True
                except OSError:
                    pass  # Unsupported filesystem or concurrent rotation.
            if not shared:
                self._atomic_write_bytes(content_path, payload.content)

        manifest = {
            "source_type": payload.source_key,
            "source_url": payload.source_url,
            "retrieved_at": payload.retrieved_at.isoformat(),
            "content_hash": content_hash,
            "content_type": payload.content_type,
            "detected_format": detected_format,
            "http_status": payload.http_status,
            "parser_version": parser_version,
            "duplicate_content": duplicate,
        }
        self._atomic_write_bytes(
            manifest_path,
            json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8"),
        )
        return RawArtifact(content_hash, content_path, manifest_path, duplicate)

    @staticmethod
    def _detect_format(content: bytes, content_type: str) -> str:
        if content.startswith(b"%PDF-"):
            return "pdf"
        prefix = content.lstrip()[:1]
        if prefix in {b"{", b"["}:
            return "json"
        lowered = content_type.lower()
        if content.startswith(b"ID3") or "audio/mpeg" in lowered or "audio/mp3" in lowered:
            return "mp3"
        if content.startswith(b"RIFF") and content[8:12] == b"WAVE":
            return "wav"
        if prefix == b"<" and "html" in lowered:
            return "html"
        if prefix == b"<":
            return "xml"
        if "json" in lowered:
            return "json"
        if "html" in lowered:
            return "html"
        if "pdf" in lowered:
            return "pdf"
        if "audio" in lowered:
            return "audio"
        return "xml"

    @staticmethod
    def _atomic_write_bytes(path: Path, content: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        try:
            with os.fdopen(descriptor, "wb") as temporary:
                temporary.write(content)
                temporary.flush()
                os.fsync(temporary.fileno())
            os.replace(temporary_name, path)
        except Exception:
            try:
                os.unlink(temporary_name)
            except FileNotFoundError:
                pass
            raise
