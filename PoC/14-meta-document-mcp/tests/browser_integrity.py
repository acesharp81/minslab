"""Exercise corrections, reuse and independent historical output with synthetic files."""

import argparse
import json
from urllib.parse import urljoin

from hwpx import HwpxDocument
from playwright.sync_api import expect, sync_playwright


def form(labels):
    doc = HwpxDocument.new()
    for i, label in enumerate(labels):
        p = doc.add_paragraph() if i else doc.paragraphs[0]
        p.add_run(f"{label}: {{{label}}}")
    return {"name": "합성양식.hwpx", "mimeType": "application/hwp+zip", "buffer": doc.to_bytes()}


def run(args):
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=args.chromium)
        context = browser.new_context()
        context.set_default_timeout(10000)
        errors = []
        context.on("weberror", lambda err: errors.append(str(err.error)))
        context.on("dialog", lambda dialog: dialog.accept())
        page = context.new_page()
        get = page.locator
        page.goto(args.url)
        base = page.url

        def post(selector, action, expected=True):
            with page.expect_response(lambda r: r.url.endswith("/api/work/" + action)) as res:
                get(selector).click()
            assert res.value.ok == expected, (action, res.value.status)
            return res.value.json()

        def add(text):
            get("#add").click()
            get('[data-mode="text"]').click()
            get("#body").fill(text)
            return post("#start", "register")["job"]

        def download(selector="#download"):
            with page.expect_download() as res:
                get(selector).click()
            return res.value.path().read_bytes()

        try:
            expect(get("#start")).to_be_enabled()
            get("#formFile").set_input_files(form(["총사업비", "사업명"]))
            expect(get("#notice")).to_contain_text("불러왔습니다")
            get('[data-mode="text"]').click()
            get("#body").fill("총사업비: 100000원\n사업명: 모의숲\n지역명: 누리동")
            post("#start", "register")
            for _ in range(2):
                post("#confirm", "confirm")
            first = download()
            parent = page.url
            get("#add").click()
            get("#files").set_input_files(
                {"name": "다른이름.hwpx", "mimeType": "application/hwp+zip", "buffer": first}
            )
            post("#start", "register", False)
            expect(get("#notice")).to_contain_text("생성본")
            unchanged = add("당해연도 사업비: 18000원")
            assert unchanged["snapshot_id"]
            add("확정 통보에 따라 전체 사업 금액을 150000원으로 변경한다.")
            expect(get("#candidates")).to_contain_text("변경이나 취소")
            expect(get("#confirm")).to_be_disabled()
            get("#candidates button[data-id]").filter(has_text="150000원").click()
            get("#reason").fill("변경 통보 확인")
            post("#confirm", "confirm")
            get("#reusePanel summary").click()
            get("#targetFile").set_input_files(form(["총사업비", "사업명", "지역명"]))
            expect(get("#mapping select")).to_have_count(3)
            child = post("#reuse", "reuse")["job"]
            assert child["metrics"]["suggested"] == 1
            expect(get("#value")).to_have_value("누리동")
            post("#confirm", "confirm")
            expect(get("#download")).to_be_enabled()
            page.goto(parent)
            get("#reusePanel summary").click()
            post("#reuse", "reuse")
            expect(get("#value")).to_have_value("150000원 · 모의숲")
            post("#confirm", "confirm")
            get("#fields button").filter(has_text="총사업비").click()
            get("#value").fill("151000원")
            get("#reason").fill("보충 통보 확인")
            post("#confirm", "confirm")
            expect(get("#inputs")).to_contain_text("151000원")
            expect(get("#summaryChanged")).to_be_visible()
            if get("#value").input_value().startswith("150000"):
                post("#confirm", "confirm", False)
                expect(get("#notice")).to_contain_text("다시 조합")
            get("#compose").click()
            expect(get("#value")).to_have_value("151000원 · 모의숲")
            post("#confirm", "confirm")
            hwpx = download()
            assert sum("151000원" in p.text for p in HwpxDocument.open(hwpx).paragraphs) == 2
            data = json.loads(download("#metadata"))
            assert data["fields"][0]["evidence"]["current"][0]["value"] == "151000원"
            report = page.url
            page.goto(parent)
            add("총사업비 변경을 취소합니다.")
            page.goto(report)
            expect(get("#download")).to_contain_text("과거본")
            expect(get("#reusePanel")).to_be_hidden()
            assert download() == hwpx
            for width in (1280, 390, 320):
                page.set_viewport_size({"width": width, "height": 900})
                assert page.evaluate("document.documentElement.scrollWidth") <= width
            assert not errors, errors
        finally:
            for origin in context.storage_state()["origins"]:
                for item in origin["localStorage"]:
                    if item["name"] != "metadoc.recents.v1":
                        continue
                    for row in json.loads(item["value"]):
                        headers = {"X-Meta-Token": row["token"]}
                        payload = {"job_id": row["id"]}
                        api = urljoin(base, "./api/work/")
                        opened = context.request.post(api + "open", headers=headers, data=payload)
                        if opened.ok:
                            payload["revision"] = opened.json()["job"]["revision"]
                            assert context.request.post(
                                api + "discard", headers=headers, data=payload
                            ).ok
            browser.close()
    print(
        "PASS S3–S7 · corrections, generated file rejection, partial reuse, current summary, historical download"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:18140/")
    parser.add_argument("--chromium")
    run(parser.parse_args())
