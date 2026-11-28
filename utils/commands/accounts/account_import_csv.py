import csv
import re

from database import get_db
from models import MegaAccount

EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


def _parse_row(row):
    """Parse one CSV line into fields, respecting quotes/commas like Sheets exports."""
    try:
        return next(csv.reader([row]))
    except Exception:
        return None


def _looks_like_email(value):
    return bool(EMAIL_RE.match((value or "").strip()))


def _extract_credentials(parts):
    """Pick the email/password out of a row regardless of column order or extra columns.

    Google Sheets (and other spreadsheet) exports may include extra columns,
    reorder email/password, or quote fields containing commas/quotes. This
    looks for the field that is actually an email address and treats the
    remaining non-empty field as the password instead of assuming a fixed
    column order.
    """
    cleaned = [p.strip().strip('"').strip() for p in parts if p is not None]
    cleaned = [p for p in cleaned if p != ""]

    if len(cleaned) < 2:
        return None

    email_idx = next((i for i, p in enumerate(cleaned) if _looks_like_email(p)), None)
    if email_idx is None:
        return None

    email = cleaned[email_idx]
    remaining = [p for i, p in enumerate(cleaned) if i != email_idx]
    if not remaining:
        return None

    # Prefer a remaining field that isn't itself an email (in case of extra
    # columns like name/notes); otherwise just take the first remaining field.
    password = next((p for p in remaining if not _looks_like_email(p)), remaining[0])
    return email, password


def run(args=None):
    try:
        if not args or len(args) < 1:
            return {"status": 400, "message": "Invalid CSV data"}, 400

        with get_db() as db:
            account_ids = []
            skipped = 0
            failed  = 0

            for row in args:
                if not row or not row.strip():
                    continue

                parts = _parse_row(row)
                if parts is None:
                    print(f"Invalid row format: {row}")
                    failed += 1
                    continue

                credentials = _extract_credentials(parts)
                if credentials is None:
                    print(f"Could not detect email/password in row: {row}")
                    failed += 1
                    continue
                email, password = credentials

                account = db.query(MegaAccount).filter(MegaAccount.email == email).first()
                if account:
                    print(f"Account already exists: {email}")
                    skipped += 1
                    continue
                else:
                    new_account = MegaAccount(email=email, password=password)
                    db.add(new_account)
                    db.flush()
                    account_ids.append(new_account.id)
                    db.commit()
                    print(f"Added account: {email}")

                    try:
                        from utils.rclone_config import add_or_update_account
                        add_or_update_account(new_account.id, email, password)
                    except Exception as rclone_err:
                        print(f"WARNING rclone config update failed for {email}: {rclone_err}")

            from utils.stats_cache import invalidate_and_refresh_async
            invalidate_and_refresh_async()

            return {
                "status": 200,
                "account_ids": account_ids,
                "skipped": skipped,
                "failed": failed,
            }, 200

    except Exception as e:
        print(f"Error while processing CSV data: {e}")
        return {"status": 500, "message": "Internal server error"}, 500
