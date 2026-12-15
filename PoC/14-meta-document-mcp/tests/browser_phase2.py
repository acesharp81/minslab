"""Run against local ASGI or the integrated PoC. Creates and discards synthetic jobs."""

import argparse
from pathlib import Path

from hwpx import HwpxDocument
from playwright.sync_api import expect, sync_playwright


def run(args):
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=args.chromium)
        page = browser.new_page(viewport={"width": 1280, "height": 980})
        page.set_default_timeout(7500)
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.on("dialog", lambda dialog: dialog.accept())
        page.goto(args.url)
        get = page.locator

        def check(name):
            for w in (1280, 768, 390, 320):
                page.set_viewport_size({"width": w, "height": 960})
                assert page.evaluate("document.documentElement.scrollWidth") <= w, (name, w)
                if args.screens and w in (1280, 390):
                    page.screenshot(path=args.screens / f"phase2-{name}-{w}.png", full_page=True)
            page.set_viewport_size({"width": 1280, "height": 960})

        def add(sample):
            get("#add").click()
            get("#case").select_option(sample)
            get("#start").click()
            expect(get("#review")).to_be_visible()

        def confirm():
            with page.expect_response(lambda r: r.url.endswith("/api/work/confirm")) as res:
                get("#confirm").click()
            assert res.value.ok, res.value.text()

        def discard():
            with page.expect_response(lambda r: r.url.endswith("/api/work/discard")) as res:
                get("#discard").click()
            assert res.value.ok
            expect(get("#start")).to_be_enabled()

        expect(get("#start")).to_be_enabled()
        check("start")
        get("#case").select_option("missing")
        get("#start").click()
        expect(get("#heading")).to_contain_text("행사장소")
        expect(get("#confirm")).to_be_disabled()
        add("changed")
        expect(get("#heading")).to_contain_text("행사일시")
        expect(get("#progress")).to_contain_text("상충")
        expect(get("#progress")).to_contain_text("미확인")
        check("conflict")
        get("#previewButton").click()
        expect(get("#download")).to_be_disabled()
        get("#output button").nth(2).click()
        get("#candidates button").nth(1).click()
        expect(get("mark")).to_have_text("2027. 4. 16.")
        expect(get("#confirm")).to_be_disabled()
        get("#reason").fill("변경 공문 확인")
        confirm()
        expect(get("#heading")).to_contain_text("행사장소")
        add("place")
        get('[data-field="place"]').click()
        expect(get("mark")).to_have_text("가상연수원 2회의실")
        confirm()
        expect(get("#heading")).to_contain_text("행사명")
        get("#value").fill("가 " + "나" * 99)
        expect(get("#issue")).to_contain_text("초과")
        expect(get("#confirm")).to_be_disabled()
        get("#value").fill("새 워크숍 & 정책 <시험> 😀")
        get("#reason").fill("약칭 사용")
        get("#save").click()
        expect(get("#notice")).to_contain_text("임시 저장")
        page.reload()
        expect(get("#value")).to_have_value("새 워크숍 & 정책 <시험> 😀")
        expect(get("#reason")).to_have_value("약칭 사용")
        confirm()
        expect(get("#download")).to_be_enabled()
        check("complete")
        results = []
        for _ in range(2):
            page.reload()
            with page.expect_download() as download:
                get("#download").click()
            results.append(download.value.path().read_bytes())
            expect(get("#report")).to_contain_text("AI 호출 0회")
        assert results[0] == results[1]
        lines = [p.text for p in HwpxDocument.open(results[0]).paragraphs]
        assert lines == [
            "새 워크숍 & 정책 <시험> 😀 개최계획",
            "○ (명칭) 새 워크숍 & 정책 <시험> 😀",
            "○ (일시/장소) 2027. 4. 16. / 가상연수원 2회의실",
        ], lines
        get("#output button").first.click()
        get("#value").fill("수정 중")
        get("#previewButton").click()
        expect(get("#download")).to_be_disabled()
        discard()
        get('[data-mode="hwpx"]').click()
        with page.expect_download() as example:
            get('a[href="./demo/B-source.hwpx"]').click()
        original = example.value.path().read_bytes()
        get("#files").set_input_files(
            {"name": "자료 B.hwpx", "mimeType": "application/hwp+zip", "buffer": original}
        )
        get("#start").click()
        expect(get("mark")).to_have_text("2027년 정책실험 워크숍")
        check("source")
        confirm()
        expect(get("#heading")).to_contain_text("행사일시")
        confirm()
        expect(get("#heading")).to_contain_text("장소")
        confirm()
        expect(get("#download")).to_be_enabled()
        discard()
        get('[data-mode="text"]').click()
        get("#body").fill(
            "과정명은 업무교육이다.\n교육기간은 2027. 3. 1. ~ 2027. 6. 30.\n장소는 온라인 및 오프라인 총 8회"
        )
        get("#start").click()
        expect(get("#fields small")).to_have_text(["미확인"] * 3)
        expect(get("#related button")).to_have_count(2)
        get("#value").fill("가상 교육")
        get("#evidence").fill("과정 안내 1문단 대조")
        get("#reason").fill("교육명을 행사명으로 확인")
        confirm()
        expect(get("#heading")).to_contain_text("행사일시")
        discard()
        assert not errors, errors
        print(
            "PASS C06/C07/C08 · uploads, quotes, conflict, missing, edit, reopen, two downloads, deletion"
        )
        browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:18140/")
    parser.add_argument("--chromium")
    parser.add_argument("--screens", type=Path)
    run(parser.parse_args())
