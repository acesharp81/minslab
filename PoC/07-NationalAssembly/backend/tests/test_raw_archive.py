from pathlib import Path
import tempfile
import unittest
import hashlib
from unittest.mock import patch
from zipfile import BadZipFile

from scripts.archive_raw import archive_day, ARCHIVE, DAYS
from app.storage.raw_store import RawStore


class ArchiveTests(unittest.TestCase):
    def test_verified_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            text = b"test"*100000
            path = folder / (hashlib.sha256(text).hexdigest()+".html")
            path.write_bytes(text)
            manifest = path.with_suffix(".manifest.json")
            manifest.write_text("{}")
            archive_day(folder, lambda: None, compact=False)
            self.assertTrue(path.exists())
            self.assertEqual(archive_day(folder, lambda: None, compact=True)[0],1)
            self.assertEqual(RawStore.read_bytes(path), text)
            self.assertTrue(manifest.exists())
            self.assertFalse(path.exists())
            self.assertEqual(archive_day(folder, lambda: None, compact=True)[0],0)
            self.assertNotIn("assembly_caption_message",DAYS)
            self.assertNotIn("ai_audio_chunk",DAYS)

    def test_archive_damage_or_busy_keeps_original(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            text = b"x"*10000
            path = folder / (hashlib.sha256(text).hexdigest()+".json")
            path.write_bytes(text)
            with self.assertRaises(InterruptedError):
                archive_day(folder, lambda: (_ for _ in ()).throw(InterruptedError()), compact=True)
            (folder/ARCHIVE).write_bytes(b"damaged")
            with self.assertRaises(BadZipFile):
                archive_day(folder, lambda: None, compact=True)
            self.assertEqual(path.read_bytes(),text)


    def test_identical_schedule_shares_bytes_not_metadata(self):
        from datetime import datetime, timezone
        from app.adapters.national_assembly.base import SourcePayload
        with tempfile.TemporaryDirectory() as root:
            def save(day, source):
                raw = SourcePayload(source, b"{}", "application/json",
                                    datetime(2026, 12, day, tzinfo=timezone.utc), "https://example.invalid", 200)
                return RawStore(Path(root)).save(raw, parser_version="v")
            first, second = [save(i, "assembly_schedule") for i in [1, 2]]
            self.assertTrue(first.content_path.samefile(second.content_path))
            self.assertNotEqual(first.manifest_path.read_bytes(), second.manifest_path.read_bytes())
            a, b = [save(i, "assembly_caption_message") for i in [1, 2]]
            self.assertFalse(a.content_path.samefile(b.content_path))

    def test_official_recess_blocks_compaction_even_at_zero_live_count(self):
        import json
        from datetime import datetime, timezone
        from scripts.archive_raw import idle
        with tempfile.TemporaryDirectory() as root:
            data = Path(root)
            (data/"processed").mkdir()
            state = {"checked_at":datetime.now(timezone.utc).isoformat(),
                     "executive":{"is_live":False},
                     "assembly":{"live_count":0,"source_status":"OFFICIAL","items":[{"status_text":"15:00 속개예정"}]}}
            (data/"processed/live_status.json").write_text(json.dumps(state))
            with self.assertRaises(InterruptedError):
                idle(data)
