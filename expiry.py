#!/usr/bin/env python3
"""
expiry-reminder: Track expiring services, certificates, and licenses.
Sends email alerts via Microsoft Graph API (Entra / Azure AD).

Usage:
  expiry add "SSL cert prod.example.com" 2026-01-15
  expiry add "Adobe License" 2026-06-30 --notes "Purchased via IT portal"
  expiry list
  expiry remove 3
  expiry check --dry-run
"""

import argparse
import sqlite3
import os
import sys
import time
import logging
import subprocess
from datetime import datetime, date
from pathlib import Path

import yaml
import requests

# ---------------------------------------------------------------------------
# Config & paths
# ---------------------------------------------------------------------------

CONFIG_PATH = os.environ.get("EXPIRY_CONFIG", "/opt/expiry-reminder/config/config.yaml")
DB_PATH = os.environ.get("EXPIRY_DB", "/opt/expiry-reminder/data/reminders.db")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("expiry")


def load_config() -> dict:
    path = Path(CONFIG_PATH)
    if not path.exists():
        sys.exit(
            f"ERROR: Config file not found at {CONFIG_PATH}\n"
            f"Copy config.example.yaml to {CONFIG_PATH} and fill in your values."
        )
    with open(path) as f:
        return yaml.safe_load(f)


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------

def get_db() -> sqlite3.Connection:
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")   # Safe for concurrent access
    db.execute("PRAGMA foreign_keys=ON")
    return db


def init_db() -> sqlite3.Connection:
    db = get_db()
    db.executescript("""
        CREATE TABLE IF NOT EXISTS reminders (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            name        TEXT    NOT NULL,
            expiry_date TEXT    NOT NULL,
            added_by    TEXT    NOT NULL,
            added_at    TEXT    NOT NULL,
            notes       TEXT    DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS sent_alerts (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            reminder_id  INTEGER NOT NULL REFERENCES reminders(id) ON DELETE CASCADE,
            alert_type   TEXT    NOT NULL,   -- '1month' | '2weeks' | '1day'
            sent_at      TEXT    NOT NULL,
            UNIQUE(reminder_id, alert_type)
        );
    """)
    db.commit()
    return db


# ---------------------------------------------------------------------------
# Microsoft Graph / Entra email
# ---------------------------------------------------------------------------

def _get_access_token(cfg: dict) -> str:
    tenant_id     = cfg["entra"]["tenant_id"]
    client_id     = cfg["entra"]["client_id"]
    client_secret = cfg["entra"]["client_secret"]

    url  = f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token"
    data = {
        "grant_type":    "client_credentials",
        "client_id":     client_id,
        "client_secret": client_secret,
        "scope":         "https://graph.microsoft.com/.default",
    }
    resp = requests.post(url, data=data, timeout=15)
    resp.raise_for_status()
    return resp.json()["access_token"]


def _build_email_body(name: str, expiry_date: str, days_left: int,
                      added_by: str, alert_type: str) -> str:
    colors = {
        "1month": ("#f59e0b", "⚠️",  "1 Month Warning"),
        "2weeks": ("#f97316", "🔶",  "2 Weeks Warning"),
        "1day":   ("#ef4444", "🚨",  "Expiring Tomorrow"),
    }
    color, icon, label = colors[alert_type]
    days_text = f"{days_left} day{'s' if days_left != 1 else ''}"

    return f"""
<!DOCTYPE html>
<html>
<body style="margin:0;padding:0;background:#f3f4f6;font-family:'Segoe UI',Arial,sans-serif">
  <div style="max-width:580px;margin:32px auto;border-radius:10px;overflow:hidden;
              box-shadow:0 2px 12px rgba(0,0,0,.1)">
    <div style="background:{color};padding:28px 32px">
      <h2 style="margin:0;color:#fff;font-size:22px">{icon} Expiry Alert — {label}</h2>
    </div>
    <div style="background:#fff;padding:32px">
      <table style="width:100%;border-collapse:collapse;font-size:15px">
        <tr>
          <td style="padding:10px 0;color:#6b7280;width:160px">Item</td>
          <td style="padding:10px 0;font-weight:600;color:#111">{name}</td>
        </tr>
        <tr style="border-top:1px solid #f3f4f6">
          <td style="padding:10px 0;color:#6b7280">Expiry Date</td>
          <td style="padding:10px 0;font-weight:600;color:#111">{expiry_date}</td>
        </tr>
        <tr style="border-top:1px solid #f3f4f6">
          <td style="padding:10px 0;color:#6b7280">Days Remaining</td>
          <td style="padding:10px 0;font-weight:700;color:{color}">{days_text}</td>
        </tr>
        <tr style="border-top:1px solid #f3f4f6">
          <td style="padding:10px 0;color:#6b7280">Recorded By</td>
          <td style="padding:10px 0;color:#374151">{added_by}</td>
        </tr>
      </table>
    </div>
    <div style="background:#f9fafb;padding:16px 32px;border-top:1px solid #e5e7eb">
      <p style="margin:0;font-size:12px;color:#9ca3af">
        Sent automatically by the Expiry Reminder system on {date.today().isoformat()}.
      </p>
    </div>
  </div>
</body>
</html>
""".strip()


def send_alert_email(cfg: dict, reminder: sqlite3.Row, days_left: int, alert_type: str):
    labels = {"1month": "1 Month", "2weeks": "2 Weeks", "1day": "Tomorrow"}
    subject = f"[Expiry Alert] {reminder['name']} — Expires in {labels[alert_type]}"

    body    = _build_email_body(
        name        = reminder["name"],
        expiry_date = reminder["expiry_date"],
        days_left   = days_left,
        added_by    = reminder["added_by"],
        alert_type  = alert_type,
    )

    token  = _get_access_token(cfg)
    sender = cfg["email"]["sender"]

    to_raw = cfg["email"]["to"]
    to_list = [to_raw] if isinstance(to_raw, str) else to_raw
    cc_list = cfg["email"].get("cc", [])

    message = {
        "subject": subject,
        "body":    {"contentType": "HTML", "content": body},
        "toRecipients": [{"emailAddress": {"address": a}} for a in to_list],
        "ccRecipients": [{"emailAddress": {"address": a}} for a in cc_list],
    }

    url     = f"https://graph.microsoft.com/v1.0/users/{sender}/sendMail"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    resp    = requests.post(url, headers=headers, json={"message": message, "saveToSentItems": True}, timeout=15)
    resp.raise_for_status()


# ---------------------------------------------------------------------------
# Core check logic
# ---------------------------------------------------------------------------

# Alert thresholds: (max days remaining to trigger, alert_type label, description)
ALERT_THRESHOLDS = [
    (30, "1month", "~1 month"),
    (14, "2weeks", "~2 weeks"),
    (1,  "1day",   "tomorrow"),
]


def run_check(dry_run: bool = False) -> int:
    cfg = load_config()
    db  = init_db()
    today = date.today()
    sent  = 0

    reminders = db.execute(
        "SELECT * FROM reminders ORDER BY expiry_date ASC"
    ).fetchall()

    if not reminders:
        log.info("No reminders in database. Nothing to check.")
        return 0

    for r in reminders:
        expiry    = date.fromisoformat(r["expiry_date"])
        days_left = (expiry - today).days

        for threshold, alert_type, desc in ALERT_THRESHOLDS:
            if days_left <= threshold:
                already_sent = db.execute(
                    "SELECT id FROM sent_alerts WHERE reminder_id=? AND alert_type=?",
                    (r["id"], alert_type),
                ).fetchone()

                if already_sent:
                    continue  # Already notified for this window

                if dry_run:
                    print(f"  [DRY-RUN] Would send '{alert_type}' alert — "
                          f"'{r['name']}' expires in {days_left}d ({desc})")
                    sent += 1
                    continue

                try:
                    send_alert_email(cfg, r, days_left, alert_type)
                    db.execute(
                        "INSERT INTO sent_alerts (reminder_id, alert_type, sent_at) VALUES (?,?,?)",
                        (r["id"], alert_type, datetime.now().isoformat()),
                    )
                    db.commit()
                    log.info(f"  ✓ Sent '{alert_type}' alert for: {r['name']} ({days_left}d left)")
                    sent += 1
                except Exception as exc:
                    log.error(f"  ✗ Failed to send alert for '{r['name']}': {exc}")

    if sent == 0:
        log.info("No new alerts to send today.")
    else:
        log.info(f"Done — {sent} alert(s) dispatched.")

    return sent


# ---------------------------------------------------------------------------
# CLI commands
# ---------------------------------------------------------------------------

def _current_user() -> str:
    for env_var in ("SUDO_USER", "USER", "LOGNAME"):
        val = os.environ.get(env_var)
        if val:
            return val
    try:
        return subprocess.check_output(["whoami"], text=True).strip()
    except Exception:
        return "unknown"


def cmd_add(args):
    try:
        expiry_date = date.fromisoformat(args.date)
    except ValueError:
        sys.exit(f"ERROR: Invalid date '{args.date}'. Use YYYY-MM-DD format (e.g. 2026-12-31).")

    today = date.today()
    if expiry_date < today:
        print(f"WARNING: {args.date} is already in the past. Adding anyway.")
    elif expiry_date == today:
        print("WARNING: Expiry date is today.")

    db       = init_db()
    username = _current_user()

    db.execute(
        "INSERT INTO reminders (name, expiry_date, added_by, added_at, notes) VALUES (?,?,?,?,?)",
        (args.name, str(expiry_date), username, datetime.now().isoformat(), args.notes or ""),
    )
    db.commit()
    print(f"✓ Added: '{args.name}' — expires {expiry_date} (recorded by {username})")


def cmd_list(args):
    db    = init_db()
    today = date.today()
    rows  = db.execute("SELECT * FROM reminders ORDER BY expiry_date ASC").fetchall()

    if not rows:
        print("No reminders found. Add one with:  expiry add \"Item name\" YYYY-MM-DD")
        return

    id_w, name_w, date_w, days_w, user_w = 4, 38, 12, 10, 20
    header = (f"{'ID':<{id_w}}  {'Name':<{name_w}}  {'Expires':<{date_w}}  "
              f"{'Days Left':<{days_w}}  {'Added By':<{user_w}}  Notes")
    print("\n" + header)
    print("─" * len(header))

    for r in rows:
        expiry    = date.fromisoformat(r["expiry_date"])
        days_left = (expiry - today).days

        if days_left < 0:
            status = "EXPIRED"
        elif days_left == 0:
            status = "TODAY"
        else:
            status = f"{days_left}d"

        # Colour the status in terminal
        if days_left < 0:
            status_str = f"\033[31m{status:<{days_w}}\033[0m"
        elif days_left <= 14:
            status_str = f"\033[33m{status:<{days_w}}\033[0m"
        else:
            status_str = f"{status:<{days_w}}"

        name_trunc = r["name"][:name_w - 1] + "…" if len(r["name"]) > name_w else r["name"]
        print(f"{r['id']:<{id_w}}  {name_trunc:<{name_w}}  {r['expiry_date']:<{date_w}}  "
              f"{status_str}  {r['added_by'][:user_w - 1]:<{user_w}}  {r['notes'] or ''}")
    print()


def cmd_remove(args):
    db = init_db()
    r  = db.execute("SELECT * FROM reminders WHERE id=?", (args.id,)).fetchone()
    if not r:
        sys.exit(f"ERROR: No reminder with ID {args.id}. Run 'expiry list' to see IDs.")

    confirm = input(f"Remove '{r['name']}' (expires {r['expiry_date']})? [y/N] ").strip().lower()
    if confirm != "y":
        print("Aborted.")
        return

    db.execute("DELETE FROM reminders WHERE id=?", (args.id,))
    db.commit()
    print(f"✓ Removed: '{r['name']}'")


def cmd_check(args):
    log.info(f"Running expiry check for {date.today()}...")
    run_check(dry_run=args.dry_run)


def cmd_scheduler(_args):
    """Long-running loop — used as the Docker container entrypoint."""
    cfg          = load_config()
    check_hour   = int(cfg.get("scheduler", {}).get("check_hour", 8))
    last_checked = None

    log.info(f"Expiry Reminder scheduler started. Daily check at {check_hour:02d}:00 UTC.")

    while True:
        now  = datetime.utcnow()
        today = now.date()

        if now.hour == check_hour and today != last_checked:
            log.info("Running scheduled daily check...")
            try:
                run_check()
            except Exception as exc:
                log.error(f"Scheduled check failed: {exc}")
            last_checked = today

        time.sleep(60)   # Wake every minute to check the hour


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        prog="expiry",
        description="Expiry Reminder — track SSL certs, licenses, and services that expire.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  expiry add "SSL cert api.example.com" 2026-09-01
  expiry add "Adobe CC License" 2026-12-31 --notes "Renewed via IT portal"
  expiry list
  expiry remove 4
  expiry check --dry-run
        """,
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="<command>")

    # add
    p_add = sub.add_parser("add", help="Add a new expiry reminder")
    p_add.add_argument("name", help='Item name, e.g. "SSL cert prod.example.com"')
    p_add.add_argument("date", help="Expiry date in YYYY-MM-DD format")
    p_add.add_argument("--notes", "-n", metavar="TEXT", help="Optional notes")
    p_add.set_defaults(func=cmd_add)

    # list
    p_list = sub.add_parser("list", help="List all reminders")
    p_list.set_defaults(func=cmd_list)

    # remove
    p_rm = sub.add_parser("remove", help="Remove a reminder by ID")
    p_rm.add_argument("id", type=int, help="Reminder ID (from 'expiry list')")
    p_rm.set_defaults(func=cmd_remove)

    # check
    p_chk = sub.add_parser("check", help="Run the alert check right now")
    p_chk.add_argument("--dry-run", action="store_true", help="Show what would be sent, don't send")
    p_chk.set_defaults(func=cmd_check)

    # scheduler (internal / Docker)
    p_sched = sub.add_parser("scheduler", help="Start background scheduler (used by Docker)")
    p_sched.set_defaults(func=cmd_scheduler)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
