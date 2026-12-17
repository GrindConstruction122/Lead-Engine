"""Storage. SupabaseStore talks to the database over its REST API.
MemoryStore holds everything in memory for tests and dry runs."""
from __future__ import annotations

import os
import re
import uuid
from datetime import date

import requests


def normalize(s: str | None) -> str:
    s = (s or "").lower()
    s = re.sub(r"\b(road|rd|street|st|avenue|ave|route|rte|rt|highway|hwy|drive|dr|lane|ln)\b\.?", "", s)
    return re.sub(r"[^a-z0-9]+", "", s)


def dedupe_key(county: str, municipality: str, p: dict) -> str:
    ident = normalize(p.get("sbl")) or normalize(p.get("address")) or normalize(p.get("name"))
    return f"{normalize(county)}|{normalize(municipality)}|{ident}"


def merge_project(old: dict | None, new: dict, meeting_date: date | None) -> dict:
    """Keep known facts, fill gaps, move the stage forward, keep first_seen."""
    merged = dict(old or {})
    for k, v in new.items():
        if v not in (None, "", []) and (merged.get(k) in (None, "", []) or k in ("stage", "score", "description")):
            merged[k] = v
    d = (meeting_date or date.today()).isoformat()
    merged.setdefault("first_seen", d)
    merged["last_seen"] = max(merged.get("last_seen") or d, d)
    if old and old.get("stage") != new.get("stage"):
        merged["last_stage_change"] = d
    return merged


class MemoryStore:
    def __init__(self):
        self.sources, self.documents, self.projects, self.events = {}, {}, {}, []

    def upsert_source(self, src: dict):
        self.sources[src["id"]] = src

    def has_document(self, url: str) -> bool:
        return url in self.documents

    def add_document(self, doc: dict) -> str:
        doc.setdefault("id", str(uuid.uuid4()))
        self.documents[doc["url"]] = doc
        return doc["id"]

    def update_document(self, url: str, **fields):
        self.documents[url].update(fields)

    def get_project(self, key: str) -> dict | None:
        return self.projects.get(key)

    def save_project(self, p: dict) -> str:
        p.setdefault("id", str(uuid.uuid4()))
        self.projects[p["dedupe_key"]] = p
        return p["id"]

    def add_event(self, ev: dict):
        self.events.append(ev)

    def top_projects(self, since: str, limit: int = 50) -> list[dict]:
        rows = [p for p in self.projects.values() if (p.get("last_seen") or "") >= since]
        return sorted(rows, key=lambda p: p.get("score") or 0, reverse=True)[:limit]

    # --- full exports (Google Drive sheet) ---
    def all_projects(self) -> list[dict]:
        return sorted(self.projects.values(), key=lambda p: p.get("score") or 0, reverse=True)

    def all_events(self) -> list[dict]:
        by_id = {p["id"]: p for p in self.projects.values()}
        docs = {d["id"]: d for d in self.documents.values()}
        out = []
        for e in self.events:
            p, d = by_id.get(e.get("project_id"), {}), docs.get(e.get("document_id"), {})
            out.append({**e, "project": p.get("name"), "municipality": p.get("municipality"),
                        "doc_title": d.get("title"), "doc_url": d.get("url")})
        return sorted(out, key=lambda e: str(e.get("meeting_date") or ""), reverse=True)

    def all_documents(self) -> list[dict]:
        out = []
        for d in self.documents.values():
            src = self.sources.get(d.get("source_id"), {})
            out.append({**d, "municipality": src.get("municipality"), "board": src.get("board")})
        return sorted(out, key=lambda d: str(d.get("meeting_date") or ""), reverse=True)


class SupabaseStore:
    """Uses the service-role key (server side only — never put it in a web page)."""

    def __init__(self):
        self.base = os.environ["SUPABASE_URL"].rstrip("/") + "/rest/v1"
        key = os.environ["SUPABASE_SERVICE_KEY"]
        self.h = {"apikey": key, "Authorization": f"Bearer {key}", "Content-Type": "application/json"}

    def _req(self, method, table, params=None, json=None, prefer=None):
        headers = dict(self.h)
        if prefer:
            headers["Prefer"] = prefer
        r = requests.request(method, f"{self.base}/{table}", params=params, json=json, headers=headers, timeout=60)
        r.raise_for_status()
        return r.json() if r.content else None

    def upsert_source(self, src: dict):
        cols = ("id", "county", "municipality", "muni_type", "board", "adapter", "url", "link_pattern")
        self._req("POST", "sources", json={k: src.get(k) for k in cols},
                  prefer="resolution=merge-duplicates")

    def has_document(self, url: str) -> bool:
        return bool(self._req("GET", "documents", params={"url": f"eq.{url}", "select": "id"}))

    def add_document(self, doc: dict) -> str:
        return self._req("POST", "documents", json=doc, prefer="return=representation")[0]["id"]

    def update_document(self, url: str, **fields):
        self._req("PATCH", "documents", params={"url": f"eq.{url}"}, json=fields)

    def get_project(self, key: str) -> dict | None:
        rows = self._req("GET", "projects", params={"dedupe_key": f"eq.{key}", "select": "*"})
        return rows[0] if rows else None

    def save_project(self, p: dict) -> str:
        rows = self._req("POST", "projects", params={"on_conflict": "dedupe_key"}, json=p,
                         prefer="resolution=merge-duplicates,return=representation")
        return rows[0]["id"]

    def add_event(self, ev: dict):
        self._req("POST", "project_events", params={"on_conflict": "project_id,document_id"}, json=ev,
                  prefer="resolution=ignore-duplicates")

    def top_projects(self, since: str, limit: int = 50) -> list[dict]:
        return self._req("GET", "projects", params={
            "last_seen": f"gte.{since}", "status": "eq.open", "order": "score.desc", "limit": str(limit),
            "select": "*"})

    # --- full exports (Google Drive sheet) ---
    def _all(self, table: str, params: dict, page: int = 1000) -> list[dict]:
        rows, offset = [], 0
        while True:
            batch = self._req("GET", table, params={**params, "limit": str(page), "offset": str(offset)})
            rows.extend(batch or [])
            if not batch or len(batch) < page:
                return rows
            offset += page

    def all_projects(self) -> list[dict]:
        return self._all("projects", {"select": "*", "order": "score.desc.nullslast,last_seen.desc"})

    def all_events(self) -> list[dict]:
        rows = self._all("project_events", {
            "select": "meeting_date,stage,action,summary,evidence,projects(name,municipality),documents(title,url)",
            "order": "meeting_date.desc.nullslast"})
        out = []
        for r in rows:
            p, d = r.pop("projects", None) or {}, r.pop("documents", None) or {}
            out.append({**r, "project": p.get("name"), "municipality": p.get("municipality"),
                        "doc_title": d.get("title"), "doc_url": d.get("url")})
        return out

    def all_documents(self) -> list[dict]:
        rows = self._all("documents", {
            "select": "meeting_date,doc_type,title,status,text_chars,error,fetched_at,url,sources(municipality,board)",
            "order": "meeting_date.desc.nullslast,fetched_at.desc"})
        out = []
        for r in rows:
            src = r.pop("sources", None) or {}
            out.append({**r, "municipality": src.get("municipality"), "board": src.get("board")})
        return out

