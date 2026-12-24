from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote

import main
import presentation_loader
import presentation_video


async def call_app(path: str, method: str = "GET", payload: dict | bytes | None = None, *, headers=None):
    sent = []
    path, _, query = path.partition("?")
    raw_body = b""
    if isinstance(payload, bytes):
        raw_body = payload
    elif payload is not None:
        raw_body = json.dumps(payload, ensure_ascii=False).encode()
    request_headers = {"content-type": "application/json", "content-length": str(len(raw_body)), **(headers or {})}
    delivered = False

    async def receive():
        nonlocal delivered
        if not delivered:
            delivered = True
            return {"type": "http.request", "body": raw_body, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": method,
        "scheme": "https",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": query.encode(),
        "headers": [(key.encode(), value.encode()) for key, value in request_headers.items()],
        "client": ("203.0.113.10", 12345),
        "server": ("testserver", 443),
    }
    await main.app(scope, receive, send)
    start = next(message for message in sent if message["type"] == "http.response.start")
    body = b"".join(message.get("body", b"") for message in sent if message["type"] == "http.response.body")
    return start, body


class PresentationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.directory_patch = mock.patch.object(
            presentation_loader, "PRESENTATIONS_DIR", Path(self.temp_dir.name)
        )
        self.directory_patch.start()
        self.addCleanup(self.directory_patch.stop)

    async def upload_video(self, data, start=0, total=None, slug=None, authenticated=True):
        headers = {
            "content-type": "application/octet-stream",
            "content-range": f"bytes {start}-{start+len(data)-1}/{total or len(data)}",
            "x-upload-id": "a" * 32,
            "x-filename": quote("시연 영상.mp4"),
            "x-presentation-title": quote("시연 자료"),
            "x-presentation-id": slug or "",
        }
        with mock.patch.object(main, "admin_session", return_value=authenticated):
            return await call_app("/api/admin/presentations", "PUT" if slug else "POST", data, headers=headers)

    async def test_video_upload_auth_limit_and_invalid_content(self):
        start, _ = await self.upload_video(b"ab", authenticated=False)
        self.assertEqual(start["status"], 401)
        limit = 200 * 1024 * 1024
        start, _ = await self.upload_video(b"ab", total=limit + 1)
        self.assertEqual(start["status"], 413)
        start, _ = await self.upload_video(b"ab", total=1)
        self.assertEqual(start["status"], 400)
        start, _ = await self.upload_video(b"<html>not video</html>")
        self.assertEqual(start["status"], 400)
        self.assertEqual(list(Path(self.temp_dir.name).rglob("*.part")), [])
        start, _ = await self.upload_video(b"ab", total=limit)
        self.assertEqual(start["status"], 202)
        start, _ = await self.upload_video(b"cd", start=1, total=limit)
        self.assertEqual(start["status"], 400)
        self.assertEqual(presentation_loader.load_presentations(), [])

    async def test_video_probe_when_service_path_only_contains_venv(self):
        sample = Path(self.temp_dir.name) / "sample.mp4"
        sample.write_bytes(b"\x00\x00\x00\x18ftypisom")
        with mock.patch.dict(os.environ, {"PATH": str(Path(self.temp_dir.name) / "venv/bin")}), \
                mock.patch.object(os, "defpath", self.temp_dir.name), \
                mock.patch.object(presentation_video.subprocess, "run") as run:
            probe = Path(self.temp_dir.name) / "ffprobe"
            probe.touch(mode=0o755)
            run.return_value = subprocess.CompletedProcess([], 0, b"64,64")
            start, _ = await self.upload_video(sample.read_bytes())
            self.assertEqual(start["status"], 201)
            self.assertEqual(run.call_args.args[0][0], str(probe))

    async def test_real_mp4_video_track_and_corrupt_container(self):
        ffmpeg = shutil.which("ffmpeg") or shutil.which("ffmpeg", path=os.defpath)
        if not ffmpeg or not (shutil.which("ffprobe") or shutil.which("ffprobe", path=os.defpath)):
            self.skipTest("FFmpeg required")
        sample = Path(self.temp_dir.name) / "sample.mp4"
        subprocess.run(
            [ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=blue:s=64x64:d=0.2",
             "-c:v", "mpeg4", "-threads", "1", str(sample)], check=True,
        )
        data = sample.read_bytes()
        start, _ = await self.upload_video(data[:24])
        self.assertEqual(start["status"], 400)
        start, body = await self.upload_video(data)
        self.assertEqual(start["status"], 201)
        _, original = await call_app(json.loads(body)["created"]["url"])
        self.assertEqual(original, data)

    async def test_video_publish_seek_and_download(self):
        start, _ = await self.upload_video(b"0123", total=10)
        self.assertEqual(start["status"], 202)
        self.assertEqual(presentation_loader.load_presentations(), [])
        with mock.patch.object(presentation_video, "_check_video"):
            start, body = await self.upload_video(b"456789", start=4, total=10)
        self.assertEqual(start["status"], 201)
        item = json.loads(body)["created"]
        self.assertEqual(item["kind"], "video")
        self.assertEqual(item["size_bytes"], 10)
        url = item["url"]
        for requested, expected, response in [
            ("bytes=2-5", b"2345", b"bytes 2-5/10"),
            ("bytes=7-", b"789", b"bytes 7-9/10"),
            ("bytes=-2", b"89", b"bytes 8-9/10"),
            ("bytes=8-100", b"89", b"bytes 8-9/10"),
        ]:
            start, body = await call_app(url, headers={"range": requested})
            self.assertEqual((start["status"], body), (206, expected))
            self.assertEqual(dict(start["headers"])[b"content-range"], response)
        start, body = await call_app(url, headers={"range": "bytes=10-"})
        self.assertEqual((start["status"], body), (416, b""))
        self.assertEqual(dict(start["headers"])[b"content-range"], b"bytes */10")
        start, body = await call_app(url, "HEAD")
        headers = dict(start["headers"])
        self.assertEqual(body, b"")
        self.assertEqual(headers[b"content-type"], b"video/mp4")
        self.assertEqual(headers[b"content-length"], b"10")
        self.assertEqual(headers[b"accept-ranges"], b"bytes")
        start, body = await call_app(url + "?download=1")
        self.assertEqual(body, b"0123456789")
        disposition = dict(start["headers"])[b"content-disposition"]
        self.assertIn(b"attachment", disposition)
        self.assertIn(quote("시연 영상.mp4").encode(), disposition)

    async def test_html_video_replacement_and_rename_keep_url(self):
        item = presentation_loader.save_presentation("원본", "<html>slides</html>")
        slug = item["id"]
        start, _ = await self.upload_video(b"not a video", slug=slug)
        self.assertEqual(start["status"], 400)
        self.assertEqual(presentation_loader.presentation_file(slug).read_text(), "<html>slides</html>")
        with mock.patch.object(presentation_video, "_check_video"):
            start, body = await self.upload_video(b"movie", slug=slug)
        self.assertEqual(start["status"], 200)
        self.assertEqual(json.loads(body)["updated"]["url"], item["url"])
        renamed = presentation_loader.update_presentation(slug, "변경")
        self.assertEqual(renamed["kind"], "video")
        video = presentation_loader.presentation_file(slug)
        self.assertEqual(video.read_bytes(), b"movie")
        updated = presentation_loader.update_presentation(slug, "발표", "<html>new</html>")
        self.assertFalse(video.exists())
        self.assertEqual(updated["url"], item["url"])
        self.assertEqual(updated["kind"], "html")
        self.assertEqual(updated["created_at"], item["created_at"])

    async def test_admin_upload_requires_session(self):
        start, body = await call_app("/api/admin/presentations", "POST", {"title": "자료", "html": "<html></html>"})
        self.assertEqual(start["status"], 401)
        self.assertIn("관리자 로그인이 필요합니다".encode("utf-8"), body)

    def test_pinned_fourth_preserves_existing_order_and_date(self):
        for number in range(1, 5):
            folder = Path(self.temp_dir.name) / f"item-{number}"
            folder.mkdir()
            (folder / "index.html").write_text("<html></html>", encoding="utf-8")
            metadata = {"title": f"자료 {number}", "created_at": f"2026-10-{number:02d}T00:00:00+00:00"}
            if number == 4:
                metadata["position"] = 4
            (folder / "presentation.json").write_text(json.dumps(metadata), encoding="utf-8")
        items = presentation_loader.load_presentations()
        self.assertEqual([item["id"] for item in items], ["item-3", "item-2", "item-1", "item-4"])
        self.assertEqual(items[3]["no"], "04")
        self.assertEqual(items[3]["date"], "2026-10-04")
        presentation_loader.update_presentation("item-4", "수정된 자료")
        self.assertEqual(presentation_loader.load_presentations()[3]["id"], "item-4")

    def test_multiple_positions_and_invalid_position(self):
        for number in range(1, 7):
            folder = Path(self.temp_dir.name) / f"item-{number}"
            folder.mkdir()
            (folder / "index.html").write_text("<html></html>", encoding="utf-8")
            metadata = {"title": f"자료 {number}", "created_at": f"2026-10-{number:02d}"}
            metadata["position"] = {6: 2, 5: 4, 4: True, 3: "1", 2: -1}.get(number)
            (folder / "presentation.json").write_text(json.dumps(metadata), encoding="utf-8")
        items = presentation_loader.load_presentations()
        self.assertEqual([item["id"] for item in items], ["item-4", "item-6", "item-3", "item-5", "item-2", "item-1"])

    async def test_upload_lists_and_serves_sandboxed_html(self):
        payload = {"title": "AI 추진계획", "filename": "slides.html", "html": "<!doctype html><html><body>발표 화면</body></html>"}
        with mock.patch.object(main, "admin_session", return_value={"exp": 1}):
            start, body = await call_app("/api/admin/presentations", "POST", payload)
        self.assertEqual(start["status"], 201)
        created = json.loads(body)["created"]
        self.assertEqual(created["title"], "AI 추진계획")

        page_start, page_body = await call_app(created["url"])
        headers = dict(page_start["headers"])
        self.assertEqual(page_start["status"], 200)
        self.assertIn(b"sandbox allow-scripts", headers[b"content-security-policy"])
        self.assertIn("발표 화면".encode("utf-8"), page_body)

        home_start, home_body = await call_app("/presentations")
        self.assertEqual(home_start["status"], 200)
        self.assertIn("설명자료".encode("utf-8"), home_body)
        self.assertIn("AI 추진계획".encode("utf-8"), home_body)

    async def test_admin_page_contains_upload_controls(self):
        with mock.patch.object(main, "admin_session", return_value={"provider":"google"}), \
             mock.patch.object(main, "ADMIN_AUTH", mode="google"):
            start, body = await call_app("/admin")
        self.assertEqual(start["status"], 200)
        self.assertIn(b'id="presentationForm"', body)
        self.assertIn("왼쪽 트리 타이틀".encode("utf-8"), body)
        self.assertIn(b'id="presentationCancel"', body)
        self.assertIn("수정 저장".encode("utf-8"), body)
        self.assertNotIn("최대 10MB".encode("utf-8"), body)
        self.assertNotIn(b"file.size>10*1024*1024", body)

    async def test_upload_accepts_html_larger_than_previous_limit(self):
        html = "<!doctype html><html><body>" + ("x" * (10 * 1024 * 1024)) + "</body></html>"
        payload = {"title": "대용량 자료", "filename": "large.html", "html": html}
        with mock.patch.object(main, "admin_session", return_value={"exp": 1}):
            start, body = await call_app("/api/admin/presentations", "POST", payload)
        self.assertEqual(start["status"], 201)
        created = json.loads(body)["created"]
        self.assertGreater(created["size_bytes"], 10 * 1024 * 1024)

    async def test_update_preserves_url_and_optionally_replaces_html(self):
        created = presentation_loader.save_presentation(
            "기존 제목", "<!doctype html><html><body>기존 화면</body></html>", "old.html"
        )
        with mock.patch.object(main, "admin_session", return_value={"exp": 1}):
            start, body = await call_app(
                "/api/admin/presentations",
                "PUT",
                {"id": created["id"], "title": "수정 제목"},
            )
        self.assertEqual(start["status"], 200)
        updated = json.loads(body)["updated"]
        self.assertEqual(updated["id"], created["id"])
        self.assertEqual(updated["url"], created["url"])
        self.assertEqual(updated["title"], "수정 제목")
        self.assertIn("기존 화면", presentation_loader.presentation_file(created["id"]).read_text())

        with mock.patch.object(main, "admin_session", return_value={"exp": 1}):
            replace_start, _ = await call_app(
                "/api/admin/presentations",
                "PUT",
                {
                    "id": created["id"],
                    "title": "최종 제목",
                    "filename": "new.html",
                    "html": "<!doctype html><html><body>교체 화면</body></html>",
                },
            )
        self.assertEqual(replace_start["status"], 200)
        self.assertIn("교체 화면", presentation_loader.presentation_file(created["id"]).read_text())


if __name__ == "__main__":
    unittest.main()
