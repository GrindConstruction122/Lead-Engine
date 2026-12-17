"""Command line.

  python run.py collect                 # nightly: all sources
  python run.py collect --only oc-town-wallkill-pb
  python run.py digest --out digest     # writes digest.html and digest.csv
  python run.py collect --dry-run       # in-memory store, nothing saved
  python run.py drive                   # copy everything to the Google Drive sheet now
"""
import argparse
import json
import logging

from lead_engine import digest, gdrive, pipeline
from lead_engine.store import MemoryStore, SupabaseStore


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["collect", "digest", "drive"])
    ap.add_argument("--sources", default="config/sources.yaml")
    ap.add_argument("--only")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--out", default="digest")
    ap.add_argument("--email", action="store_true", help="email the digest (needs SMTP_HOST, DIGEST_TO)")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    store = MemoryStore() if a.dry_run else SupabaseStore()
    if a.command == "collect":
        stats = pipeline.run(store, a.sources, only=a.only)
        print(json.dumps(stats, indent=2, default=str))
        if not a.dry_run:
            print(gdrive.sync(store, run_stats=stats, run_type="collect"))
    elif a.command == "drive":
        print(gdrive.sync(store, run_type="manual export"))
    else:
        page, csv_text = digest.build(store, days=a.days)
        open(f"{a.out}.html", "w").write(page)
        open(f"{a.out}.csv", "w").write(csv_text)
        print(f"wrote {a.out}.html and {a.out}.csv")
        if not a.dry_run:
            from datetime import date
            print(gdrive.sync(store, run_type="weekly digest", weekly_csv=csv_text,
                              week_label=date.today().isoformat()))
        if a.email:
            try:
                print(digest.send(page, csv_text))
            except Exception as exc:  # a mail problem never loses the digest; Drive already has it
                print(f"digest email FAILED: {exc}")


if __name__ == "__main__":
    main()
