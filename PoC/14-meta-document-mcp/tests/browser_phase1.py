"""C04 plus a real browser download. Run against a 14-only local server or /poc/meta/."""

import argparse
from pathlib import Path

from hwpx import HwpxDocument
from playwright.sync_api import sync_playwright


def run(args):
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=args.chromium)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.set_default_timeout(6000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(args.url)
        if not page.url.endswith("/fill.html"):
            page.locator('a[href="./fill.html"]').first.click()
        page.locator(".slot").first.wait_for()
        assert page.locator(".slot").count() == 4
        target = page.locator(".line").nth(1).locator(".slot")
        box = target.bounding_box()
        y = box["y"] + box["height"] / 2
        page.mouse.move(box["x"] + 1, y)
        page.mouse.down()
        page.mouse.move(box["x"] + box["width"] - 1, y, steps=20)
        page.mouse.up()
        page.locator("#save").click()
        selected = page.evaluate("getSelection().toString()")
        assert selected == "{행사명}", selected
        page.reload()
        page.get_by_text("저장됨", exact=False).wait_for()
        assert page.evaluate("getSelection().toString()") == selected
        assert (
            page.evaluate("getSelection().anchorNode.parentElement.closest('.line').dataset.block")
            == "s0/p1"
        )
        page.select_option("#version", "2")
        page.get_by_text("문맥이 다릅니다", exact=False).wait_for()
        assert page.locator("#download").is_disabled()
        page.select_option("#version", "1")
        page.get_by_text("저장됨", exact=False).wait_for()
        page.locator("#clear").click()
        page.locator("input").first.fill("시험 & 검증 <문서> 😀")
        page.locator("#result").click()
        assert page.locator(".slot").all_text_contents()[:2] == ["시험 & 검증 <문서> 😀"] * 2
        with page.expect_download() as download:
            page.locator("#download").click()
        doc = HwpxDocument.open(download.value.path().read_bytes())
        assert all("시험 & 검증 <문서> 😀" in para.text for para in doc.paragraphs[:2])
        page.locator("#template").click()
        page.locator("#reset").click()
        page.locator("input").last.fill("{미완료}")
        page.locator("#download").click()
        page.locator("#status.error").wait_for()
        page.locator("#reset").click()
        for width in (1280, 676, 390, 320):
            page.set_viewport_size({"width": width, "height": 900})
            assert page.evaluate("document.documentElement.scrollWidth") <= width
            if args.screens:
                page.screenshot(path=args.screens / f"meta-{width}.png", full_page=True)
        page.locator('a[href="./models.html"]').click()
        page.locator(".model").first.wait_for()
        assert not errors, errors
        print(
            "PASS C04 · selection/reload/version mismatch · HWPX download · invalid value · four widths · models"
        )
        browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:18140/")
    parser.add_argument("--chromium")
    parser.add_argument("--screens", type=Path)
    run(parser.parse_args())
