"""End-to-end acceptance route using only the downloadable fictional example."""

import argparse
import json
from pathlib import Path
from urllib.parse import urljoin

from hwpx import HwpxDocument
from playwright.sync_api import expect, sync_playwright


def run(args):
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=args.chromium)
        context = browser.new_context(viewport={"width": 1280, "height": 940})
        context.set_default_timeout(9000)
        context.on("dialog", lambda d: d.accept())
        errors = []
        context.on("weberror", lambda e: errors.append(str(e.error)))
        guide = context.new_page()
        guide.goto(args.url)
        base = guide.url

        def check(page, name):
            for w in (1280, 768, 390, 320):
                page.set_viewport_size({"width": w, "height": 940})
                assert page.evaluate("document.documentElement.scrollWidth") <= w, (name, w)
                if args.screens and w in (1280, 390):
                    page.screenshot(path=args.screens / f"phase5-{name}-{w}.png", full_page=True)
            page.set_viewport_size({"width": 1280, "height": 940})

        def click(page, selector, action):
            with page.expect_response(lambda r: r.url.endswith(action)) as response:
                page.locator(selector).click()
            assert response.value.ok, (action, response.value.status)

        try:
            guide.locator('a[href="./check.html"]').click()
            expect(guide.locator("#checks select")).to_have_count(7)
            check(guide, "guide")
            with guide.expect_download() as training:
                guide.locator('a[href="./demo/training-source.hwpx"]').click()
            with context.expect_page() as tab:
                guide.locator("a.primary").click()
            page = tab.value
            get = page.locator
            expect(get("#context")).to_be_visible()
            click(page, "#context", "/api/forms/context")
            expect(get("#suggestions .contextPick")).to_have_count(5)
            check(page, "context")
            get(".contextPick.token").first.click()
            get("#instruction").fill("공식 명칭을 확인합니다.")
            get("#ok").click()
            get("#scope").select_option("part")
            get(".para").nth(3).click(position={"x": 2, "y": 5})
            click(page, "#context", "/api/forms/context")
            expect(get("#fieldsList")).to_contain_text("공식 명칭을 확인합니다.")
            expect(get("#suggestions .contextPick")).to_have_count(4)
            # Return to the exact path described in the public guide before publishing.
            get("#undo").click()
            get("#undo").click()
            expect(get("#totals")).to_have_text("변수 0개 · 삽입 0곳")
            expect(get("#suggestions .contextPick")).to_have_count(5)
            get("#applyAll").click()
            expect(get("#totals")).to_have_text("변수 5개 · 삽입 5곳")
            get('[data-view="preview"]').click()
            click(page, "#publish", "/api/forms/publish")
            get("#use").click()
            get("#files").set_input_files(
                {
                    "name": "교육 안내.hwpx",
                    "mimeType": "application/hwp+zip",
                    "buffer": training.value.path().read_bytes(),
                }
            )
            get("#start").click()
            expect(get("#context")).to_be_visible()
            click(page, "#context", "/api/work/context")
            expect(get("#fields small")).to_have_text(["후보"] * 5)
            expect(get("#candidates")).to_contain_text("문맥 후보")
            check(page, "review")
            for _ in range(5):
                click(page, "#confirm", "/api/work/confirm")
            with page.expect_download() as result:
                get("#download").click()
            assert [p.text for p in HwpxDocument.open(result.value.path().read_bytes()).paragraphs] == [
                "‘별과 우주의 이해’ 과정을 개설합니다.",
                "신청은 2027년 8월 22일까지 받습니다.",
                "정원은 24명입니다.",
                "수강료 12,000원",
                "문화사업팀에서 주관합니다.",
            ]
            get("#reusePanel summary").click()
            click(page, "#reuse", "/api/work/reuse")
            expect(get("#count")).to_contain_text("5 / 6")
            click(page, "#confirm", "/api/work/confirm")
            with page.expect_download() as result:
                get("#download").click()
            assert HwpxDocument.open(result.value.path().read_bytes()).paragraphs[0].text == "간부보고"
            guide.locator("#checks select").first.select_option("pass")
            guide.get_by_text("이전 방식과 비교", exact=True).click()
            for key, value in zip(
                ["oldAuthor", "oldWriter", "oldOther", "newAuthor", "newWriter", "newOther", "policy"],
                ["60", "300", "0", "90", "150", "20", "60"],
                strict=True,
            ):
                guide.locator("#" + key).fill(value)
            guide.locator("#comparable").check()
            expect(guide.locator("#difference")).to_contain_text("27.8%")
            with guide.expect_download() as outcome:
                guide.locator("#export").click()
            report = json.loads(outcome.value.path().read_bytes())
            assert report["checks"]["form"] == "pass" and report["checks"]["layout"] is None
            assert report["saved_minutes"] == 100 and report["policy_minutes"] == 60
            assert not errors, errors
        finally:
            for origin in context.storage_state()["origins"]:
                for item in origin["localStorage"]:
                    if item["name"] != "metadoc.recents.v1":
                        continue
                    for row in json.loads(item["value"]):
                        headers = {"X-Meta-Token": row["token"]}
                        payload = {"job_id": row["id"]}
                        work = urljoin(base, "./api/work/")
                        opened = context.request.post(work + "open", headers=headers, data=payload)
                        if opened.ok:
                            payload["revision"] = opened.json()["job"]["revision"]
                            assert context.request.post(
                                work + "discard", headers=headers, data=payload
                            ).ok
            browser.close()
    print(
        "PASS guided acceptance · context and partial review · 5 exact citations · HWPX + brief · local check report · cleanup"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:18140/")
    parser.add_argument("--chromium")
    parser.add_argument("--screens", type=Path)
    run(parser.parse_args())
