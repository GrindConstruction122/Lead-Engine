"""One run: for each source -> find new documents -> read them -> save projects -> score."""
from __future__ import annotations

import hashlib
import logging
from datetime import date

import yaml

from .collectors import ADAPTERS, DocRef
from .extract import extract_projects, html_to_text, pdf_to_text
from .http import PoliteFetcher, RobotsBlocked
from .scoring import score
from .store import dedupe_key, merge_project

log = logging.getLogger("lead_engine")

PROJECT_COLS = ("name", "address", "sbl", "applicant", "engineer", "project_type", "market", "description",
                "building_sf", "lots", "acres", "stage", "est_value_low", "est_value_high", "value_basis")


def load_sources(path: str) -> tuple[dict, list[dict]]:
    with open(path) as f:
        cfg = yaml.safe_load(f)
    defaults = cfg.get("defaults", {})
    sources = [{**{"county": defaults.get("county")}, **s} for s in cfg["sources"]
               if s.get("active", True)]          # active: false parks a source without deleting it
    return defaults, sources


def document_text(fetcher: PoliteFetcher, ref: DocRef, use_browser: bool = False) -> tuple[str, str]:
    """Return (text, sha256). Email alerts carry their text already."""
    if ref.extra.get("body") is not None:
        body = ref.extra["body"]
        return body, hashlib.sha256(body.encode()).hexdigest()
    if ref.doc_type == "bid" and ref.extra:      # SAM.gov record: the fields are the text
        body = f"{ref.title}\n" + "\n".join(f"{k}: {v}" for k, v in ref.extra.items())
        return body, hashlib.sha256(body.encode()).hexdigest()
    url = ref.url.split("#", 1)[0]                     # #week tags are record keys, not part of the address
    if ref.extra.get("use_browser"):                   # page_snapshot of a page that needs its scripts run
        html = fetcher.browser.page_html(url)
        return html_to_text(html), hashlib.sha256(html.encode()).hexdigest()
    resp = fetcher.browser.get(url) if use_browser else fetcher.get(url)
    data = resp.content
    sha = hashlib.sha256(data).hexdigest()
    ctype = resp.headers.get("Content-Type", "").lower()
    if "pdf" in ctype or ref.url.lower().endswith(".pdf") or data[:4] == b"%PDF":
        return pdf_to_text(data), sha
    return html_to_text(resp.text), sha


def process_document(store, fetcher, src: dict, ref: DocRef, extractor=extract_projects) -> int:
    doc_id = store.add_document({
        "source_id": src["id"], "url": ref.url, "title": ref.title[:500], "doc_type": ref.doc_type,
        "meeting_date": ref.meeting_date.isoformat() if ref.meeting_date else None, "status": "new"})
    try:
        text, sha = (document_text(fetcher, ref, use_browser=True) if src.get("fetch_with_browser")
                     else document_text(fetcher, ref))
    except RobotsBlocked:
        store.update_document(ref.url, status="skipped", error="robots.txt disallows")
        return 0
    if len(text.strip()) < 50:
        store.update_document(ref.url, status="skipped", sha256=sha, text_chars=len(text),
                              error="no readable text (scanned PDF? needs OCR)")
        return 0
    context = (f"{src['municipality']} ({src.get('muni_type', '')}), {src.get('board', '')}, "
               f"{ref.doc_type}, {ref.meeting_date or 'date unknown'}, {src.get('county', '')} County {src.get('state', 'NY')}")
    projects = extractor(text, context)
    for p in projects:
        # County-wide sources (county planning boards) cover many towns: use the town named in the document.
        muni = src["municipality"]
        if src.get("county_wide") and (p.get("town") or "").strip():
            muni = p["town"].strip()
        key = dedupe_key(src["county"], muni, p)
        new = {k: p.get(k) for k in PROJECT_COLS}
        new.update({"dedupe_key": key, "county": src["county"], "municipality": muni})
        merged = merge_project(store.get_project(key), new, ref.meeting_date)
        merged["score"] = score(merged)
        pid = store.save_project(merged)
        store.add_event({"project_id": pid, "document_id": doc_id,
                         "meeting_date": ref.meeting_date.isoformat() if ref.meeting_date else None,
                         "stage": p.get("stage"), "action": p.get("action"),
                         "summary": p.get("description"), "evidence": (p.get("evidence") or "")[:400]})
    store.update_document(ref.url, status="extracted", sha256=sha, text_chars=len(text))
    return len(projects)


def run(store, sources_path: str, only: str | None = None, extractor=extract_projects) -> dict:
    defaults, sources = load_sources(sources_path)
    fetcher = PoliteFetcher(min_interval=defaults.get("min_seconds_between_requests", 5))
    cap = defaults.get("max_documents_per_source_per_run", 25)
    stats = {"sources": 0, "new_documents": 0, "projects": 0, "errors": []}
    for src in sources:
        if only and src["id"] != only:
            continue
        stats["sources"] += 1
        store.upsert_source(src)
        try:
            refs = ADAPTERS[src["adapter"]](fetcher, src)
        except RobotsBlocked:
            stats["errors"].append(f"{src['id']}: robots.txt disallows — use email alerts or a records request")
            continue
        except Exception as exc:  # one bad source never stops the run
            stats["errors"].append(f"{src['id']}: {exc}")
            continue
        new_refs = [r for r in refs if not store.has_document(r.url)][:cap]
        for ref in new_refs:
            try:
                stats["projects"] += process_document(store, fetcher, src, ref, extractor)
                stats["new_documents"] += 1
            except Exception as exc:
                stats["errors"].append(f"{src['id']} {ref.url}: {exc}")
                try:
                    store.update_document(ref.url, status="error", error=str(exc)[:500])
                except Exception:
                    pass
    fetcher.close()                               # shuts the headless browser if one was started
    log.info("run finished %s", stats)
    return stats
