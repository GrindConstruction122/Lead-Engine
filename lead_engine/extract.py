"""Turn a document into structured project records.

1. pdf_to_text / html_to_text  — get plain text
2. extract_projects            — Claude reads the text and returns JSON, one object per project

The model is told to report only what the document says. Anything it estimates
(like a dollar value) is labelled as an estimate with its basis.
"""
from __future__ import annotations

import io
import json
import os
import re

import requests
from bs4 import BeautifulSoup
from pypdf import PdfReader

ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
DEFAULT_MODEL = "claude-sonnet-5-5"
CHUNK_CHARS = 60_000

STAGES = ["sketch", "preliminary", "public_hearing", "final", "approved", "bid", "other"]
MARKETS = ["commercial", "residential", "municipal"]

SYSTEM = """You read municipal planning board, town board and procurement documents from New York and New Jersey.
Extract every construction project mentioned. Report only what the document says.
Return ONLY a JSON array. Each element:
{
 "name": str,                      # project or applicant name as written
 "town": str|null,                 # city, town, village or borough the project is in, if the document says
 "address": str|null,
 "sbl": str|null,                  # tax map section-block-lot if given
 "applicant": str|null,
 "engineer": str|null,             # engineer, architect or representative and firm, if named
 "project_type": str|null,         # site plan, subdivision, special use permit, lot line change, capital project, bid ...
 "market": "commercial"|"residential"|"municipal"|null,
 "description": str,               # one or two plain sentences
 "building_sf": number|null,       # only if stated
 "lots": int|null,                 # only if stated
 "acres": number|null,             # only if stated
 "stage": one of ["sketch","preliminary","public_hearing","final","approved","bid","other"],
 "action": str|null,               # what happened at this meeting (e.g. "negative declaration", "final approval granted")
 "est_value_low": number|null,     # construction value: only if stated, or a rough estimate
 "est_value_high": number|null,
 "value_basis": str|null,          # "stated in document" or "estimate: <reason>"; null if no value
 "evidence": str                   # a short quote (under 25 words) from the document supporting the stage
}
Skip items that are not construction: minutes approvals, appointments, sign permits, variances for sheds,
pools, fences or decks, cannabis licensing with no building work. If there are no projects, return [].
"""


def pdf_to_text(data: bytes) -> str:
    reader = PdfReader(io.BytesIO(data))
    return "\n".join((page.extract_text() or "") for page in reader.pages)


def html_to_text(html: str) -> str:
    return " ".join(BeautifulSoup(html, "html.parser").get_text(" ").split())


def clean_text(text: str) -> str:
    # stenographer transcripts carry line numbers 1-25 on every page; drop bare numbers
    text = re.sub(r"(?m)^\s*\d{1,2}\s*$", "", text)
    return re.sub(r"[ \t]+", " ", text).strip()


def _chunks(text: str, size: int = CHUNK_CHARS):
    for i in range(0, len(text), size):
        yield text[i:i + size]


def _parse_json_array(raw: str) -> list[dict]:
    start, end = raw.find("["), raw.rfind("]")
    if start == -1 or end == -1:
        return []
    try:
        items = json.loads(raw[start:end + 1])
    except json.JSONDecodeError:
        return []
    return [i for i in items if isinstance(i, dict) and i.get("name")]


def call_claude(text: str, context: str) -> str:
    key = os.environ["ANTHROPIC_API_KEY"]
    resp = requests.post(
        ANTHROPIC_URL,
        headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
        json={
            "model": os.environ.get("LEAD_ENGINE_MODEL", DEFAULT_MODEL),
            "max_tokens": 8000,
            "system": SYSTEM,
            "messages": [{"role": "user", "content": f"{context}\n\nDOCUMENT TEXT:\n{text}"}],
        },
        timeout=300,
    )
    resp.raise_for_status()
    return "".join(b.get("text", "") for b in resp.json().get("content", []))


def extract_projects(text: str, context: str, llm=call_claude) -> list[dict]:
    """context: 'Town of Newburgh Planning Board, minutes, 2026-09-03'."""
    text = clean_text(text)
    results: list[dict] = []
    for chunk in _chunks(text):
        results.extend(_parse_json_array(llm(chunk, context)))
    for r in results:
        if r.get("stage") not in STAGES:
            r["stage"] = "other"
        if r.get("market") not in MARKETS:
            r["market"] = None
    return results
