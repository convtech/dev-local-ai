"""คิวโทรออก Scenario 2 — รับ Web Lead ด้วยฟังก์ชัน ไม่เปิดเว็บฟอร์ม

ตัวสั่งโทรฉีดจากข้างนอก เทสต์จึงไม่แตะ Asterisk
ไม่รับสายและสายไม่ว่างเกิดที่นี่ ก่อนเข้าบทสนทนา
"""
from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

import config
import leads
import qcrm_client
import script_data

log = logging.getLogger("outbound_queue")

NO_ANSWER = "no_answer"
BUSY = "busy"
ANSWERED = "answered"
CALLBACK = "callback"

_PRE_AGI = frozenset({NO_ANSWER, BUSY})
_RETRY = frozenset({NO_ANSWER, BUSY, CALLBACK})

_DDL = """
CREATE TABLE IF NOT EXISTS outbound_queue (
    id          INTEGER PRIMARY KEY,
    phone       TEXT NOT NULL,
    name        TEXT NOT NULL,
    source      TEXT NOT NULL DEFAULT 'web',
    status      TEXT NOT NULL DEFAULT 'lead',
    attempts    INTEGER NOT NULL DEFAULT 0,
    last_result TEXT NOT NULL DEFAULT '',
    dialing     INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL
);
"""


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(_DDL)


def enqueue(name: str, phone: str, source: str = "web") -> int:
    """ใส่ชื่อกับเบอร์เข้าคิวสถานะ lead คืน id ของแถว"""
    cleaned = leads.normalize_phone(phone)
    if not leads.is_valid_phone(cleaned) or not (name or "").strip():
        raise ValueError("ชื่อหรือเบอร์ไม่ถูกต้อง")
    with leads._tx() as conn:
        ensure_schema(conn)
        cur = conn.execute(
            "INSERT INTO outbound_queue (phone, name, source, status, created_at) VALUES (?, ?, ?, 'lead', ?)",
            (cleaned, name.strip(), source or "web", leads.now_iso()),
        )
        row_id = int(cur.lastrowid)
    qcrm_client.schedule(qcrm_client.post(qcrm_client.TICKET_PATH, {
        "call_id": f"web-{row_id}",
        "direction": "out",
        "phone": cleaned,
        "name": name.strip(),
        "transcript": "",
        "summary": "เว็บลงทะเบียน รอโทรออก",
        "branch_label": "",
        "branch_key": "",
        "package_spoken": "",
        "need": "",
        "call_result": "",
        "lead_status": "lead",
        "proposed_appointment": None,
    }))
    return row_id


def _claim(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    active = conn.execute("SELECT COUNT(*) AS n FROM outbound_queue WHERE dialing = 1").fetchone()["n"]
    room = config.OUTBOUND_MAX_CONCURRENT - int(active)
    if room <= 0:
        return []
    rows = conn.execute(
        """SELECT id, phone, name, attempts FROM outbound_queue
           WHERE status = 'lead' AND dialing = 0 AND attempts < ?
           ORDER BY id LIMIT ?""",
        (config.OUTBOUND_MAX_ATTEMPTS, room),
    ).fetchall()
    if not rows:
        return []
    marks = ",".join("?" for _ in rows)
    conn.execute(
        f"UPDATE outbound_queue SET dialing = 1 WHERE id IN ({marks})",
        [row["id"] for row in rows],
    )
    return rows


def _finish(row_id: int, attempts: int, outcome: str) -> None:
    with leads._tx() as conn:
        ensure_schema(conn)
        if outcome in _PRE_AGI or outcome == CALLBACK:
            conn.execute(
                """UPDATE outbound_queue
                   SET dialing = 0, attempts = ?, last_result = ?, status = 'lead'
                   WHERE id = ?""",
                (attempts, outcome, row_id),
            )
            return
        conn.execute(
            """UPDATE outbound_queue
               SET dialing = 0, attempts = ?,
                   last_result = CASE
                       WHEN last_result IN ('callback', 'tour_confirmed', 'declined') THEN last_result
                       ELSE 'answered'
                   END,
                   status = CASE WHEN last_result = 'callback' THEN 'lead' ELSE 'contacted' END
               WHERE id = ?""",
            (attempts, row_id),
        )


def _release(row_id: int, attempts: int) -> None:
    with leads._tx() as conn:
        ensure_schema(conn)
        conn.execute(
            "UPDATE outbound_queue SET dialing = 0, attempts = ? WHERE id = ?",
            (attempts, row_id),
        )


def _ticket_for_miss(row_id: int, phone: str, name: str, attempts: int, outcome: str) -> None:
    qcrm_client.schedule(qcrm_client.post(qcrm_client.TICKET_PATH, {
        "call_id": f"dial-{row_id}-{attempts}",
        "direction": "out",
        "phone": phone,
        "name": name,
        "transcript": "",
        "summary": "โทรแล้วไม่ได้รับสาย" if outcome == NO_ANSWER else "สายไม่ว่าง",
        "branch_label": "",
        "branch_key": "",
        "package_spoken": "",
        "need": "",
        "call_result": outcome,
        "lead_status": "lead",
        "proposed_appointment": None,
    }))


def dispatch(dial) -> list[dict]:
    """หยิบคิวที่ยังโทรได้ แล้วเรียก dial(phone, name)

    dial คืน no_answer หรือ busy เมื่อยังไม่ถึงบทสนทนา
    คืนค่าอื่นเมื่อมีคนรับสาย บทสนทนาเป็นคนละชั้น
    """
    with leads._tx() as conn:
        ensure_schema(conn)
        claimed = [dict(row) for row in _claim(conn)]
    done = []
    for row in claimed:
        attempts = int(row["attempts"]) + 1
        try:
            outcome = dial(row["phone"], row["name"])
        except Exception:
            # ไม่ปลด dialing จะค้างกินโควตาสายพร้อมกันตลอดไป
            log.exception("คิว #%s เบอร์ %s สั่งโทรไม่สำเร็จ", row["id"], row["phone"])
            _release(row["id"], attempts)
            done.append({"id": row["id"], "phone": row["phone"], "result": "error", "attempts": attempts})
            continue
        _finish(row["id"], attempts, outcome if outcome in _PRE_AGI or outcome == CALLBACK else ANSWERED)
        if outcome in _PRE_AGI:
            _ticket_for_miss(row["id"], row["phone"], row["name"], attempts, outcome)
        done.append({"id": row["id"], "phone": row["phone"], "result": outcome, "attempts": attempts})
        log.info("คิว #%s เบอร์ %s ผล %s ครั้งที่ %s", row["id"], row["phone"], outcome, attempts)
    return done


def note_result(phone: str, result: str) -> None:
    """ผลจากบทสนทนาของเบอร์ที่อยู่ในคิว โทรกลับยังอยู่สถานะ lead"""
    cleaned = leads.normalize_phone(phone)
    if result == leads.RESULT_CALLBACK:
        status, last = "lead", CALLBACK
    elif result == leads.RESULT_DECLINED:
        status, last = "contacted", "declined"
    elif result == leads.RESULT_CONFIRMED:
        status, last = "contacted", "tour_confirmed"
    else:
        return
    if not Path(config.DB_PATH).exists():
        return
    with leads._tx() as conn:
        ensure_schema(conn)
        conn.execute(
            """UPDATE outbound_queue
               SET status = ?, last_result = ?
               WHERE id = (
                   SELECT id FROM outbound_queue WHERE phone = ? ORDER BY id DESC LIMIT 1
               )""",
            (status, last, cleaned),
        )


def retry_line(phone: str) -> str:
    """ประโยคทักเมื่อโทรซ้ำหลังไม่รับสายหรือหลังขอให้โทรกลับ สายแรกได้ข้อความว่าง"""
    if not Path(config.DB_PATH).exists():
        return ""
    cleaned = leads.normalize_phone(phone)
    with leads._tx() as conn:
        ensure_schema(conn)
        row = conn.execute(
            """SELECT last_result FROM outbound_queue
               WHERE phone = ? AND status = 'lead'
               ORDER BY id DESC LIMIT 1""",
            (cleaned,),
        ).fetchone()
    if row is None or row["last_result"] not in _RETRY:
        return ""
    key = "outbound_callback" if row["last_result"] == CALLBACK else "outbound_no_answer"
    return script_data.text(key)
