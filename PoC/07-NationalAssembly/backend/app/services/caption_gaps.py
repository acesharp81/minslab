"""Select only intervals without an official receipt. All times are UTC capture times."""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
import subprocess

GRACE = timedelta(seconds=45)


def uncovered(start: datetime, end: datetime, detected: datetime, now: datetime,
              receipts: list[datetime], *, closing: bool = False) -> list[tuple[datetime, datetime]]:
    """Surround the chunk by 45 s on both sides so gaps can span file boundaries."""
    left = max(detected, start - GRACE)
    windows = []
    for right in [*receipts, now]:
        if right < left:
            continue
        lo, hi = max(start, left), min(end, right)
        if hi > lo and (right - left >= GRACE or (closing and not receipts)):
            windows.append((lo, hi))
        left = right
    return windows


def clip(source: Path, dest: Path, offset: float, duration: float) -> None:
    subprocess.run([
        "ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-ss", str(offset),
        "-i", str(source), "-t", str(duration), "-c:a", "copy", str(dest),
    ], timeout=20, check=True, capture_output=True)


def silent(path: Path) -> bool:
    # Very conservative peak gate. Even a short quiet response is kept.
    # Decoding errors must never be mistaken for silence.
    result = subprocess.run([
        "ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(path),
        "-ac", "1", "-ar", "16000", "-f", "s16le", "-",
    ], capture_output=True, timeout=25, check=True)
    if not result.stdout:
        raise ValueError("Audio decoding returned no samples")
    samples = memoryview(result.stdout).cast("h")
    return max(samples) < 58 and min(samples) > -58
