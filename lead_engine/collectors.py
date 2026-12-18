"""Collectors: find new documents at each source.

Each adapter returns a list of DocRef (url, title, guessed type/date).
Adapters never bypass a site's rules: every request goes through PoliteFetcher,
which refuses anything robots.txt disallows.
"""
from __future__ import annotations

import email
import imaplib
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from urllib.parse import unquote, urljoin, urlsplit

from bs4 import BeautifulSoup

from .http import PoliteFetcher

DATE_PATTERNS = [
    (re.compile(r"(\d{1,2})[-_/.](\d{1,2})[-_/.](20\d{2})"), "mdY"),
    (re.compile(r"(20\d{2})[-_/.](\d{1,2})[-_/.](\d{1,2})"), "Ymd"),
    (re.compile(r"(\d{1,2})[-_ ](\d{1,2})[-_ ](\d{2})(?!\d)"), "mdy"),
    (re.compile(r"(\d{2})(\d{2})(20\d{2})"), "mdY"),  # CivicPlus: _07072026
]


@dataclass
class DocRef:
    url: str
    title: str
    doc_type: str = "other"
    meeting_date: date | None = None
    extra: dict = field(default_factory=dict)


def guess_type(text: str) -> str:
    t = text.lower()
    if "minute" in t:
        return "minutes"
    if "agenda" in t or "pbm" in t:
        return "agenda"
    if "resolution" in t or "roa" in t or "approval" in t:
        return "resolution"
    if "notice" in t or "hearing" in t:
        return "notice"
    return "other"


MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
MONTH_NAME_RX = re.compile(
    r"(?i)\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(20\d\d)")


def guess_date(text: str) -> date | None:
    m = MONTH_NAME_RX.search(text)          # "Jan 14, 2026", "March 9th, 2026"
    if m:
        try:
            return date(int(m.group(3)), MONTHS[m.group(1).lower()], int(m.group(2)))
        except ValueError:
            pass
    for pattern, order in DATE_PATTERNS:
        m = pattern.search(text)
        if not m:
            continue
        a, b, c = (int(x) for x in m.groups())
        try:
            if order == "mdY":
                return date(c, a, b)
            if order == "Ymd":
                return date(a, b, c)
            if order == "mdy":
                return date(2000 + c, a, b)
        except ValueError:
            continue
    return None


# ---------------------------------------------------------------------------
# Web page adapters
# ---------------------------------------------------------------------------
def link_list(fetcher: PoliteFetcher, src: dict) -> list[DocRef]:
    """Fetch one page and return every link whose href or text matches link_pattern."""
    url = src["url"].replace("{year}", str(date.today().year))   # yearly pages, e.g. .../Meetings/{year}
    html = fetcher.get(url).text
    return parse_link_list(html, url, src.get("link_pattern"))


def browser_list(fetcher: PoliteFetcher, src: dict) -> list[DocRef]:
    """Like link_list, but the page is opened in a headless browser so links that the
    site builds with JavaScript (meeting portals, document widgets) are present."""
    url = src["url"].replace("{year}", str(date.today().year))
    html = fetcher.browser.page_html(url, wait_for=src.get("wait_for"), settle_ms=int(src.get("settle_ms", 2500)),
                                     row_selector=src.get("row_selector"), row_contains=src.get("row_contains"))
    return parse_link_list(html, url, src.get("link_pattern"))


def page_snapshot(fetcher: PoliteFetcher, src: dict) -> list[DocRef]:
    """For towns that post notices as text on a page instead of as files: the page itself is
    the document, read once a week (the #week tag gives each week's copy its own record)."""
    url = src["url"].replace("{year}", str(date.today().year))
    y, w, _ = date.today().isocalendar()
    return [DocRef(url=f"{url}#week-{y}-{w:02d}", title=src.get("board", "Notices"), doc_type="notice",
                   meeting_date=date.today(),
                   extra={"use_browser": bool(src.get("render_js"))})]


def parse_link_list(html: str, base_url: str, link_pattern: str | None) -> list[DocRef]:
    soup = BeautifulSoup(html, "html.parser")
    base_tag = soup.find("base", href=True)            # pages that set <base> resolve links against it
    if base_tag:
        base_url = urljoin(base_url, base_tag["href"])
    rx = re.compile(link_pattern) if link_pattern else None
    seen: set[str] = set()
    out: list[DocRef] = []
    for a in soup.find_all("a", href=True):
        href = urljoin(base_url, a["href"].strip())
        text = " ".join(a.get_text(" ").split())
        if href in seen or href.startswith(("mailto:", "javascript:")):
            continue
        # match on the path too, so ".pdf?ver=123" and "%20"-encoded names still count as PDFs
        path = unquote(urlsplit(href).path)
        if rx and not (rx.search(href) or rx.search(path) or rx.search(text)):
            continue
        seen.add(href)
        label = text or href.rsplit("/", 1)[-1]
        out.append(DocRef(url=href, title=label, doc_type=guess_type(label + " " + href),
                          meeting_date=guess_date(label + " " + unquote(href))))
    return out


def civicplus_agendacenter(fetcher: PoliteFetcher, src: dict) -> list[DocRef]:
    html = fetcher.get(src["url"]).text
    return parse_agendacenter(html, src["url"], src.get("category_filter"))


def parse_agendacenter(html: str, base_url: str, category_filter: str | None) -> list[DocRef]:
    """CivicPlus AgendaCenter: documents are /AgendaCenter/ViewFile/{Agenda|Minutes}/_MMDDYYYY-NNN.

    When the page lists several boards, keep only links inside the block whose heading
    contains category_filter (e.g. 'Planning Board').
    """
    soup = BeautifulSoup(html, "html.parser")
    scopes = [soup]
    if category_filter:
        blocks = []
        for heading in soup.find_all(["h2", "h3", "span", "a"]):
            if category_filter.lower() in heading.get_text(" ").lower():
                block = heading.find_parent(["div", "table", "section"])
                if block is not None and block not in blocks:
                    blocks.append(block)
        scopes = blocks or [soup]
    out: list[DocRef] = []
    seen: set[str] = set()
    for scope in scopes:
        for a in scope.find_all("a", href=True):
            href = a["href"]
            if "/AgendaCenter/ViewFile/" not in href:
                continue
            url = urljoin(base_url, href)
            if url in seen:
                continue
            seen.add(url)
            kind = "minutes" if "/Minutes/" in href else "agenda"
            text = " ".join(a.get_text(" ").split()) or kind
            out.append(DocRef(url=url, title=text, doc_type=kind, meeting_date=guess_date(href)))
    return out


# ---------------------------------------------------------------------------
# SAM.gov official API (federal opportunities). Needs SAM_API_KEY.
# A personal non-federal key allows about 10 calls a day: one filtered call per run.
# ---------------------------------------------------------------------------
SAM_URL = "https://api.sam.gov/opportunities/v2/search"


# Notice types worth chasing. Award notices, J&As and surplus sales are dropped.
SAM_OPEN_TYPES = {"solicitation", "combined synopsis/solicitation", "presolicitation",
                  "sources sought", "special notice"}

# Hudson Valley target area. A notice is local when its place of performance (or, if that
# is blank, its title) matches a ZIP prefix or a place name below. ZIP prefixes are a first
# cut and can include a few neighboring towns outside the six counties; the place-name list
# also catches federal sites that post with no ZIP.
LOCAL_ZIP3 = ("105", "109", "124", "125", "126", "127")
LOCAL_PLACES = (
    "newburgh", "new windsor", "stewart", "west point", "highland falls", "cornwall", "middletown",
    "goshen", "monroe", "chester", "warwick", "port jervis", "walden", "montgomery", "maybrook",
    "wallkill", "pine bush", "washingtonville", "poughkeepsie", "beacon", "fishkill", "wappinger",
    "castle point", "hyde park", "rhinebeck", "red hook", "millbrook", "pawling", "dover plains",
    "lagrangeville", "kingston", "new paltz", "saugerties", "ellenville", "highland", "marlboro",
    "rosendale", "woodstock", "monticello", "liberty", "callicoon", "carmel", "brewster", "mahopac",
    "cold spring", "garrison", "putnam valley", "new city", "nyack", "suffern", "spring valley",
    "haverstraw", "stony point", "pearl river", "nanuet", "orangeburg", "montrose",
    "orange county, ny", "ulster county", "dutchess county", "sullivan county", "putnam county",
    "rockland county", "hudson valley",
)


def sam_gov(fetcher: PoliteFetcher, src: dict) -> list[DocRef]:
    """SAM.gov opportunities API. A personal key allows about 10 calls a day, so this makes
    at most max_pages calls per run (1,000 notices each) and filters locally."""
    key = os.environ.get("SAM_API_KEY")
    if not key:
        raise RuntimeError("SAM_API_KEY not set — skipping SAM.gov")
    today = date.today()
    refs: list[DocRef] = []
    seen_urls: set[str] = set()
    for state in src.get("states", [src.get("state", "NY")]):
        for page in range(int(src.get("max_pages", 2))):
            params = {
                "api_key": key,
                "postedFrom": (today - timedelta(days=src.get("lookback_days", 90))).strftime("%m/%d/%Y"),
                "postedTo": today.strftime("%m/%d/%Y"),
                "state": state,
                "limit": 1000,
                "offset": page * 1000,
            }
            resp = fetcher.session.get(SAM_URL, params=params, timeout=90)
            resp.raise_for_status()
            payload = resp.json()
            for r in parse_sam(payload, src):
                if r.url not in seen_urls:
                    seen_urls.add(r.url)
                    refs.append(r)
            if len(payload.get("opportunitiesData", [])) < 1000:
                break
    return refs


def _sam_place(opp: dict) -> tuple[str, str, str]:
    pop = opp.get("placeOfPerformance") or {}
    city = ((pop.get("city") or {}).get("name") or "") if isinstance(pop.get("city"), dict) else str(pop.get("city") or "")
    state = ((pop.get("state") or {}).get("code") or "") if isinstance(pop.get("state"), dict) else str(pop.get("state") or "")
    return city, state, str(pop.get("zip") or "")


# Bergen County, NJ
BERGEN_ZIP3 = ("074", "076")
BERGEN_PLACES = ("bergen county", "hackensack", "paramus", "teaneck", "fort lee", "englewood", "mahwah",
                 "ramsey", "fair lawn", "garfield", "lodi", "lyndhurst", "rutherford", "ridgewood",
                 "teterboro", "carlstadt", "little ferry", "ridgefield", "cliffside park", "wyckoff",
                 "oakland", "westwood", "tenafly", "closter", "bergenfield", "dumont", "east rutherford")


def is_local(opp: dict) -> bool:
    city, state, zipc = _sam_place(opp)
    hay = f"{city} {opp.get('title', '')}".lower()
    st = state.upper()
    if st == "NJ":
        return zipc[:3] in BERGEN_ZIP3 or any(p in hay for p in BERGEN_PLACES)
    if st and st != "NY":
        return False
    if zipc[:3] in LOCAL_ZIP3:
        return True
    return any(p in hay for p in LOCAL_PLACES)


def parse_sam(payload: dict, src: dict) -> list[DocRef]:
    keep_naics = set(src.get("naics", []))
    local_only = src.get("local_only", True)
    out = []
    seen = {"total": 0, "naics": 0, "open": 0, "local": 0}
    statewide_examples = []
    for opp in payload.get("opportunitiesData", []):
        seen["total"] += 1
        if keep_naics and str(opp.get("naicsCode")) not in keep_naics:
            continue
        seen["naics"] += 1
        if str(opp.get("type", "")).lower() not in SAM_OPEN_TYPES:
            continue
        seen["open"] += 1
        if local_only and not is_local(opp):
            city, state, zipc = _sam_place(opp)
            if len(statewide_examples) < 15:
                statewide_examples.append(f"{opp.get('title', '')[:60]} | {city} {state} {zipc}")
            continue
        seen["local"] += 1
        posted = opp.get("postedDate")
        out.append(DocRef(
            url=opp.get("uiLink") or f"https://sam.gov/opp/{opp.get('noticeId')}/view",
            title=opp.get("title", ""),
            doc_type="bid",
            meeting_date=datetime.strptime(posted[:10], "%Y-%m-%d").date() if posted else None,
            extra={k: opp.get(k) for k in ("solicitationNumber", "naicsCode", "type", "responseDeadLine",
                                          "fullParentPathName", "placeOfPerformance", "typeOfSetAside")},
        ))
    import logging
    logging.getLogger(__name__).info("SAM.gov: %s notices, %s in target trades, %s open, %s local. "
                                     "Open but not local: %s", seen["total"], seen["naics"], seen["open"],
                                     seen["local"], "; ".join(statewide_examples) or "none")
    return out


# ---------------------------------------------------------------------------
# Email inbox (NYS Contract Reporter alerts, BidNet / Empire State Purchasing Group,
# town agenda email lists). The client subscribes with his own accounts; we read
# the alert emails from a dedicated mailbox. Needs IMAP_HOST / IMAP_USER / IMAP_PASSWORD.
# ---------------------------------------------------------------------------
def email_inbox(fetcher: PoliteFetcher, src: dict) -> list[DocRef]:
    host, user, pw = (os.environ.get(k) for k in ("IMAP_HOST", "IMAP_USER", "IMAP_PASSWORD"))
    if not all((host, user, pw)):
        raise RuntimeError("IMAP_* not set — skipping email inbox")
    senders = src.get("from_contains", [])
    out: list[DocRef] = []
    with imaplib.IMAP4_SSL(host) as box:
        box.login(user, pw)
        box.select(src.get("folder", "INBOX"))
        since = (date.today() - timedelta(days=src.get("lookback_days", 3))).strftime("%d-%b-%Y")
        _, ids = box.search(None, f'(SINCE "{since}")')
        for msg_id in ids[0].split():
            _, data = box.fetch(msg_id, "(RFC822)")
            msg = email.message_from_bytes(data[0][1])
            sender = (msg.get("From") or "").lower()
            if senders and not any(s.lower() in sender for s in senders):
                continue
            body = _email_text(msg)
            out.append(DocRef(
                url=f"imap://{user}/{msg.get('Message-ID', msg_id.decode())}",
                title=msg.get("Subject", ""),
                doc_type="bid" if src.get("is_bid_feed") else guess_type(msg.get("Subject", "")),
                meeting_date=None,
                extra={"from": sender, "body": body},
            ))
    return out


def _email_text(msg) -> str:
    parts = []
    for part in msg.walk() if msg.is_multipart() else [msg]:
        ctype = part.get_content_type()
        if ctype in ("text/plain", "text/html"):
            raw = part.get_payload(decode=True) or b""
            text = raw.decode(part.get_content_charset() or "utf-8", "replace")
            if ctype == "text/html":
                text = BeautifulSoup(text, "html.parser").get_text(" ")
            parts.append(" ".join(text.split()))
    return "\n".join(parts)


ADAPTERS = {
    "link_list": link_list,
    "browser_list": browser_list,
    "page_snapshot": page_snapshot,
    "civicplus_agendacenter": civicplus_agendacenter,
    "sam_gov": sam_gov,
    "email_inbox": email_inbox,
}
