"""Offline tests — no network, no API keys."""
from datetime import date

from lead_engine import collectors, pipeline
from lead_engine.collectors import DocRef, guess_date, parse_agendacenter, parse_link_list, parse_sam
from lead_engine.scoring import score
from lead_engine.store import MemoryStore, dedupe_key, merge_project

WALLKILL_HTML = """
<h3>Planning Board Notices</h3>
<a href="/documents/pb/12-16-2026-PBM-Revised-Agenda.pdf">12 16 2026 PBM Revised Agenda</a>
<a href="/documents/pb/TRC-12-2-2026.pdf">TRC 12-2-2026</a>
<a href="/documents/pb/ROA-11-23-26.pdf">ROA 11-23-26</a>
<h3>Leaf collection</h3><a href="/leaf.html">Leaf schedule</a>
"""

AGENDACENTER_HTML = """
<div><h2>City Council</h2><a href="/AgendaCenter/ViewFile/Agenda/_12102026-900">Agenda</a></div>
<div><h2>Planning Board</h2>
 <a href="/AgendaCenter/ViewFile/Agenda/_12152026-1001">Agenda</a>
 <a href="/AgendaCenter/ViewFile/Minutes/_11172026-990">Minutes</a></div>
"""


def test_link_list_filters_and_dates():
    refs = parse_link_list(WALLKILL_HTML, "https://www.townofwallkill.gov/", r"(?i)(pbm|roa|trc|planning)")
    assert len(refs) == 3
    agenda = refs[0]
    assert agenda.url == "https://www.townofwallkill.gov/documents/pb/12-16-2026-PBM-Revised-Agenda.pdf"
    assert agenda.doc_type == "agenda"
    assert agenda.meeting_date == date(2026, 12, 16)
    assert refs[2].doc_type == "resolution" and refs[2].meeting_date == date(2026, 11, 23)


def test_agendacenter_keeps_only_planning_board():
    refs = parse_agendacenter(AGENDACENTER_HTML, "https://www.cityofnewburgh-ny.gov/AgendaCenter", "Planning Board")
    assert [r.doc_type for r in refs] == ["agenda", "minutes"]
    assert refs[0].meeting_date == date(2026, 12, 15)


def test_guess_date_formats():
    assert guess_date("PB-Minutes-10-27-2026.pdf") == date(2026, 10, 27)
    assert guess_date("pb_ag_12_9_26.pdf") == date(2026, 12, 9)
    assert guess_date("nothing here") is None


def test_sam_parse_keeps_open_local_notices_only():
    def opp(i, title, naics="236220", typ="Solicitation", city="Newburgh", state="NY", zipc="12550"):
        return {"noticeId": i, "title": title, "naicsCode": naics, "type": typ, "postedDate": "2026-12-15",
                "uiLink": f"https://sam.gov/opp/{i}/view",
                "placeOfPerformance": {"city": {"name": city}, "state": {"code": state}, "zip": zipc}}
    payload = {"opportunitiesData": [
        opp("a1", "Construct Main Gate Canopy, Stewart ANGB"),                       # keep
        opp("b2", "Office supplies", naics="424120"),                                  # wrong NAICS
        opp("c3", "Bldg 13 stair and roof", typ="Award Notice"),                       # already awarded
        opp("d4", "Lighting upgrade", city="Fort Drum", zipc="13602"),                 # not local
        opp("e5", "Electrical upgrade Bldg 18B", city="East Orange", state="NJ", zipc="07018"),  # NJ
        {"noticeId": "f6", "title": "Repave lot, Castle Point VA", "naicsCode": "237310",
         "type": "Combined Synopsis/Solicitation", "postedDate": "2026-12-15"},      # no POP, title match
    ]}
    refs = parse_sam(payload, {"naics": ["236220", "237310"]})
    assert [r.url.split("/")[-2] for r in refs] == ["a1", "f6"]
    assert refs[0].doc_type == "bid" and refs[0].meeting_date == date(2026, 12, 15)


def test_scoring_ranks_target_work_above_small_and_huge():
    target = score({"name": "Retail pad", "stage": "final", "market": "commercial", "building_sf": 4500,
                    "engineer": "Fusco Engineering"})
    shed = score({"name": "Smith shed", "stage": "approved", "market": "residential", "description": "new shed"})
    huge = score({"name": "Neelytown Road Warehouse", "stage": "preliminary", "market": "commercial",
                  "description": "900,000 SF warehouse"})
    assert target > huge > shed
    assert 0 <= shed <= 100 and target <= 100


def test_dedupe_and_merge():
    k1 = dedupe_key("Orange", "Wallkill", {"address": "465 Schutt Road"})
    k2 = dedupe_key("Orange", "Wallkill", {"address": "465 SCHUTT RD."})
    assert k1 == k2
    first = merge_project(None, {"name": "BESS", "stage": "preliminary", "engineer": None}, date(2026, 1, 21))
    later = merge_project(first, {"name": "BESS", "stage": "approved", "engineer": "MHE"}, date(2026, 6, 3))
    assert later["first_seen"] == "2026-01-21" and later["last_seen"] == "2026-06-03"
    assert later["stage"] == "approved" and later["engineer"] == "MHE"
    assert later["last_stage_change"] == "2026-06-03"


def test_pipeline_end_to_end_with_fakes(monkeypatch, tmp_path):
    src_file = tmp_path / "sources.yaml"
    src_file.write_text("""
defaults: {county: Orange, min_seconds_between_requests: 0}
sources:
  - {id: t1, municipality: Wallkill, muni_type: Town, board: Planning Board, adapter: fake, url: https://x.test/}
""")
    ref = DocRef(url="https://x.test/a.pdf", title="12 16 2026 PBM Agenda", doc_type="agenda",
                 meeting_date=date(2026, 12, 16))
    monkeypatch.setitem(collectors.ADAPTERS, "fake", lambda f, s: [ref])
    monkeypatch.setitem(pipeline.ADAPTERS, "fake", lambda f, s: [ref])
    monkeypatch.setattr(pipeline, "document_text",
                        lambda f, r: ("Planning Board agenda. 465 Schutt Road battery storage site plan ..." * 3, "abc"))

    def fake_extractor(text, context):
        assert "Wallkill" in context
        return [{"name": "East Wallkill BESS", "address": "465 Schutt Road", "stage": "public_hearing",
                 "market": "commercial", "description": "Battery storage site plan", "evidence": "public hearing"}]

    store = MemoryStore()
    stats = pipeline.run(store, str(src_file), extractor=fake_extractor)
    assert stats["new_documents"] == 1 and stats["projects"] == 1 and not stats["errors"]
    proj = next(iter(store.projects.values()))
    assert proj["municipality"] == "Wallkill" and proj["score"] > 0
    # second run: same document is not read again
    stats2 = pipeline.run(store, str(src_file), extractor=fake_extractor)
    assert stats2["new_documents"] == 0


def test_drive_export_writes_all_tabs(monkeypatch):
    # never touch the real sheet, even when CI has the Google secrets
    monkeypatch.delenv("GDRIVE_SERVICE_ACCOUNT_JSON", raising=False)
    monkeypatch.delenv("GDRIVE_SHEET_ID", raising=False)
    from lead_engine import gdrive

    class FakeWriter:
        def __init__(self):
            self.tabs, self.log = {}, []

        def replace_tab(self, title, values):
            self.tabs[title] = values

        def append_row(self, title, header, row):
            self.log.append(row)

    store = MemoryStore()
    store.upsert_source({"id": "s1", "municipality": "Wallkill", "board": "Planning Board"})
    doc_id = store.add_document({"source_id": "s1", "url": "https://x/a.pdf", "title": "Agenda",
                                 "meeting_date": "2026-12-16"})
    pid = store.save_project({"dedupe_key": "k", "name": "=HYPERLINK(\"evil\")", "municipality": "Wallkill",
                              "score": 70})
    store.add_event({"project_id": pid, "document_id": doc_id, "meeting_date": "2026-12-16", "stage": "sketch"})
    w = FakeWriter()
    gdrive.export_all(store, w, {"sources": 1, "new_documents": 1, "projects": 1, "errors": []})
    assert set(w.tabs) == {"All Leads", "Project Activity", "Documents Read"}
    assert w.tabs["All Leads"][1][4] == "=HYPERLINK(\"evil\")"   # stored as text; sheet writes RAW
    assert w.tabs["Project Activity"][1][7] == "Agenda"
    assert w.tabs["Documents Read"][1][1] == "Wallkill"
    assert len(w.log) == 1
    assert gdrive.sync(store).startswith("drive export skipped")


def test_link_list_matches_pdf_with_version_query():
    page = ('<a href="/Portals/8/Documents/Planning Board/QC Draft Approval Resolution.pdf?ver=VSBI8%3d%3d">'
            '11/21/25: Draft Approval Resolution</a><a href="/Contact">Contact</a>')
    refs = parse_link_list(page, "https://townofmontgomeryny.gov/Government/Planning-Board", r"(?i)\.pdf$")
    assert len(refs) == 1 and refs[0].doc_type == "resolution"


def test_sam_bergen_nj_counts_as_local():
    from lead_engine.collectors import is_local
    nj = {"title": "Repave lot", "placeOfPerformance": {"city": {"name": "Hackensack"}, "state": {"code": "NJ"}, "zip": "07601"}}
    nj_far = {"title": "Pier repair", "placeOfPerformance": {"city": {"name": "Newark"}, "state": {"code": "NJ"}, "zip": "07102"}}
    assert is_local(nj) and not is_local(nj_far)


def test_county_wide_source_uses_town_from_document(monkeypatch):
    store = MemoryStore()
    src = {"id": "uc", "county": "Ulster", "municipality": "Ulster County", "muni_type": "County",
           "board": "County Planning Board", "county_wide": True}
    ref = DocRef(url="https://x/2026-10-referral-agenda.pdf", title="Referral Agenda", doc_type="agenda",
                 meeting_date=date(2026, 10, 7))
    monkeypatch.setattr(pipeline, "document_text",
                        lambda f, r: ("Shandaken  54 Main St  nine-room hotel on second floor " * 5, "abc"))
    fake = lambda text, ctx: [{"name": "54 Main St.", "town": "Shandaken", "stage": "other", "description": "hotel"}]
    pipeline.process_document(store, None, src, ref, fake)
    assert [p["municipality"] for p in store.projects.values()] == ["Shandaken"]


def test_browser_list_uses_rendered_html():
    class FakeBrowser:
        def page_html(self, url, wait_for=None, settle_ms=0, **kw):
            return '<a href="/docs/2026-12-16-PB-Agenda.pdf">PB Agenda</a><a href="/about">About</a>'
    class F:
        browser = FakeBrowser()
    refs = collectors.browser_list(F(), {"url": "https://town.example/agendas", "link_pattern": "(?i)PB-Agenda"})
    assert [r.url for r in refs] == ["https://town.example/docs/2026-12-16-PB-Agenda.pdf"]


def test_page_snapshot_one_record_per_week():
    refs = collectors.page_snapshot(None, {"url": "https://village.example/notices", "board": "PB notices"})
    assert len(refs) == 1 and "#week-" in refs[0].url and refs[0].doc_type == "notice"


def test_month_name_dates_and_base_href():
    from datetime import date as d
    assert collectors.guess_date("Jan 14, 2026 7:00 PM Minutes") == d(2026, 1, 14)
    assert collectors.guess_date("March 9th, 2026 – Minutes") == d(2026, 3, 9)
    html = "<html><head><base href='https://v.example/'></head><body><a href='Documents/PB/x.pdf'>x</a></body></html>"
    refs = collectors.parse_link_list(html, "https://v.example/government/page.php", r"\.pdf")
    assert refs[0].url == "https://v.example/Documents/PB/x.pdf"
