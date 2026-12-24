"""Read-only display for the existing HOME dashboard while its workers are stopped."""
import os
from pathlib import Path

ASSETS = Path(__file__).parent / "PoC" / "10-home" / "web" / "assets"
CUTOFF = "2026-12-24"
SUMMARY = "2026년 12월 24일 오전 9시 49분까지 수집한 자료를 조회할 수 있습니다. 새 데이터 수집은 잠시 중단했습니다."


def home_paused():
    return os.getenv("POC10_PAUSED", "").strip().lower() in {"1", "true", "yes", "on"}


# The API container serves the original HTML with a same-origin script/style policy.
# Only these two assets differ from the live dashboard. Never cache the paused bundle.
_NOTICE = f"""'use strict';
document.documentElement.dataset.homeCutoff = '{CUTOFF}';
(() => {{
  const css = document.createElement('link');
  css.rel = 'stylesheet';
  css.href = '/poc/home/assets/collection-pause.css';
  document.head.append(css);
  const shell = document.querySelector('.shell');
  shell.insertAdjacentHTML('afterbegin', `
    <button type="button" id="collection-cutoff">2026.12.24 09:49 기준 · 수집 일시 중단 ⓘ</button>
    <dialog id="collection-notice" aria-labelledby="collection-notice-title">
      <strong>더주택</strong>
      <h2 id="collection-notice-title">데이터 수집 일시 중단 안내</h2>
      <p>{SUMMARY}</p>
      <form method="dialog"><button autofocus>현황 보기</button></form>
    </dialog>`);
  const dialog = document.getElementById('collection-notice');
  document.getElementById('collection-cutoff').onclick = () => dialog.showModal();
  if (window === window.top) dialog.showModal();
}})();
""".encode("utf-8")


def paused_asset(path):
    if path == "/poc/home/assets/app.js":
        return b"text/javascript; charset=utf-8", _NOTICE + (ASSETS / "app.js").read_bytes()
    if path == "/poc/home/assets/collection-pause.css":
        return b"text/css; charset=utf-8", (ASSETS / "collection-pause.css").read_bytes()
    return None
