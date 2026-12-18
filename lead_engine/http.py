"""Polite HTTP fetching.

Rules this module enforces on every request:
  * obeys each site's robots.txt (a disallowed URL is never fetched)
  * identifies itself with a User-Agent that carries a contact address
  * waits between requests to the same host
  * retries transient errors with back-off, never hammers a site
"""
from __future__ import annotations

import os
import time
import urllib.robotparser
from urllib.parse import urlparse

import requests

DEFAULT_CONTACT = "contact-not-set"


def user_agent() -> str:
    contact = os.environ.get("LEAD_ENGINE_CONTACT", DEFAULT_CONTACT)
    return f"GrindLeadEngine/0.1 (+{contact})"


class RobotsBlocked(Exception):
    """The site's robots.txt does not allow this URL. Collect it another way (email list, FOIL)."""


class PoliteFetcher:
    def __init__(self, min_interval: float = 5.0, timeout: float = 30.0, max_retries: int = 3):
        self.min_interval = min_interval
        self.timeout = timeout
        self.max_retries = max_retries
        self._last_hit: dict[str, float] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self.session = requests.Session()
        self.session.headers["User-Agent"] = user_agent()
        self._browser = None

    @property
    def browser(self):
        """Headless browser, started only when a source needs one."""
        if self._browser is None:
            from .browser import BrowserFetcher
            self._browser = BrowserFetcher(self)
        return self._browser

    def close(self):
        if self._browser is not None:
            self._browser.close()
            self._browser = None

    # ---- robots.txt -------------------------------------------------------
    def _robots_for(self, url: str) -> urllib.robotparser.RobotFileParser | None:
        parts = urlparse(url)
        base = f"{parts.scheme}://{parts.netloc}"
        if base not in self._robots:
            rp = urllib.robotparser.RobotFileParser()
            try:
                resp = self.session.get(base + "/robots.txt", timeout=self.timeout)
                if resp.status_code >= 400:
                    rp = None  # no robots.txt -> no restrictions published
                else:
                    rp.parse(resp.text.splitlines())
            except requests.RequestException:
                rp = None
            self._robots[base] = rp
        return self._robots[base]

    def allowed(self, url: str) -> bool:
        rp = self._robots_for(url)
        return True if rp is None else rp.can_fetch(user_agent(), url)

    # ---- pacing -----------------------------------------------------------
    def _wait_turn(self, url: str) -> None:
        host = urlparse(url).netloc
        last = self._last_hit.get(host)
        if last is not None:
            gap = time.monotonic() - last
            if gap < self.min_interval:
                time.sleep(self.min_interval - gap)
        self._last_hit[host] = time.monotonic()

    # ---- fetch ------------------------------------------------------------
    def get(self, url: str) -> requests.Response:
        if not self.allowed(url):
            raise RobotsBlocked(url)
        delay = self.min_interval
        last_exc: Exception | None = None
        for attempt in range(self.max_retries):
            self._wait_turn(url)
            try:
                resp = self.session.get(url, timeout=self.timeout)
                if resp.status_code in (429, 500, 502, 503, 504):
                    last_exc = requests.HTTPError(f"{resp.status_code} for {url}")
                else:
                    resp.raise_for_status()
                    return resp
            except requests.RequestException as exc:
                last_exc = exc
            time.sleep(delay * (attempt + 1))
        raise last_exc  # type: ignore[misc]
