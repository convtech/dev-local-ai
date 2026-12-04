"""นัดจากสายเข้า แยกจากตาราง calls ของสายออก — ลบทั้งตารางได้โดยไม่แตะ leads/calls"""
import sqlite3
from dataclasses import dataclass
from datetime import date

_TICKETS = """
CREATE TABLE IF NOT EXISTS inbound_tickets (
    id            INTEGER PRIMARY KEY,
    call_id       TEXT NOT NULL UNIQUE,
    phone         TEXT NOT NULL DEFAULT '',
    name          TEXT NOT NULL DEFAULT '',
    branch_label  TEXT NOT NULL DEFAULT '',
    package_label TEXT NOT NULL DEFAULT '',
    need          TEXT NOT NULL DEFAULT '',
    summary       TEXT NOT NULL DEFAULT '',
    transcript    TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now'))
);
"""

_DDL = """
CREATE TABLE IF NOT EXISTS inbound_visits (
    id          INTEGER PRIMARY KEY,
    phone       TEXT NOT NULL,
    call_id     TEXT NOT NULL UNIQUE,
    branch_id   TEXT NOT NULL,
    package_id  TEXT NOT NULL DEFAULT '',
    visit_date  TEXT NOT NULL,
    visit_time  TEXT NOT NULL,
    summary     TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now'))
);
"""


@dataclass(frozen=True)
class Visit:
    phone: str
    call_id: str
    branch_id: str
    package_id: str
    visit_date: str
    visit_time: str
    summary: str


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(_DDL)
    conn.executescript(_TICKETS)
    conn.commit()


def drop_schema(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS inbound_tickets")
    conn.execute("DROP TABLE IF EXISTS inbound_visits")
    conn.commit()


def save_visit(conn: sqlite3.Connection, visit: Visit) -> None:
    conn.execute(
        """INSERT INTO inbound_visits
           (phone, call_id, branch_id, package_id, visit_date, visit_time, summary)
           VALUES (?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(call_id) DO UPDATE SET
             phone=excluded.phone, branch_id=excluded.branch_id, package_id=excluded.package_id,
             visit_date=excluded.visit_date, visit_time=excluded.visit_time, summary=excluded.summary""",
        (visit.phone, visit.call_id, visit.branch_id, visit.package_id,
         visit.visit_date, visit.visit_time, visit.summary),
    )
    conn.commit()


def latest_visit(conn: sqlite3.Connection, phone: str) -> Visit | None:
    row = conn.execute(
        """SELECT phone, call_id, branch_id, package_id, visit_date, visit_time, summary
           FROM inbound_visits WHERE phone = ? ORDER BY id DESC LIMIT 1""",
        (phone,),
    ).fetchone()
    if row is None:
        return None
    return Visit(*tuple(row))


def upcoming_visit(conn: sqlite3.Connection, phone: str, today: date) -> Visit | None:
    """นัดล่าสุดที่ยังไม่ถึงวัน — นัดที่ผ่านไปแล้วห้ามอ่านทวนให้ผู้โทรเหมือนเป็นนัดที่จะมาถึง"""
    row = conn.execute(
        """SELECT phone, call_id, branch_id, package_id, visit_date, visit_time, summary
           FROM inbound_visits WHERE phone = ? AND visit_date >= ? ORDER BY id DESC LIMIT 1""",
        (phone, today.isoformat()),
    ).fetchone()
    if row is None:
        return None
    return Visit(*tuple(row))


def is_upcoming(visit: Visit | None, today: date) -> bool:
    if visit is None:
        return False
    try:
        return date.fromisoformat(visit.visit_date) >= today
    except ValueError:
        return False


@dataclass(frozen=True)
class Ticket:
    id: int
    call_id: str
    phone: str
    name: str
    branch_label: str
    package_label: str
    need: str
    summary: str
    transcript: str


def _ticket(row: sqlite3.Row) -> Ticket:
    return Ticket(
        int(row["id"]), row["call_id"], row["phone"], row["name"], row["branch_label"],
        row["package_label"], row["need"], row["summary"], row["transcript"],
    )


def save_ticket(conn: sqlite3.Connection, ticket: Ticket) -> int:
    """หนึ่งสายหนึ่งตั๋ว อัปเดตข้อความทั้งสายได้เมื่อวางสาย"""
    conn.execute(
        """INSERT INTO inbound_tickets
           (call_id, phone, name, branch_label, package_label, need, summary, transcript)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(call_id) DO UPDATE SET
             phone=excluded.phone, name=excluded.name, branch_label=excluded.branch_label,
             package_label=excluded.package_label, need=excluded.need,
             summary=excluded.summary, transcript=excluded.transcript""",
        (ticket.call_id, ticket.phone, ticket.name, ticket.branch_label, ticket.package_label,
         ticket.need, ticket.summary, ticket.transcript),
    )
    conn.commit()
    row = conn.execute(
        "SELECT id FROM inbound_tickets WHERE call_id = ?", (ticket.call_id,),
    ).fetchone()
    return int(row["id"])


def get_ticket(conn: sqlite3.Connection, ticket_id: int) -> Ticket | None:
    row = conn.execute(
        """SELECT id, call_id, phone, name, branch_label, package_label, need, summary, transcript
           FROM inbound_tickets WHERE id = ?""",
        (ticket_id,),
    ).fetchone()
    if row is None:
        return None
    return _ticket(row)


def list_tickets(conn: sqlite3.Connection, limit: int = 50) -> list[Ticket]:
    rows = conn.execute(
        """SELECT id, call_id, phone, name, branch_label, package_label, need, summary, transcript
           FROM inbound_tickets ORDER BY id DESC LIMIT ?""",
        (limit,),
    ).fetchall()
    return [_ticket(row) for row in rows]


def exerp_preview(name: str, visit: Visit) -> dict:
    """ก้อนที่จะส่ง Exerp เมื่อมี API — ฟังก์ชันนี้ไม่เปิดเครือข่าย"""
    return {
        "name": name,
        "phone": visit.phone,
        "club": visit.branch_id,
        "package": visit.package_id,
        "date": visit.visit_date,
        "time": visit.visit_time,
    }