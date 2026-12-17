"""Copy everything the engine knows into a Google Sheet in Mike's Google Drive.

How access works:
  - The Sheet is created by (and owned by) the Drive account, inside the Lead Engine folder.
  - A Google Cloud service account edits it. Share the Sheet (or the whole folder) with the
    service account's email as Editor. Nothing else in the Drive is visible to it.
  - Because the Sheet is owned by a person, the service account needs no Drive storage of its own.

Secrets (GitHub repository secrets):
  GDRIVE_SERVICE_ACCOUNT_JSON  the whole JSON key file, pasted as the secret value
  GDRIVE_SHEET_ID              the long ID from the Sheet's URL (.../spreadsheets/d/<ID>/edit)

Tabs written:
  All Leads          every project, highest score first, rewritten each run
  Project Activity   every time a project appeared in a document, newest first
  Documents Read     every agenda / minutes / notice the engine pulled, newest first
  Run Log            one row appended per nightly run
  Week YYYY-MM-DD    the weekly digest, added on Monday digest runs
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone

log = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
API = "https://sheets.googleapis.com/v4/spreadsheets"
MAX_CELL = 5000   # Sheets allows 50,000 characters a cell; keep rows readable

LEAD_COLUMNS = [
    ("score", "Score"), ("status", "Status"), ("county", "County"), ("municipality", "Town"),
    ("name", "Project"), ("address", "Address"), ("sbl", "SBL"), ("stage", "Stage"),
    ("market", "Market"), ("project_type", "Type"), ("applicant", "Applicant"),
    ("engineer", "Engineer / rep"), ("building_sf", "Building SF"), ("lots", "Lots"),
    ("acres", "Acres"), ("est_value_low", "Est. value low"), ("est_value_high", "Est. value high"),
    ("value_basis", "Value basis"), ("description", "What it is"), ("first_seen", "First seen"),
    ("last_seen", "Last seen"), ("last_stage_change", "Last stage change"),
]
ACTIVITY_COLUMNS = [
    ("meeting_date", "Meeting date"), ("municipality", "Town"), ("project", "Project"),
    ("stage", "Stage"), ("action", "Action"), ("summary", "Summary"), ("evidence", "Evidence (quote)"),
    ("doc_title", "Document"), ("doc_url", "Document link"),
]
DOC_COLUMNS = [
    ("meeting_date", "Meeting date"), ("municipality", "Town"), ("board", "Board"),
    ("doc_type", "Type"), ("title", "Title"), ("status", "Status"), ("text_chars", "Characters read"),
    ("error", "Error"), ("fetched_at", "Fetched"), ("url", "Link"),
]
RUN_LOG_HEADER = ["Run time (UTC)", "Run type", "Sources checked", "New documents",
                  "Projects found", "Errors", "Error detail"]


def _cell(v):
    if v is None:
        return ""
    if isinstance(v, (int, float)):
        return v
    s = str(v)
    return s[:MAX_CELL]


def _table(rows: list[dict], columns) -> list[list]:
    return [[label for _, label in columns]] + [[_cell(r.get(k)) for k, _ in columns] for r in rows]


class SheetWriter:
    def __init__(self, sheet_id: str, session):
        self.sheet_id = sheet_id
        self.s = session

    @classmethod
    def from_env(cls):
        raw = os.environ.get("GDRIVE_SERVICE_ACCOUNT_JSON")
        sheet_id = os.environ.get("GDRIVE_SHEET_ID")
        if not raw or not sheet_id:
            return None
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2 import service_account
        creds = service_account.Credentials.from_service_account_info(json.loads(raw), scopes=SCOPES)
        return cls(sheet_id.strip(), AuthorizedSession(creds))

    def _call(self, method, path="", **kw):
        r = self.s.request(method, f"{API}/{self.sheet_id}{path}", timeout=120, **kw)
        if r.status_code >= 400:
            raise RuntimeError(f"Google Sheets {r.status_code}: {r.text[:300]}")
        return r.json() if r.content else {}

    def _tabs(self) -> dict[str, int]:
        meta = self._call("GET", params={"fields": "sheets.properties(sheetId,title)"})
        return {s["properties"]["title"]: s["properties"]["sheetId"] for s in meta.get("sheets", [])}

    def ensure_tab(self, title: str) -> int:
        tabs = self._tabs()
        if title in tabs:
            return tabs[title]
        rep = self._call("POST", ":batchUpdate", json={"requests": [{"addSheet": {"properties": {"title": title}}}]})
        tab_id = rep["replies"][0]["addSheet"]["properties"]["sheetId"]
        self._style_header(tab_id)
        return tab_id

    def _style_header(self, tab_id: int):
        self._call("POST", ":batchUpdate", json={"requests": [
            {"updateSheetProperties": {"properties": {"sheetId": tab_id, "gridProperties": {"frozenRowCount": 1}},
                                       "fields": "gridProperties.frozenRowCount"}},
            {"repeatCell": {"range": {"sheetId": tab_id, "startRowIndex": 0, "endRowIndex": 1},
                            "cell": {"userEnteredFormat": {"textFormat": {"bold": True},
                                                           "backgroundColor": {"red": 0.76, "green": 0.89, "blue": 0.92}}},
                            "fields": "userEnteredFormat(textFormat,backgroundColor)"}},
        ]})

    def replace_tab(self, title: str, values: list[list]):
        """Clear the tab and write the table. RAW input: scraped text is never run as a formula."""
        self.ensure_tab(title)
        rng = f"'{title}'"
        self._call("POST", f"/values/{rng}:clear")
        self._call("PUT", f"/values/{rng}!A1", params={"valueInputOption": "RAW"}, json={"values": values})

    def append_row(self, title: str, header: list, row: list):
        self.ensure_tab(title)
        rng = f"'{title}'"
        existing = self._call("GET", f"/values/{rng}!A1:A1")
        if not existing.get("values"):
            self._call("PUT", f"/values/{rng}!A1", params={"valueInputOption": "RAW"}, json={"values": [header]})
        self._call("POST", f"/values/{rng}!A1:append",
                   params={"valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"}, json={"values": [row]})


def export_all(store, writer: SheetWriter, run_stats: dict | None = None, run_type: str = "collect"):
    """Rewrite the three data tabs from the database, then log the run."""
    writer.replace_tab("All Leads", _table(store.all_projects(), LEAD_COLUMNS))
    writer.replace_tab("Project Activity", _table(store.all_events(), ACTIVITY_COLUMNS))
    writer.replace_tab("Documents Read", _table(store.all_documents(), DOC_COLUMNS))
    if run_stats is not None:
        errs = run_stats.get("errors") or []
        writer.append_row("Run Log", RUN_LOG_HEADER, [
            datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"), run_type,
            run_stats.get("sources", ""), run_stats.get("new_documents", ""), run_stats.get("projects", ""),
            len(errs), _cell(" | ".join(errs))])


def export_weekly(writer: SheetWriter, csv_text: str, week_label: str):
    import csv
    import io
    rows = list(csv.reader(io.StringIO(csv_text)))
    writer.replace_tab(f"Week {week_label}", rows)


def sync(store, run_stats=None, run_type="collect", weekly_csv=None, week_label=None) -> str:
    """Safe to call every run. Missing secrets or a Google error never fails the collection."""
    try:
        writer = SheetWriter.from_env()
        if writer is None:
            return "drive export skipped: GDRIVE_SERVICE_ACCOUNT_JSON and GDRIVE_SHEET_ID not set"
        export_all(store, writer, run_stats, run_type)
        if weekly_csv and week_label:
            export_weekly(writer, weekly_csv, week_label)
        return "drive export done"
    except Exception as exc:
        log.exception("drive export failed")
        return f"drive export FAILED: {exc}"
