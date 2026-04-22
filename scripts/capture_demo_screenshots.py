"""Capture spotlight screenshots of the JobHunter dashboard, against demo data.

Run `python -m demo.load_demo` first, then start the dashboard on
localhost:8050, then run this script. Saves PNGs into docs/screenshots/.
"""
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

OUT = Path(__file__).resolve().parent.parent / "docs" / "screenshots"
OUT.mkdir(parents=True, exist_ok=True)

BASE = "http://localhost:8050"
VIEWPORT = {"width": 1600, "height": 1000}


def shot(page, path: Path, *, full_page: bool = False):
    page.screenshot(path=str(path), full_page=full_page)
    print(f"  saved {path.relative_to(OUT.parent.parent)}  ({path.stat().st_size//1024}KB)")


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(viewport=VIEWPORT, device_scale_factor=2)
        page = ctx.new_page()

        # 01 — Dashboard home
        page.goto(f"{BASE}/", wait_until="networkidle")
        page.wait_for_timeout(1200)
        shot(page, OUT / "01-dashboard-home.png", full_page=True)

        # 02 — Jobs browser
        page.goto(f"{BASE}/jobs", wait_until="networkidle")
        page.wait_for_timeout(1500)
        shot(page, OUT / "02-jobs-browser-default.png")

        # 03 — Category filter (Climate Tech or Consulting — but our demo data
        # doesn't flag categories; click Fresh Postings instead for visual interest)
        page.click("#freshPostingsBtn")
        page.wait_for_timeout(1500)
        shot(page, OUT / "03-jobs-fresh-filter.png")
        page.click("#freshPostingsBtn")  # toggle off

        # 04 — Gap-fit breakdown on the FP&A demo role (Tier 4 penalty)
        page.locator("#jobsBody a.job-title-link", has_text="FP&A Manager").first.click()
        page.wait_for_function("document.querySelector('#jobModal').classList.contains('open')", timeout=6000)
        page.wait_for_function("document.querySelector('#modalBody')?.textContent?.length > 500", timeout=6000)
        page.evaluate("document.querySelectorAll('details.gapfit-details').forEach(d => d.open = true)")
        page.wait_for_timeout(700)
        shot(page, OUT / "04-gap-fit-breakdown-fpa-mismatch.png", full_page=False)

        # 05 — Contrasting high-fit role (AP Leader)
        page.keyboard.press("Escape")
        page.wait_for_timeout(600)
        page.locator("#jobsBody a.job-title-link", has_text="Accounts Payable Operations").first.click()
        page.wait_for_function("document.querySelector('#jobModal').classList.contains('open')", timeout=6000)
        page.wait_for_function("document.querySelector('#modalBody')?.textContent?.length > 500", timeout=6000)
        page.evaluate("document.querySelectorAll('details.gapfit-details').forEach(d => d.open = true)")
        page.wait_for_timeout(700)
        shot(page, OUT / "05-job-detail-ap-leader-100fit.png", full_page=False)

        # 06 — Tracker (direct nav bypasses the open modal)
        page.goto(f"{BASE}/tracker", wait_until="networkidle")
        page.wait_for_timeout(1200)
        shot(page, OUT / "07-application-tracker.png", full_page=True)

        # 07 — Salary Intel
        page.goto(f"{BASE}/salary", wait_until="networkidle")
        page.wait_for_timeout(1500)
        shot(page, OUT / "08-salary-intelligence.png", full_page=True)

        # 08 — Companies
        page.goto(f"{BASE}/companies", wait_until="networkidle")
        page.wait_for_timeout(1500)
        shot(page, OUT / "09-company-monitor.png", full_page=True)

        # 09 — Reports
        page.goto(f"{BASE}/reports", wait_until="networkidle")
        page.wait_for_timeout(1500)
        shot(page, OUT / "10-weekly-report.png", full_page=True)

        # 10 — Source Health
        page.goto(f"{BASE}/source-health", wait_until="networkidle")
        page.wait_for_timeout(1500)
        shot(page, OUT / "11-source-health.png", full_page=True)

        browser.close()


if __name__ == "__main__":
    main()
    print(f"\nAll screenshots saved to {OUT}")
