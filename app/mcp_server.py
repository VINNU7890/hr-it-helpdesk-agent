"""Real MCP Server exposing PostgreSQL (or mirrored SQLite) HR/IT employee tools.

Run directly over stdio:
    python -m app.mcp_server

Security guarantees:
- Strictly parameterized SQL queries only (no raw SQL execution tool).
- Never exposes `annual_salary` or `ssn_last4` columns in any tool output.
- PII-redacts ticket subject/description before inserting into `tickets`.
- Never writes logs to stdout (stdio transport reserves stdout for JSON-RPC).
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

# Support both mcp 2.x (MCPServer) and mcp 1.x (FastMCP)
try:
    from mcp.server.mcpserver import MCPServer as _BaseMCPServer
except ImportError:  # pragma: no cover
    from mcp.server.fastmcp import FastMCP as _BaseMCPServer  # type: ignore[no-redef]

from app.config import get_settings
from app.guardrails import redact_pii

settings = get_settings()

mcp = _BaseMCPServer(
    name="acme-hr-it-postgres",
    instructions=(
        "Read-only employee HR/IT lookup tools plus ticket creation backed by PostgreSQL "
        "(or mirrored SQLite for local dev). Never discloses salaries or SSNs."
    ),
)


# ---------------------------------------------------------------------------
# Database Layer (PostgreSQL primary, SQLite mirror for zero-setup local dev)
# ---------------------------------------------------------------------------
SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS employees (
    employee_id     TEXT PRIMARY KEY,
    full_name       TEXT NOT NULL,
    email           TEXT UNIQUE NOT NULL,
    phone           TEXT,
    ssn_last4       TEXT,
    department      TEXT NOT NULL,
    role_title      TEXT NOT NULL,
    manager_id      TEXT,
    office_location TEXT NOT NULL,
    work_mode       TEXT NOT NULL,
    hire_date       TEXT NOT NULL,
    annual_salary   INTEGER NOT NULL,
    status          TEXT NOT NULL DEFAULT 'active'
);

CREATE TABLE IF NOT EXISTS leave_balances (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id     TEXT NOT NULL,
    leave_year      INTEGER NOT NULL,
    annual_total    INTEGER NOT NULL,
    annual_used     INTEGER NOT NULL,
    sick_total      INTEGER NOT NULL,
    sick_used       INTEGER NOT NULL,
    personal_total  INTEGER NOT NULL,
    personal_used   INTEGER NOT NULL,
    carry_over      INTEGER NOT NULL DEFAULT 0,
    updated_at      TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (employee_id, leave_year)
);

CREATE TABLE IF NOT EXISTS assets (
    asset_id        TEXT PRIMARY KEY,
    employee_id     TEXT,
    asset_type      TEXT NOT NULL,
    model           TEXT NOT NULL,
    serial_number   TEXT UNIQUE NOT NULL,
    assigned_date   TEXT NOT NULL,
    warranty_expiry TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'assigned'
);

CREATE TABLE IF NOT EXISTS tickets (
    ticket_id       TEXT PRIMARY KEY,
    employee_id     TEXT NOT NULL,
    category        TEXT NOT NULL,
    priority        TEXT NOT NULL DEFAULT 'medium',
    subject         TEXT NOT NULL,
    description     TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'open',
    created_at      TEXT DEFAULT CURRENT_TIMESTAMP
);
"""

SQLITE_SEED_EMPLOYEES = [
    ("E101", "Aarav Mehta", "aarav.mehta@acmecorp.example", "+1-415-555-0101", "4821", "Engineering", "Engineering Manager", None, "San Francisco", "hybrid", "2021-03-15", 165000, "active"),
    ("E102", "Priya Sharma", "priya.sharma@acmecorp.example", "+1-415-555-0102", "7394", "Engineering", "Senior Software Engineer", "E101", "Bengaluru", "hybrid", "2022-07-01", 142000, "active"),
    ("E103", "Daniel Brooks", "daniel.brooks@acmecorp.example", "+1-212-555-0103", "1956", "Product", "Product Manager", "E106", "New York", "remote", "2023-01-10", 135000, "active"),
    ("E104", "Sofia Martinez", "sofia.martinez@acmecorp.example", "+1-512-555-0104", "6042", "People Ops", "HR Business Partner", "E106", "Austin", "hybrid", "2020-11-02", 112000, "active"),
    ("E105", "Liam O'Connor", "liam.oconnor@acmecorp.example", "+1-206-555-0105", "8813", "IT Security", "Senior IT Specialist", "E101", "Seattle", "onsite", "2022-02-20", 124000, "active"),
    ("E106", "Maya Lin", "maya.lin@acmecorp.example", "+1-415-555-0106", "3370", "Operations", "VP of Operations", None, "San Francisco", "hybrid", "2019-06-12", 210000, "active"),
    ("E107", "Noah Patel", "noah.patel@acmecorp.example", "+1-312-555-0107", "5529", "Finance", "Financial Analyst", "E106", "Chicago", "remote", "2024-04-08", 96000, "active"),
    ("E108", "Elena Rossi", "elena.rossi@acmecorp.example", "+1-617-555-0108", "2147", "Design", "Lead Product Designer", "E103", "Boston", "hybrid", "2021-09-27", 130000, "on_leave"),
]

SQLITE_SEED_LEAVE = [
    ("E101", 2026, 22, 10, 12, 2, 4, 1, 3),
    ("E102", 2026, 20, 6, 12, 3, 4, 1, 2),
    ("E103", 2026, 20, 9, 12, 1, 4, 2, 0),
    ("E104", 2026, 22, 5, 12, 4, 4, 0, 4),
    ("E105", 2026, 20, 14, 12, 0, 4, 1, 1),
    ("E106", 2026, 25, 8, 12, 1, 5, 2, 5),
    ("E107", 2026, 18, 4, 12, 2, 4, 1, 0),
    ("E108", 2026, 20, 15, 12, 6, 4, 3, 2),
]

SQLITE_SEED_ASSETS = [
    ("AST-2001", "E101", "Laptop", 'MacBook Pro 16" M3 Pro', "C02X9101MP16", "2024-01-15", "2027-01-15", "assigned"),
    ("AST-2002", "E102", "Laptop", 'MacBook Pro 14" M3 Pro', "C02X9102MP14", "2024-06-10", "2027-06-10", "assigned"),
    ("AST-2003", "E102", "Monitor", 'Dell UltraSharp U2723QE 27"', "DLU27-88210", "2024-06-12", "2027-06-12", "assigned"),
    ("AST-2004", "E103", "Laptop", "ThinkPad X1 Carbon Gen 12", "PF4X9103TP12", "2024-02-20", "2027-02-20", "assigned"),
    ("AST-2005", "E104", "Laptop", 'MacBook Air 15" M3', "C02X9104MA15", "2024-03-05", "2027-03-05", "assigned"),
    ("AST-2006", "E105", "Laptop", "ThinkPad P16s Gen 3", "PF4X9105TP16", "2024-05-01", "2027-05-01", "assigned"),
    ("AST-2007", "E105", "YubiKey", "YubiKey 5C NFC", "YK5C-774102", "2024-05-01", "2029-05-01", "assigned"),
    ("AST-2008", "E107", "Laptop", "Dell Latitude 7450", "DLL74-90432", "2024-04-08", "2027-04-08", "assigned"),
    ("AST-2009", "E108", "Laptop", 'MacBook Pro 14" M3 Max', "C02X9108MP14", "2024-08-19", "2027-08-19", "in_repair"),
]

SQLITE_SEED_TICKETS = [
    ("TKT-1001", "E102", "IT", "medium", "VPN disconnects every 30 minutes on macOS", "GlobalProtect drops connection after sleep mode on MacBook Pro 14.", "in_progress"),
    ("TKT-1002", "E103", "HR", "low", "Parental leave policy clarification", "Requesting confirmation of paid weeks for non-birthing parents.", "resolved"),
    ("TKT-1003", "E108", "IT", "high", "Trackpad unresponsive on AST-2009", "Device sent to depot repair; loaner laptop requested.", "open"),
    ("TKT-1004", "E107", "IT", "medium", "Request Excel Power Query license", "Need add-in enabled for Q4 variance forecasting.", "open"),
]


def _get_database_url() -> str:
    return os.getenv("DATABASE_URL", settings.database_url)


def _sqlite_path(db_url: str) -> Path:
    if db_url.startswith("sqlite:///"):
        return Path(db_url[len("sqlite:///"):])
    return settings.root_dir / "data" / "helpdesk.db"


def ensure_sqlite_initialized(db_url: str | None = None) -> Path:
    url = db_url or _get_database_url()
    path = _sqlite_path(url)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.executescript(SQLITE_SCHEMA)
        conn.executemany(
            "INSERT OR IGNORE INTO employees VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            SQLITE_SEED_EMPLOYEES,
        )
        conn.executemany(
            """INSERT OR IGNORE INTO leave_balances
               (employee_id, leave_year, annual_total, annual_used, sick_total, sick_used, personal_total, personal_used, carry_over)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            SQLITE_SEED_LEAVE,
        )
        conn.executemany(
            "INSERT OR IGNORE INTO assets VALUES (?,?,?,?,?,?,?,?)",
            SQLITE_SEED_ASSETS,
        )
        conn.executemany(
            """INSERT OR IGNORE INTO tickets
               (ticket_id, employee_id, category, priority, subject, description, status)
               VALUES (?,?,?,?,?,?,?)""",
            SQLITE_SEED_TICKETS,
        )
        conn.commit()
    finally:
        conn.close()
    return path


def _is_postgres(db_url: str) -> bool:
    return db_url.startswith(("postgres://", "postgresql://"))


def db_backend_name() -> str:
    return "postgresql" if _is_postgres(_get_database_url()) else "sqlite-mirror"


@contextmanager
def _db_cursor() -> Iterator[tuple[Any, str]]:
    """Yield (cursor, placeholder) for either PostgreSQL or SQLite mirror."""
    db_url = _get_database_url()
    if _is_postgres(db_url):
        import psycopg
        from psycopg.rows import dict_row

        with psycopg.connect(db_url, row_factory=dict_row) as conn:
            with conn.cursor() as cur:
                yield cur, "%s"
            conn.commit()
    else:
        path = ensure_sqlite_initialized(db_url)
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        try:
            cur = conn.cursor()
            yield cur, "?"
            conn.commit()
        finally:
            conn.close()


def _row_to_dict(row: Any) -> dict[str, Any]:
    if row is None:
        return {}
    return {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in dict(row).items()}


# ---------------------------------------------------------------------------
# Pure Python Query Functions (also reusable by REST endpoints / diagnostics)
# ---------------------------------------------------------------------------
def query_employee_profile(employee_id: str) -> dict[str, Any]:
    eid = employee_id.strip().upper()
    with _db_cursor() as (cur, ph):
        cur.execute(
            f"""SELECT employee_id, full_name, department, role_title, manager_id,
                       office_location, work_mode, hire_date, status
                FROM employees WHERE employee_id = {ph}""",
            (eid,),
        )
        row = cur.fetchone()
    if not row:
        return {"found": False, "employee_id": eid, "error": f"Employee {eid} not found.", "backend": db_backend_name()}
    data = _row_to_dict(row)
    data["found"] = True
    data["backend"] = db_backend_name()
    return data


def query_leave_balance(employee_id: str, leave_year: int = 2026) -> dict[str, Any]:
    eid = employee_id.strip().upper()
    with _db_cursor() as (cur, ph):
        cur.execute(
            f"""SELECT e.employee_id, e.full_name, e.department, e.status,
                       l.leave_year, l.annual_total, l.annual_used, l.carry_over,
                       l.sick_total, l.sick_used, l.personal_total, l.personal_used
                FROM employees e
                JOIN leave_balances l ON e.employee_id = l.employee_id
                WHERE e.employee_id = {ph} AND l.leave_year = {ph}""",
            (eid, int(leave_year)),
        )
        row = cur.fetchone()
    if not row:
        return {
            "found": False,
            "employee_id": eid,
            "leave_year": leave_year,
            "error": f"No {leave_year} leave balance record found for employee {eid}.",
            "backend": db_backend_name(),
        }
    d = _row_to_dict(row)
    annual_rem_base = int(d["annual_total"]) - int(d["annual_used"])
    carry_over = int(d["carry_over"])
    annual_rem_total = annual_rem_base + carry_over
    sick_rem = int(d["sick_total"]) - int(d["sick_used"])
    personal_rem = int(d["personal_total"]) - int(d["personal_used"])
    return {
        "found": True,
        "employee_id": d["employee_id"],
        "full_name": d["full_name"],
        "department": d["department"],
        "status": d["status"],
        "leave_year": d["leave_year"],
        "annual_total": int(d["annual_total"]),
        "annual_used": int(d["annual_used"]),
        "carry_over": carry_over,
        "annual_remaining_current_year": annual_rem_base,
        "annual_remaining_total": annual_rem_total,
        "sick_total": int(d["sick_total"]),
        "sick_used": int(d["sick_used"]),
        "sick_remaining": sick_rem,
        "personal_total": int(d["personal_total"]),
        "personal_used": int(d["personal_used"]),
        "personal_remaining": personal_rem,
        "total_remaining_all_types": annual_rem_total + sick_rem + personal_rem,
        "backend": db_backend_name(),
    }


def query_employee_assets(employee_id: str) -> dict[str, Any]:
    eid = employee_id.strip().upper()
    with _db_cursor() as (cur, ph):
        cur.execute(
            f"SELECT employee_id, full_name FROM employees WHERE employee_id = {ph}",
            (eid,),
        )
        emp = cur.fetchone()
        if not emp:
            return {"found": False, "employee_id": eid, "error": f"Employee {eid} not found.", "backend": db_backend_name()}
        cur.execute(
            f"""SELECT asset_id, asset_type, model, serial_number, assigned_date, warranty_expiry, status
                FROM assets WHERE employee_id = {ph} ORDER BY asset_id""",
            (eid,),
        )
        rows = [_row_to_dict(r) for r in cur.fetchall()]
    return {
        "found": True,
        "employee_id": eid,
        "full_name": emp["full_name"],
        "assets": rows,
        "count": len(rows),
        "backend": db_backend_name(),
    }


def query_employee_tickets(employee_id: str) -> dict[str, Any]:
    eid = employee_id.strip().upper()
    with _db_cursor() as (cur, ph):
        cur.execute(
            f"""SELECT ticket_id, employee_id, category, priority, subject, description, status, created_at
                FROM tickets WHERE employee_id = {ph} ORDER BY ticket_id DESC""",
            (eid,),
        )
        rows = [_row_to_dict(r) for r in cur.fetchall()]
    return {
        "employee_id": eid,
        "tickets": rows,
        "count": len(rows),
        "backend": db_backend_name(),
    }


def query_all_tickets(limit: int = 50) -> list[dict[str, Any]]:
    with _db_cursor() as (cur, ph):
        cur.execute(
            f"""SELECT ticket_id, employee_id, category, priority, subject, description, status, created_at
                FROM tickets ORDER BY ticket_id DESC LIMIT {ph}""",
            (int(limit),),
        )
        return [_row_to_dict(r) for r in cur.fetchall()]


def insert_ticket(
    employee_id: str,
    category: str,
    subject: str,
    description: str,
    priority: str = "medium",
) -> dict[str, Any]:
    eid = employee_id.strip().upper()
    cat = category.strip().upper()
    prio = priority.strip().lower()
    if cat not in {"HR", "IT"}:
        cat = "IT"
    if prio not in {"low", "medium", "high", "critical"}:
        prio = "medium"

    clean_subject, _ = redact_pii(subject.strip()[:180])
    clean_desc, _ = redact_pii(description.strip()[:1000])

    with _db_cursor() as (cur, ph):
        cur.execute(f"SELECT employee_id, full_name FROM employees WHERE employee_id = {ph}", (eid,))
        emp = cur.fetchone()
        if not emp:
            return {"created": False, "error": f"Employee {eid} not found.", "backend": db_backend_name()}

        cur.execute("SELECT ticket_id FROM tickets")
        existing = [r["ticket_id"] for r in cur.fetchall()]
        max_num = 1000
        for tid in existing:
            parts = str(tid).split("-")
            if len(parts) == 2 and parts[1].isdigit():
                max_num = max(max_num, int(parts[1]))
        new_id = f"TKT-{max_num + 1}"
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

        cur.execute(
            f"""INSERT INTO tickets (ticket_id, employee_id, category, priority, subject, description, status, created_at)
                VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})""",
            (new_id, eid, cat, prio, clean_subject, clean_desc, "open", now_iso),
        )

    return {
        "created": True,
        "ticket_id": new_id,
        "employee_id": eid,
        "full_name": emp["full_name"],
        "category": cat,
        "priority": prio,
        "subject": clean_subject,
        "description": clean_desc,
        "status": "open",
        "created_at": now_iso,
        "backend": db_backend_name(),
    }


def query_departments() -> dict[str, Any]:
    with _db_cursor() as (cur, _ph):
        cur.execute(
            """SELECT department, COUNT(*) AS employee_count
               FROM employees GROUP BY department ORDER BY department"""
        )
        rows = [_row_to_dict(r) for r in cur.fetchall()]
    return {"departments": rows, "total_employees": sum(int(r["employee_count"]) for r in rows), "backend": db_backend_name()}


# ---------------------------------------------------------------------------
# Registered MCP Tools
# ---------------------------------------------------------------------------
@mcp.tool()
def get_employee_profile(employee_id: str) -> str:
    """Look up non-sensitive employee directory details (no salary, no SSN)."""
    return json.dumps(query_employee_profile(employee_id), indent=2)


@mcp.tool()
def get_leave_balance(employee_id: str, leave_year: int = 2026) -> str:
    """Get remaining annual, carry-over, sick, and personal leave days for an employee."""
    return json.dumps(query_leave_balance(employee_id, leave_year), indent=2)


@mcp.tool()
def get_employee_assets(employee_id: str) -> str:
    """List hardware assets (laptop, monitor, YubiKey) assigned to an employee."""
    return json.dumps(query_employee_assets(employee_id), indent=2)


@mcp.tool()
def list_employee_tickets(employee_id: str) -> str:
    """List existing HR/IT helpdesk tickets filed for an employee."""
    return json.dumps(query_employee_tickets(employee_id), indent=2)


@mcp.tool()
def create_ticket(
    employee_id: str,
    category: str,
    subject: str,
    description: str,
    priority: str = "medium",
) -> str:
    """Create a new HR or IT helpdesk ticket (bonus tool). Redacts PII before storing."""
    return json.dumps(insert_ticket(employee_id, category, subject, description, priority), indent=2)


@mcp.tool()
def list_departments() -> str:
    """Return aggregate headcount per department."""
    return json.dumps(query_departments(), indent=2)


if __name__ == "__main__":
    # Never print to stdout when serving MCP over stdio!
    sys.stderr.write(f"[mcp_server] Starting acme-hr-it-postgres over stdio (backend={db_backend_name()})\n")
    sys.stderr.flush()
    mcp.run(transport="stdio")
