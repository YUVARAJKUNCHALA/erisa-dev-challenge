"""Validated, repeatable imports for the hospital CSV formats.

import_data returns {kind, total, added, updated, skipped, errors, warnings}.
Errors and warnings identify a CSV line, never echo patient data. Invalid rows are
skipped; valid rows remain importable. The caller owns the transaction.
"""

import csv
import hashlib
import io
import json
import re
import sqlite3
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation


HEADERS = {
    "accounts": {"account_id", "hospital_name", "city", "state"},
    "claims": {"account_id", "claim_number", "patient_ref", "payer_name", "date_of_service", "billed_amount", "expected_amount", "denial_date", "denial_received_date", "denial_reason", "status", "next_follow_up", "created_at"},
    "payments": {"account_id", "claim_number", "payment_date", "amount", "reference"},
    "activities": {"account_id", "claim_number", "activity_date", "type", "author", "note"},
}
STATUSES = {x.casefold(): x for x in ("New", "Appealed", "In Review", "Paid", "Denied - Final")}
KINDS = {x.casefold(): x for x in ("Call", "Email", "Chat", "Note")}


def _required(row, key):
    value = (row.get(key) or "").strip()
    if not value:
        raise ValueError(f"{key} is required")
    return value


def _identifier(row, key):
    value = _required(row, key).upper()
    # Some senders left-pad numeric claim numbers. Keep alphanumeric IDs intact.
    if key == "claim_number" and value.isascii() and value.isdigit():
        value = value.lstrip("0") or "0"
    return value


def _date(value, field, required=True):
    value = (value or "").strip()
    if not value:
        if required:
            raise ValueError(f"{field} is required")
        return None
    for fmt in ("%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            pass
    raise ValueError(f"{field} must be a date (YYYY-MM-DD or MM/DD/YYYY)")


def _timestamp(value):
    value = (value or "").strip()
    if not value:
        raise ValueError("created_at is required")
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("created_at must be an ISO date and time") from None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt.isoformat(timespec="seconds")


def _cents(value, field, positive=False):
    raw = (value or "").strip()
    # Accept currency formatting while rejecting ambiguous or malformed numbers.
    if not re.fullmatch(r"\$?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?", raw):
        raise ValueError(f"{field} must be a non-negative amount with at most two decimal places")
    try:
        amount = Decimal(raw.replace("$", "").replace(",", ""))
        cents = int(amount * 100)
    except (InvalidOperation, ValueError, OverflowError):
        raise ValueError(f"{field} is invalid") from None
    if cents > 9_000_000_000_000_000 or (positive and cents <= 0):
        raise ValueError(f"{field} is out of range")
    return cents


def _claim_id(conn, row):
    account_id, number = _identifier(row, "account_id"), _identifier(row, "claim_number")
    claim = conn.execute("SELECT id FROM claims WHERE account_id = ? AND claim_number = ?", (account_id, number)).fetchone()
    if not claim:
        raise ValueError("referenced claim was not found; import accounts and claims first")
    return claim["id"]


def _account(conn, row, warnings):
    account_id = _identifier(row, "account_id")
    values = (_required(row, "hospital_name"), (row.get("city") or "").strip(), (row.get("state") or "").strip().upper())
    old = conn.execute("SELECT hospital_name, city, state FROM accounts WHERE account_id = ?", (account_id,)).fetchone()
    if old is None:
        conn.execute("INSERT INTO accounts (account_id,hospital_name,city,state) VALUES (?,?,?,?)", (account_id, *values))
        return "added"
    if tuple(old) == values:
        return "skipped"
    conn.execute("UPDATE accounts SET hospital_name=?,city=?,state=? WHERE account_id=?", (*values, account_id))
    return "updated"


def _claim(conn, row, warnings):
    account_id, number = _identifier(row, "account_id"), _identifier(row, "claim_number")
    if not conn.execute("SELECT 1 FROM accounts WHERE account_id=?", (account_id,)).fetchone():
        raise ValueError("referenced account was not found; import accounts first")
    status_raw = _required(row, "status")
    status = STATUSES.get(status_raw.casefold())
    if not status:
        raise ValueError("status is not recognized")
    received = _date(row.get("denial_received_date"), "denial_received_date", False)
    payer = (row.get("payer_name") or "").strip()
    if not received:
        warnings.append("denial receipt date is missing; appeal deadline is unknown")
    if not payer:
        warnings.append("payer is missing")
    service = _date(row.get("date_of_service"), "date_of_service")
    denial = _date(row.get("denial_date"), "denial_date")
    if denial < service:
        warnings.append("denial date is before the date of service; verify source data")
    if received and received < denial:
        warnings.append("denial receipt date is before the denial date; verify source data")
    fields = ("patient_ref", "payer_name", "date_of_service", "billed_cents", "expected_cents", "denial_date", "denial_received_date", "denial_reason", "status", "next_follow_up", "created_at")
    values = (_required(row, "patient_ref"), payer, service,
              _cents(row.get("billed_amount"), "billed_amount"), _cents(row.get("expected_amount"), "expected_amount"),
              denial, received, (row.get("denial_reason") or "").strip(), status,
              _date(row.get("next_follow_up"), "next_follow_up", False), _timestamp(row.get("created_at")))
    old = conn.execute("SELECT id, imported_status, " + ", ".join(fields) + " FROM claims WHERE account_id=? AND claim_number=?", (account_id, number)).fetchone()
    if old is None:
        conn.execute("INSERT INTO claims (account_id,claim_number,imported_status," + ",".join(fields) + ") VALUES (" + ",".join("?" for _ in range(len(fields)+3)) + ")", (account_id, number, status, *values))
        return "added"
    old_values = tuple((old["imported_status"] or old["status"]) if f == "status" else old[f] for f in fields)
    old_created = _timestamp(old["created_at"])
    if values[-1] < old_created:
        warnings.append("older claim version skipped")
        return "skipped"
    if values[-1] == old_created:
        if old_values[:-1] != values[:-1]:
            raise ValueError("claim version conflicts with an existing version at the same timestamp")
        return "skipped"
    if old["status"] == "Denied - Final" and status != "Denied - Final":
        raise ValueError("a final denial cannot be reopened by import without a reason; reopen it in the app")
    conn.execute("UPDATE claims SET imported_status=?," + ",".join(f + "=?" for f in fields) + " WHERE id=?", (status, *values, old["id"]))
    if old["status"] != status:
        conn.execute("INSERT INTO status_history (claim_id,old_status,new_status,reason,author,created_at) VALUES (?,?,?,?,?,?)", (old["id"], old["status"], status, "Hospital import", "CSV import", datetime.now(timezone.utc).isoformat()))
    return "updated"


def _payment(conn, row, warnings):
    claim_id = _claim_id(conn, row)
    reference = _identifier(row, "reference")
    values = (_date(row.get("payment_date"), "payment_date"), _cents(row.get("amount"), "amount", True))
    old = conn.execute("SELECT payment_date,amount_cents FROM payments WHERE claim_id=? AND reference=?", (claim_id, reference)).fetchone()
    if old is not None:
        if tuple(old) != values:
            raise ValueError("payment reference conflicts with an existing payment")
        return "skipped"
    conn.execute("INSERT INTO payments (claim_id,payment_date,amount_cents,reference) VALUES (?,?,?,?)", (claim_id, *values, reference))
    return "added"


def _activity(conn, row, warnings):
    claim_id = _claim_id(conn, row)
    activity_date = _date(row.get("activity_date"), "activity_date")
    kind = KINDS.get(_required(row, "type").casefold())
    if not kind:
        raise ValueError("type must be Call, Email, Chat or Note")
    author, note = _required(row, "author"), _required(row, "note")
    # The source has no activity ID; identical source records cannot be distinguished.
    source = [_identifier(row, "account_id"), _identifier(row, "claim_number"), activity_date, kind, author, note]
    key = hashlib.sha256(json.dumps(source, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    if conn.execute("SELECT 1 FROM activities WHERE source_key=?", (key,)).fetchone():
        return "skipped"
    conn.execute("INSERT INTO activities (claim_id,activity_date,kind,author,note,source_key,created_at) VALUES (?,?,?,?,?,?,?)", (claim_id, activity_date, kind, author, note, key, datetime.now(timezone.utc).isoformat()))
    return "added"


def import_data(conn: sqlite3.Connection, kind: str, content: bytes) -> dict:
    """Import a CSV with row-level errors; caller commits or rolls back changes."""
    if kind not in HEADERS:
        raise ValueError("Unknown import type")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("CSV must be UTF-8 encoded") from None
    try:
        reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
        headers = reader.fieldnames
        if not headers or len(headers) != len(set(headers)) or not HEADERS[kind].issubset(headers):
            missing = sorted(HEADERS[kind] - set(headers or []))
            raise ValueError("Invalid CSV headers" + (": missing " + ", ".join(missing) if missing else ""))
        rows = [(reader.line_num, row) for row in reader]
    except csv.Error as exc:
        raise ValueError("Malformed CSV") from exc
    result = {"kind": kind, "total": len(rows), "added": 0, "updated": 0, "skipped": 0, "errors": [], "warnings": []}
    handler = {"accounts": _account, "claims": _claim, "payments": _payment, "activities": _activity}[kind]
    if not conn.in_transaction:
        conn.execute("BEGIN")
    for line, row in rows:
        warnings = []
        conn.execute("SAVEPOINT import_row")
        try:
            if None in row or any(v is None for v in row.values()):
                raise ValueError("row has the wrong number of columns")
            outcome = handler(conn, row, warnings)
            result[outcome] += 1
            conn.execute("RELEASE SAVEPOINT import_row")
        except (ValueError, sqlite3.IntegrityError) as exc:
            conn.execute("ROLLBACK TO SAVEPOINT import_row")
            conn.execute("RELEASE SAVEPOINT import_row")
            result["errors"].append({"row": line, "message": str(exc) if isinstance(exc, ValueError) else "database integrity constraint failed"})
        for message in warnings:
            result["warnings"].append({"row": line, "message": message})
    return result
