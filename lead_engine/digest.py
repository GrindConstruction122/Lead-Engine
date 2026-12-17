"""Weekly digest: the top-scored projects seen in the last N days, as HTML and CSV."""
from __future__ import annotations

import csv
import html
import io
from datetime import date, timedelta

COLUMNS = [("score", "Score"), ("municipality", "Town"), ("name", "Project"), ("address", "Address"),
           ("stage", "Stage"), ("market", "Market"), ("engineer", "Engineer / rep"),
           ("applicant", "Applicant"), ("description", "What it is"), ("last_seen", "Last seen")]


def build(store, days: int = 7, limit: int = 40) -> tuple[str, str]:
    since = (date.today() - timedelta(days=days)).isoformat()
    rows = store.top_projects(since, limit)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([label for _, label in COLUMNS])
    for r in rows:
        w.writerow([r.get(k, "") for k, _ in COLUMNS])
    head = "".join(f"<th>{label}</th>" for _, label in COLUMNS)
    body = "".join("<tr>" + "".join(f"<td>{html.escape(str(r.get(k) or ''))}</td>" for k, _ in COLUMNS) + "</tr>"
                   for r in rows)
    page = (f"<h2>New and moving projects — week ending {date.today():%b %d, %Y}</h2>"
            f"<p>{len(rows)} projects, highest score first. Scores rank follow-up; they are not estimates.</p>"
            f"<table border='1' cellpadding='4' cellspacing='0'><tr>{head}</tr>{body}</table>")
    return page, buf.getvalue()


def send(page_html: str, csv_text: str) -> str:
    """Email the digest from the lead-engine mailbox.

    Uses IMAP_USER / IMAP_PASSWORD (same mailbox and app password) plus SMTP_HOST and DIGEST_TO.
    """
    import os
    import smtplib
    from email.message import EmailMessage

    host = os.environ.get("SMTP_HOST")
    user = os.environ.get("IMAP_USER")
    pw = os.environ.get("IMAP_PASSWORD")
    to = [a.strip() for a in os.environ.get("DIGEST_TO", "").split(",") if a.strip()]
    if not all((host, user, pw, to)):
        return "email not sent: SMTP_HOST, IMAP_USER, IMAP_PASSWORD and DIGEST_TO are all required"
    msg = EmailMessage()
    msg["Subject"] = f"Project leads — week ending {date.today():%b %d, %Y}"
    msg["From"] = user
    msg["To"] = ", ".join(to)
    msg.set_content("This week's project leads are in the attached spreadsheet and the HTML version of this email.")
    msg.add_alternative(page_html, subtype="html")
    msg.add_attachment(csv_text.encode(), maintype="text", subtype="csv",
                       filename=f"project-leads-{date.today():%Y-%m-%d}.csv")
    port = int(os.environ.get("SMTP_PORT", "587"))
    with smtplib.SMTP(host, port, timeout=60) as s:
        s.starttls()
        s.login(user, pw)
        s.send_message(msg)
    return f"digest emailed to {len(to)} recipient(s)"
