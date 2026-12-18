"""Headless browser for pages that build their agenda lists with JavaScript.

Same manners as PoliteFetcher: robots.txt is checked first, requests to a host are paced,
and the browser identifies itself with the lead-engine User-Agent. It does not solve
CAPTCHAs, rotate addresses, or disguise itself; a site that refuses it stays refused.

Chromium is installed in the GitHub workflow with:  python -m playwright install --with-deps chromium
"""
from __future__ import annotations

import logging

from .http import PoliteFetcher, RobotsBlocked, user_agent

log = logging.getLogger(__name__)


class BrowserResponse:
    """Just enough of requests.Response for pipeline.document_text."""

    def __init__(self, content: bytes, headers: dict, url: str):
        self.content = content
        self.headers = {k.title(): v for k, v in headers.items()}
        self.url = url

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")


class BrowserFetcher:
    def __init__(self, polite: PoliteFetcher, nav_timeout_ms: int = 45000):
        self.polite = polite
        self.nav_timeout_ms = nav_timeout_ms
        self._pw = self._browser = self._context = None

    def _start(self):
        if self._context is None:
            from playwright.sync_api import sync_playwright  # imported only when a browser source runs
            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.launch(headless=True)
            self._context = self._browser.new_context(user_agent=user_agent(), accept_downloads=False)
        return self._context

    def page_html(self, url: str, wait_for: str | None = None, settle_ms: int = 2500,
                  row_selector: str | None = None, row_contains: str | None = None) -> str:
        """Open the page, let its scripts run, and return the finished HTML."""
        if not self.polite.allowed(url):
            raise RobotsBlocked(url)
        self.polite._wait_turn(url)
        page = self._start().new_page()
        try:
            page.goto(url, wait_until="networkidle", timeout=self.nav_timeout_ms)
            if wait_for:
                page.wait_for_selector(wait_for, timeout=self.nav_timeout_ms)
            page.wait_for_timeout(settle_ms)
            if row_selector:   # keep only the rows for one board (shared calendars list every board)
                rows = page.eval_on_selector_all(
                    row_selector,
                    "(els, t) => els.filter(e => !t || e.innerText.toLowerCase().includes(t)).map(e => {"
                    "  const c = e.cloneNode(true); const first = Array.from(c.querySelectorAll('a')).find(a => a.textContent.trim());"
                    "  const label = first ? first.textContent.trim() : '';"   # meeting date, e.g. 'Jan 14, 2026'
                    "  c.querySelectorAll('a').forEach(a => { if (a !== first) a.textContent = label + ' ' + a.textContent.trim(); });"
                    "  return c.outerHTML; })",
                    (row_contains or "").lower())
                return f"<html><head><base href='{page.url}'></head><body>" + "\n".join(rows) + "</body></html>"
            return page.content()
        finally:
            page.close()

    def get(self, url: str) -> BrowserResponse:
        """Download a document with the browser's session (cookies set by the listing page)."""
        if not self.polite.allowed(url):
            raise RobotsBlocked(url)
        self.polite._wait_turn(url)
        resp = self._start().request.get(url, timeout=self.nav_timeout_ms)
        if not resp.ok:
            raise RuntimeError(f"{resp.status} for {url}")
        return BrowserResponse(resp.body(), resp.headers, url)

    def close(self):
        for obj in (self._context, self._browser):
            try:
                obj and obj.close()
            except Exception:
                pass
        if self._pw:
            self._pw.stop()
        self._pw = self._browser = self._context = None
