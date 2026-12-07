"""Genera assets/dashboard.png desde dashboard/index.html (página completa)."""
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    src = (ROOT / "dashboard" / "index.html").resolve()
    out = ROOT / "assets" / "dashboard.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.goto(src.as_uri())
        page.wait_for_timeout(300)
        page.screenshot(path=str(out), full_page=True)
        browser.close()
    print(f"OK {out}")


if __name__ == "__main__":
    main()
