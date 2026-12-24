"""C09–C11 and an independent browser using only the portable HWPX form."""

import argparse
import json
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from hwpx import HwpxDocument
from playwright.sync_api import expect, sync_playwright


def run(args):
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=args.chromium)
        errors = []

        def fresh():
            page = browser.new_page(viewport={"width": 1280, "height": 960})
            page.set_default_timeout(9000)
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("dialog", lambda d: d.accept())
            page.goto(args.url)
            expect(page.locator("#start")).to_be_enabled()
            return page

        page = fresh()
        get = page.locator

        def check(name):
            for w in (1280, 390, 320):
                page.set_viewport_size({"width": w, "height": 960})
                assert page.evaluate("document.documentElement.scrollWidth") <= w, (name, w)
                if args.screens and w in (1280, 390):
                    page.screenshot(path=args.screens / f"phase3-{name}-{w}.png", full_page=True)
            page.set_viewport_size({"width": 1280, "height": 960})

        def discard():
            with page.expect_response(lambda r: r.url.endswith("/api/work/discard")) as res:
                get("#discard").click()
            assert res.value.ok
            # The old review page also has a hidden, enabled start button until navigation.
            expect(get("#start")).to_be_visible()
            expect(get("#start")).to_be_enabled()

        def save_form():
            get("#publish").click()
            expect(get("#done")).to_be_visible()
            with page.expect_download() as download:
                get("#download").click()
            return download.value.path().read_bytes()

        def confirm_fields(n):
            for _ in range(n):
                with page.expect_response(lambda r: r.url.endswith("/api/work/confirm")) as res:
                    get("#confirm").click()
                assert res.value.ok, res.value.text()
            expect(get("#download")).to_be_enabled()

        def output():
            with page.expect_download() as file:
                get("#download").click()
            result = file.value.path().read_bytes()
            with ZipFile(BytesIO(result)) as zipped:
                assert b"metadoc.fields" not in zipped.read("Contents/content.hpf")
            return [p.text for p in HwpxDocument.open(result).paragraphs]

        def drag(locator):
            locator.scroll_into_view_if_needed()
            box = locator.bounding_box()
            y = box["y"] + box["height"] / 2
            page.mouse.move(box["x"] + 1, y)
            page.mouse.down()
            page.mouse.move(box["x"] + box["width"] - 1, y, steps=25)
            page.mouse.up()

        get('a[href="./builder.html"]').first.click()
        check("intro")
        get("#example").click()
        expect(get("#suggestions button")).to_have_count(4)
        check("suggest")
        get("#applyAll").click()
        expect(get("#totals")).to_contain_text("3개 · 삽입 4곳")
        get(".token").first.click()
        get("#link").select_option("new")
        get("#label").fill("분리한 제목")
        get("#ok").click()
        expect(get("#totals")).to_contain_text("4개")
        get(".token").first.click()
        get("#link").select_option(label="기존 변수에 연결 · 사업명")
        get("#ok").click()
        expect(get("#totals")).to_contain_text("3개")
        get(".token").last.click()
        get("#fixed").click()
        expect(get("#totals")).to_contain_text("2개")
        get("#undo").click()
        get(".token").last.click()
        get("#label").fill("사업 예산")
        get("#limit").fill("50")
        get("#aliases").fill("예산, 지원금")
        get("#instruction").fill("확정 예산과 단위 확인")
        get("#ok").click()
        get("#again").click()
        expect(get("#notice")).to_contain_text("유지")
        get("#save").click()
        expect(get("#notice")).to_contain_text("초안")
        get("#trial summary").click()
        with page.expect_download() as trial:
            get("#trial button").click()
        first = json.loads(trial.value.path().read_bytes())
        assert first["removals"] == 1 and first["condition_changes"] >= 1
        assert not first["completed"] and "사업 예산" not in str(first)
        page.reload()
        page.get_by_text("이어서 편집", exact=True).click()
        expect(get("#totals")).to_contain_text("3개")
        check("edit")
        portable = save_form()
        get("#trial summary").click()
        with page.expect_download() as trial:
            get("#trial button").click()
        record = json.loads(trial.value.path().read_bytes())
        assert record["role"] == "author" and record["completed"]
        assert record["attempt_id"] != first["attempt_id"] and record.get("removals", 0) == 0
        assert "사업 예산" not in str(record)
        get("#use").click()
        expect(get("#templateCount")).to_contain_text("3개")
        expect(get("#files")).to_be_visible()
        with page.expect_download() as material:
            get('a[href="./demo/project-source.hwpx"]').click()
        source = material.value.path().read_bytes()
        get("#files").set_input_files(
            {"name": "사업자료.hwpx", "mimeType": "application/hwp+zip", "buffer": source}
        )
        get("#start").click()
        expect(get("#fields small")).to_have_text(["후보"] * 3)
        confirm_fields(3)
        assert output() == [
            "골목길 정원 조성 추진 보고",
            "사업명: 골목길 정원 조성",
            "담당부서: 녹지과",
            "예산: 3,500만 원",
        ]
        check("output")
        discard()
        page.close()

        page = fresh()
        get = page.locator
        get("#formFile").set_input_files(
            {"name": "다른기기.hwpx", "mimeType": "application/hwp+zip", "buffer": portable}
        )
        expect(get("#notice")).to_contain_text("불러왔습니다")
        get("#files").set_input_files(
            {
                "name": "보충.txt",
                "mimeType": "text/plain",
                "buffer": "사업명: 물빛 공원 조성\n담당부서: 도시과\n지원금: 25억원".encode(),
            }
        )
        get("#start").click()
        expect(get("#fields small")).to_have_text(["후보"] * 3)
        get("#fields button").last.click()
        expect(get("#instruction")).to_contain_text("확정 예산")
        expect(get("#length")).to_contain_text("50자")
        confirm_fields(3)
        with page.expect_download() as meta:
            get("#metadata").click()
        record = json.loads(meta.value.path().read_bytes())
        assert [f["value"] for f in record["fields"]] == ["물빛 공원 조성", "도시과", "25억원"], record
        assert output()[0] == "물빛 공원 조성 추진 보고"
        discard()
        get('a[href="./builder.html"]').first.click()
        get("#fromText").click()
        get("#body").fill("의견서\n수요일에 회의합니다.")
        get("#title").fill("검토의견")
        get("#open").click()
        expect(get("#page .para")).to_have_count(2)
        drag(get("#page .para").last)
        get("#assign").click()
        get("#rangeDetails summary").click()
        get("#right").fill("3")
        get("#label").fill("요일")
        get("#cancel").click()
        expect(get("#totals")).to_contain_text("0개")
        get("#assign").click()
        get("#rangeDetails summary").click()
        get("#right").fill("3")
        get("#label").fill("요일")
        get("#ok").click()
        expect(get(".token")).to_have_text("수요일")
        save_form()
        get("#use").click()
        get('[data-mode="text"]').click()
        get("#body").fill("금요일")
        get("#start").click()
        expect(get("#fields small")).to_have_text("미확인")
        drag(get(".quote"))
        get("#cite").click()
        expect(get("#value")).to_have_value("금요일")
        confirm_fields(1)
        assert output() == ["의견서", "금요일에 회의합니다."]
        discard()
        # Use a completed HWPX as the authoring input and a separate piece of prose for the next job.
        with page.expect_download() as filled:
            page.evaluate(
                """() => { const a = document.createElement('a'); a.href='./demo/C-result.hwpx'; a.download='completed.hwpx'; a.click(); }"""
            )
        get('a[href="./builder.html"]').first.click()
        get("#file").set_input_files(
            {
                "name": "행사 원본.hwpx",
                "mimeType": "application/hwp+zip",
                "buffer": filled.value.path().read_bytes(),
            }
        )
        get("#open").click()
        expect(get("#suggestions button")).to_have_count(4)
        get("#applyAll").click()
        save_form()
        get("#use").click()
        get('[data-mode="text"]').click()
        get("#body").fill("2027년 5월 1일 가상연수원 대회의실에서 ‘도시의 빛’을 개최한다.")
        get("#start").click()
        expect(get("#fields small")).to_have_text(["후보"] * 3)
        confirm_fields(3)
        assert output() == [
            "도시의 빛 개최계획",
            "○ (명칭) 도시의 빛",
            "○ (일시/장소) 2027년 5월 1일 / 가상연수원 대회의실",
        ]
        discard()
        assert not errors, errors
        print(
            "PASS C09-C11 · design, link, split, undo, reload, portable form, HWPX/TXT extraction, manual quote and 4 outputs"
        )
        browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:18140/")
    parser.add_argument("--chromium")
    parser.add_argument("--screens", type=Path)
    run(parser.parse_args())
