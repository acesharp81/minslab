"""Exercise all three approval dialogs entirely in process, with simulated provider replies."""

import argparse
import asyncio
import tempfile
from pathlib import Path
from unittest.mock import patch

import httpx
from meta_mcp import assistance, web
from meta_mcp.workspace import Workspace
from playwright.async_api import async_playwright, expect


def reply(payload, metrics):
    metrics["model_calls"] += 1
    name = payload["text"]["format"]["name"]
    if name == "metadoc_template":
        return {
            "rows": [
                {
                    "segment": "1",
                    "quote": "생활 속 과학",
                    "label": "과정명",
                    "kind": "text",
                    "limit": 100,
                    "required": True,
                    "instruction": "정식 명칭을 확인하세요.",
                }
            ]
        }
    if name == "metadoc_missing":
        return {"rows": [{"segment": "2", "quote": "가상연수원 2회의실", "field": "1"}]}
    assert name == "metadoc_summary"
    return {"summary": "정책실험 워크숍을 가상연수원 2회의실에서 개최합니다."}


async def test_app(scope, receive, send):
    await web.app(scope, receive, send, admin={"nonce": "simulated-test-session"})


async def run(chromium):
    origin = "https://example.invalid"
    with (
        tempfile.TemporaryDirectory() as folder,
        patch.object(web, "workspace", Workspace(Path(folder))),
        patch.object(assistance, "complete", side_effect=reply) as model,
    ):
        async with (
            async_playwright() as pw,
            httpx.AsyncClient(transport=httpx.ASGITransport(app=test_app)) as client,
        ):

            async def handle(route):
                request = route.request
                assert request.url.startswith(origin + "/")
                r = await client.request(
                    request.method,
                    request.url,
                    headers=request.headers,
                    content=request.post_data_buffer,
                )
                await route.fulfill(status=r.status_code, body=r.content, headers=dict(r.headers))

            browser = await pw.chromium.launch(executable_path=chromium)
            context = await browser.new_context(viewport={"width": 390, "height": 850})
            await context.route("**/*", handle)
            context.set_default_timeout(6500)
            errors = []
            context.on("weberror", lambda err: errors.append(str(err.error)))
            page = await context.new_page()

            async def approve(trigger, expected, cancel=False):
                get = page.locator
                await get(trigger).click()
                await expect(get(".approval .primary")).to_be_disabled()
                await get(".approval select").select_option("gpt-5.4-mini")
                await expect(get(".approval pre")).to_contain_text(expected)
                assert await get(".approval").evaluate("el=>el.scrollWidth<=el.clientWidth")
                await expect(get(".approval .primary")).to_be_disabled()
                if cancel:
                    await get(".approval button").first.click()
                else:
                    await get(".approval input").check()
                    await get(".approval .primary").click()
                await expect(get(".approval")).to_have_count(0)

            await page.goto(origin + "/builder.html?practice=training")
            await approve("#modelForm", "생활 속 과학", True)
            model.assert_not_called()
            await approve("#modelForm", "생활 속 과학")
            await expect(page.locator("#suggestions .modelPick")).to_have_count(1)
            page = await context.new_page()
            page.on("dialog", lambda d: d.accept())
            await page.goto(origin + "/")
            get = page.locator
            await get("#case").select_option("prose")
            await get("#start").click()
            await approve("#modelFind", "가상연수원")
            await expect(get("#fields small")).to_have_text(["후보"] * 3)
            for _ in range(3):
                async with page.expect_response(lambda r: r.url.endswith("/confirm")) as result:
                    await get("#confirm").click()
                assert (await result.value).ok
            await get("#reusePanel summary").click()
            await get("#reuse").click()
            await approve("#modelWrite", "가상연수원")
            await expect(get("#value")).to_have_value(
                "정책실험 워크숍을 가상연수원 2회의실에서 개최합니다."
            )
            await expect(get("#count")).to_contain_text("3 / 4")
            assert not errors, errors
            assert model.call_count == 3
            await browser.close()
    print("PASS admin dialogs · cancel · three synthetic previews · mock replies · no external requests")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--chromium")
    asyncio.run(run(parser.parse_args().chromium))
