# Municipal Lead Engine

Finds construction projects early: planning boards, county GML 239 referrals, federal and state bid notices.
Runs nightly on GitHub Actions, stores projects in Supabase, and sends a weekly ranked list.

## How it works
1. **Collect** — `config/sources.yaml` lists each source and its adapter:
   - `link_list` — a page of agenda/minutes links (WordPress, Wix, static sites)
   - `civicplus_agendacenter` — CivicPlus AgendaCenter (County, City of Newburgh, Middletown, Tuxedo)
   - `sam_gov` — SAM.gov official Get Opportunities API (free key; ~10 calls/day on a personal key)
   - `email_inbox` — alert emails the client subscribes to (NYS Contract Reporter, Empire State
     Purchasing Group / BidNet, town agenda lists). We read his alerts; we do not crawl those sites.
2. **Read** — PDF/HTML to text; Claude extracts each project (name, address, applicant, engineer, stage, size).
3. **Track** — one row per project across meetings; stage changes are dated.
4. **Score** — 0–100 for a GC targeting $250K–$1M commercial, residential and municipal work (`lead_engine/scoring.py`).
5. **Digest** — Monday: top projects of the week as HTML + CSV.

## Ground rules built into the code
- Every request checks the site's robots.txt first. A disallowed page is never fetched; the run logs it
  so that source can be covered by an email list or a records request instead.
- The crawler names itself and gives a contact address (`LEAD_ENGINE_CONTACT`), and waits 5 seconds
  between requests to the same site.
- Sites whose terms restrict automated or commercial use (NYS Contract Reporter, BidNet) are covered
  only through the client's own email alerts.
- Extracted values are reported as written; any dollar estimate carries its basis.

## Setup
1. Supabase: run `db/schema.sql` in the SQL editor.
2. GitHub: private repo → Settings → Secrets → Actions. Add:
   `SUPABASE_URL`, `SUPABASE_SERVICE_KEY`, `ANTHROPIC_API_KEY`, `LEAD_ENGINE_CONTACT`,
   optional `SAM_API_KEY`, `IMAP_HOST`, `IMAP_USER`, `IMAP_PASSWORD`.
3. Actions → nightly-collect → Run workflow (first run by hand).

## Local commands
```
pip install -r requirements.txt
python -m pytest -q
python run.py collect --only oc-town-wallkill-pb --dry-run
python run.py digest --out digest
```

## Adding a town
Add an entry to `config/sources.yaml` with the adapter and the page URL from the source-list Sheet.
Run it once with `--only <id> --dry-run` and check what it found before turning it on.

## Known limits
- Scanned (image-only) PDFs are logged as "needs OCR" and skipped for now.
- Some town sites load file lists with JavaScript; `link_list` will find nothing there. Those need a
  browser-based adapter (next phase) or the town's email list.
