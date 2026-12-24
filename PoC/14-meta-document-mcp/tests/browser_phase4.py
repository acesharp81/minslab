"""C12–C15. Only synthetic data, the actual browser, and an external stdio process."""

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urljoin

from hwpx import HwpxDocument
from playwright.sync_api import expect, sync_playwright


def run(args, folder):
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=args.chromium)
        context = browser.new_context(viewport={"width": 1280, "height": 940})
        context.set_default_timeout(10000)
        errors = []
        context.on("weberror", lambda err: errors.append(str(err.error)))
        context.on("dialog", lambda d: d.accept())
        page = context.new_page()
        page.goto(args.url)
        base = page.url
        get = page.locator

        def check(name):
            for w in (1280, 768, 390, 320):
                page.set_viewport_size({"width": w, "height": 940})
                assert page.evaluate("document.documentElement.scrollWidth") <= w, (name, w)
                if args.screens and w in (1280, 390):
                    page.screenshot(path=args.screens / f"phase4-{name}-{w}.png", full_page=True)
            page.set_viewport_size({"width": 1280, "height": 940})

        def click(selector, action):
            with page.expect_response(lambda r: r.url.endswith("/api/work/" + action)) as res:
                get(selector).click()
            assert res.value.ok, (action, res.value.status)
            return res.value.json()["job"]

        def save(selector, name):
            with page.expect_download() as download:
                get(selector).click()
            dest = folder / name
            download.value.save_as(dest)
            return dest

        try:
            expect(get("#start")).to_be_enabled()
            get("#case").select_option("base")
            get("#start").click()
            for _ in range(3):
                parent = click("#confirm", "confirm")
            expect(get("#download")).to_be_enabled()
            original = save("#download", "original.hwpx").read_bytes()
            get("#reusePanel summary").click()
            expect(get("#mapping input:checked")).to_have_count(3)
            check("reuse")
            child = click("#reuse", "reuse")
            expect(get("#count")).to_contain_text("확정 3 / 4")
            expect(get("#heading")).to_contain_text("보고요약")
            expect(get("mark")).to_have_text(parent["reviews"]["name"]["value"])
            assert [f["id"] for f in child["facts"]] == [f["id"] for f in parent["facts"]]
            assert child["sources"] == parent["sources"] and child["expires"] == parent["expires"]
            get("#value").fill("가 😀" + "나" * 87)
            expect(get("#length")).to_contain_text("90 / 100")
            expect(get("#confirm")).to_be_enabled()
            get("#ruleEdit summary").click()
            get("#ruleLimit").fill("80")
            click("#clone", "clone_rule")
            expect(get("#length")).to_contain_text("90 / 80")
            expect(get("#issue")).to_contain_text("10자 초과")
            expect(get("#confirm")).to_be_disabled()
            check("rule")
            page.reload()
            expect(get("#ruleName")).to_contain_text("v2")
            get("#ruleEdit summary").click()
            click("#restore", "restore_rule")
            expect(get("#length")).to_contain_text("90 / 100")
            expect(get("#confirm")).to_be_enabled()
            get("#inputs input").last.uncheck()
            get("#ruleLimit").fill("80")
            click("#clone", "clone_rule")
            expect(get("#ruleName")).to_contain_text("v3")
            get("#compose").click()
            expected = " · ".join(parent["reviews"][k]["value"] for k in ("name", "date"))
            expect(get("#value")).to_have_value(expected)
            get("#keepRule").click()
            expect(get("#presetStatus")).to_contain_text("보관 중 · 80자")
            saved = page.evaluate("localStorage.getItem('metadoc.summary.v1')")
            assert expected not in saved and set(json.loads(saved)) == {"labels", "limit"}
            child = click("#confirm", "confirm")
            expect(get("#download")).to_be_enabled()
            result = save("#download", "web.hwpx").read_bytes()
            lines = [p.text for p in HwpxDocument.open(result).paragraphs]
            assert lines[:2] == ["간부보고", expected] and all(
                parent["reviews"][k]["value"] in lines[i]
                for i, k in enumerate(("name", "date", "place"), 2)
            )
            evidence = json.loads(save("#metadata", "export.json").read_bytes())
            assert evidence["fields"][0]["evidence"]["inputs"] == ["name", "date"]
            get("#trial summary").click()
            record = json.loads(save("#trial button", "observation.json").read_bytes())
            assert record["role"] == "writer" and record["completed"] and record["reused"] == 3
            assert all(
                x not in str(record)
                for x in [child["job_id"], child["project_id"], child["snapshot_id"], "token", "grant"]
            )
            get("#trial summary").click()
            get("#connection summary").click()
            config = save("#connect", "metadoc-connection.json")
            expect(get("#revoke")).to_be_visible()
            check("connected")
            page.close()

            def external(name):
                return subprocess.run(
                    [sys.executable, "-m", "meta_mcp.client", str(config), str(folder / name)],
                    capture_output=True,
                    timeout=45,
                    check=False,
                )

            process = external("mcp.hwpx")
            assert process.returncode == 0, process.stderr.decode()[-700:]
            assert (folder / "mcp.hwpx").read_bytes() == result
            page = context.new_page()
            get = page.locator
            page.goto(base)
            expect(get("#preview")).to_be_visible()
            get("#connection summary").click()
            click("#revoke", "revoke")
            expect(get("#revoke")).to_be_hidden()
            assert external("denied.hwpx").returncode != 0 and not (folder / "denied.hwpx").exists()
            get("#origin a").click()
            expect(get("#preview")).to_be_visible()
            assert save("#download", "again.hwpx").read_bytes() == original
            get("#reusePanel summary").click()
            doc = HwpxDocument.new()
            doc.paragraphs[0].add_run("회의 안건 {행사명}")
            doc.add_paragraph("내용 {한줄요약}")
            get("#targetFile").set_input_files(
                {"name": "두번째.hwpx", "mimeType": "application/hwp+zip", "buffer": doc.to_bytes()}
            )
            expect(get("#mapping select")).to_have_count(2)
            get("#mapping select").last.select_option("@summary")
            click("#reuse", "reuse")
            expect(get("#heading")).to_contain_text("행사명")
            get("#fields button").last.click()
            expect(get("#confirm")).to_be_disabled()
            expect(get("#issue")).to_contain_text("먼저 확정")
            get("#fields button").first.click()
            click("#confirm", "confirm")
            expect(get("#ruleName")).to_contain_text("100자")
            get("#ruleEdit summary").click()
            click("#applyRule", "clone_rule")
            expect(get("#ruleName")).to_contain_text("80자")
            expect(get("#value")).to_have_value(expected)
            get("#forgetRule").click()
            expect(get("#applyRule")).to_be_hidden()
            click("#confirm", "confirm")
            custom = save("#download", "custom.hwpx").read_bytes()
            assert [p.text for p in HwpxDocument.open(custom).paragraphs] == [
                "회의 안건 " + parent["reviews"]["name"]["value"],
                "내용 " + expected,
            ]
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
        "PASS C12-C15 · two forms, 90/100 and 90/80, restore, custom target, closed-page stdio equivalence, revoke, cleanup"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:18140/")
    parser.add_argument("--chromium")
    parser.add_argument("--screens", type=Path)
    with tempfile.TemporaryDirectory() as folder:
        run(parser.parse_args(), Path(folder))
