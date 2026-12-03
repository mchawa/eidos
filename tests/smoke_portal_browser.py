"""Headless Chromium E2E smoke test exercising the built Eidos Living Web Portal (`assets/portal/bundle.html.gz`).

Unlike Vitest + jsdom component tests, this script boots the real ``eidos portal serve``
HTTP server serving the compiled ``bundle.html.gz`` artifact and drives real headless Chromium
via Playwright to verify:
- Live API endpoints (``/api/data``, ``/api/validate``) return valid HTTP 200 payloads.
- All 8 portal tabs render without React ``ViewErrorBoundary`` alerts, ``pageerror`` exceptions,
  or ``console.error`` logs.
- Real Mermaid diagrams compile to non-empty ``<svg>`` elements in the browser.
- Catalog Docs Reader (``#catalogDocsReader``) renders AsciiDoc specification prose.
- Native ``<dialog>`` fullscreen flow modal opens and closes cleanly via ``Escape``.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


_TAB_BREADCRUMBS: tuple[tuple[str, str], ...] = (
    ("home", "Overview"),
    ("architecture", "Architecture"),
    ("business", "Business & Domains"),
    ("design", "Design Systems"),
    ("catalog", "Catalog"),
    ("deltas", "Changes"),
    ("explorations", "Explorations"),
    ("memory", "Team Memory"),
)


def _wait_for_server(base_url: str, proc: subprocess.Popen[str], timeout: float = 20.0) -> dict[str, Any]:
    """Poll lock-free ``/api/health`` until bound, then fetch ``/api/data`` once with a generous cold-start timeout."""
    deadline = time.monotonic() + timeout
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            stdout, stderr = proc.communicate(timeout=2)
            raise RuntimeError(
                f"[portal-e2e] eidos portal serve exited prematurely (code {proc.returncode})\n"
                f"stdout:\n{stdout}\nstderr:\n{stderr}"
            )
        try:
            with urllib.request.urlopen(f"{base_url}/api/health", timeout=2.0) as resp:
                if resp.status == 200:
                    break
        except (OSError, urllib.error.URLError) as exc:
            last_err = exc
        time.sleep(0.1)
    else:
        raise RuntimeError(f"[portal-e2e] Timed out waiting for {base_url}/api/health: {last_err}")

    with urllib.request.urlopen(f"{base_url}/api/data", timeout=30.0) as resp:
        if resp.status != 200:
            raise RuntimeError(f"[portal-e2e] /api/data returned HTTP {resp.status}")
        return json.loads(resp.read().decode("utf-8"))


def _launch_chromium(playwright: Any) -> Any:
    """Launch Playwright's bundled Chromium, falling back to system Chrome/Chromium when available."""
    try:
        return playwright.chromium.launch(headless=True)
    except Exception:
        for candidate in ("google-chrome", "chromium", "chromium-browser"):
            exe = shutil.which(candidate)
            if exe:
                return playwright.chromium.launch(headless=True, executable_path=exe)
        raise


def run_portal_browser_smoke(eidos_path: Path) -> None:
    """Boot ``eidos portal serve`` and verify all major views in headless Chromium."""
    from playwright.sync_api import sync_playwright

    port = _find_free_port()
    base_url = f"http://127.0.0.1:{port}"
    env = {**os.environ, "PYTHONUTF8": "1"}
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "eidos.cli.main",
            "portal",
            "serve",
            "--path",
            str(eidos_path),
            "--port",
            str(port),
            "--no-open",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    try:
        data_payload = _wait_for_server(base_url, proc)
        specs = data_payload.get("specs") or []
        if not specs:
            raise RuntimeError("[portal-e2e] /api/data returned zero specs")

        with urllib.request.urlopen(f"{base_url}/api/validate", timeout=10.0) as val_resp:
            if val_resp.status != 200:
                raise RuntimeError(f"[portal-e2e] /api/validate returned HTTP {val_resp.status}")
            val_payload = json.loads(val_resp.read().decode("utf-8"))
            if "is_clean" not in val_payload:
                raise RuntimeError(f"[portal-e2e] Unexpected /api/validate payload keys: {list(val_payload)}")

        page_errors: list[str] = []
        console_errors: list[str] = []
        http_errors: list[str] = []

        with sync_playwright() as pw:
            browser = _launch_chromium(pw)
            try:
                context = browser.new_context(viewport={"width": 1440, "height": 900})
                page = context.new_page()
                page.on("pageerror", lambda err: page_errors.append(str(err)))
                page.on(
                    "console",
                    lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
                )
                page.on(
                    "response",
                    lambda res: (
                        http_errors.append(f"{res.status} {res.url}")
                        if res.status >= 400 and not res.url.endswith("/favicon.ico")
                        else None
                    ),
                )

                # 1. Load initial bundle (avoid wait_until="networkidle": SSE /api/events stays open indefinitely)
                page.goto(f"{base_url}/#/home", wait_until="domcontentloaded", timeout=30000)
                page.wait_for_selector("main > header", timeout=15000)

                # 2. Traverse all 8 tabs, verifying real tab switching (header breadcrumb) and zero error boundaries
                for tab, expected_label in _TAB_BREADCRUMBS:
                    page.goto(f"{base_url}/#/{tab}", wait_until="domcontentloaded", timeout=15000)
                    page.locator("main > header").get_by_text(expected_label, exact=True).wait_for(
                        state="visible",
                        timeout=10000,
                    )
                    alert_loc = page.locator('[role="alert"]:has-text("Failed to render view section")')
                    if alert_loc.count() > 0:
                        raise RuntimeError(
                            f"[portal-e2e] ViewErrorBoundary triggered on tab '#/{tab}': {alert_loc.first.inner_text()}"
                        )

                    if tab == "architecture":
                        # Wait for Mermaid's async render to produce a real non-icon <svg> inside <main>
                        page.wait_for_function(
                            """() => Array.from(document.querySelectorAll('main svg')).some((el) => {
                                const r = el.getBoundingClientRect();
                                return r.width >= 80 && r.height >= 40;
                            })""",
                            timeout=15000,
                        )
                        body_text = page.locator("main").inner_text()
                        if "Syntax error in text" in body_text:
                            raise RuntimeError("[portal-e2e] Mermaid reported 'Syntax error in text' on #/architecture")

                    elif tab == "catalog":
                        reader = page.locator("#catalogDocsReader")
                        reader.wait_for(state="visible", timeout=10000)
                        if len(reader.inner_text().strip()) < 20:
                            raise RuntimeError("[portal-e2e] #catalogDocsReader rendered empty content")

                    elif tab == "design" and (data_payload.get("flows") or []):
                        # Exercise native <dialog> fullscreen flow viewer when user flows exist
                        flows_btn = page.get_by_role("button", name="User Flows")
                        if flows_btn.count() == 0:
                            raise RuntimeError("[portal-e2e] Expected 'User Flows' section button on #/design")
                        flows_btn.first.click()
                        fs_btn = page.locator("[data-flow-fullscreen]").first
                        fs_btn.wait_for(state="visible", timeout=10000)
                        fs_btn.click()
                        dialog = page.locator("#flowFullscreenDialog[open]")
                        dialog.wait_for(state="visible", timeout=5000)
                        page.keyboard.press("Escape")
                        page.wait_for_function(
                            "() => document.querySelectorAll('#flowFullscreenDialog[open]').length === 0",
                            timeout=5000,
                        )

                context.close()
            finally:
                browser.close()

        if page_errors or console_errors or http_errors:
            raise RuntimeError(
                "[portal-e2e] Browser errors detected:\n"
                f"  page_errors: {page_errors}\n"
                f"  console_errors: {console_errors}\n"
                f"  http_errors: {http_errors}"
            )
        print(f"OK: Portal headless Chromium E2E smoke passed across {len(_TAB_BREADCRUMBS)} tabs ({len(specs)} specs)")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Playwright headless Chromium smoke test on Eidos Portal.")
    parser.add_argument("--path", default="eidos", help="Path to eidos specifications directory (default: eidos).")
    args = parser.parse_args()
    run_portal_browser_smoke(Path(args.path).resolve())


if __name__ == "__main__":
    main()
