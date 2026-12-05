#!/usr/bin/env python3
"""
Daily order follow-up alert script for Telegram.
Schedule via cron (e.g., 9:00 AM IST daily):
    0 9 * * * /path/to/venv/bin/python /path/to/mayachem/scripts/send_followup_telegram.py
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from app import create_app, send_telegram_followup_digest  # noqa: E402


def main():
    force = "--force" in sys.argv
    app = create_app()
    with app.app_context():
        ok, msg = send_telegram_followup_digest(force_send=force)
        print(msg)
        sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
