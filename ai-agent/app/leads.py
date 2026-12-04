"""ข้อมูลลูกค้าที่ต้องโทร (เบอร์ → ชื่อ) และผลการโทรแต่ละสาย — เก็บใน SQLite (config.DB_PATH)

leads  : 1 แถวต่อ 1 เบอร์ — ใช้ตอนโทรเพื่อรู้ว่าเบอร์นี้ชื่ออะไร (เบอร์ไทยถูกแปลงเป็นรูปแบบ 0xxxxxxxxx ก่อนเก็บ/ค้นเสมอ
         เบอร์ภายใน เช่น 1500 ใช้ตามเดิม)
calls  : 1 แถวต่อ 1 สาย (call_id = uniqueid ของ Asterisk) — ผลการโทร + ข้อมูลที่ได้ (บางช่องว่างได้ถ้าคุยไม่จบ)
appointments : view ของสายที่ลูกค้ายืนยันนัดแล้ว (result = confirmed)
"""
import csv
import logging
import os
import re
import sqlite3
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import config

log = logging.getLogger("leads")

RESULT_CONFIRMED = "confirmed"  # ลูกค้ายืนยันนัด
RESULT_DECLINED = "declined"  # ลูกค้าไม่สนใจ/ไม่สะดวก
RESULT_CALLBACK = "callback"  # คุยไม่จบ (ไม่ได้ยินเสียง ตอบนอกตัวเลือก ไม่ยืนยัน วางสาย ระบบขัดข้อง) → เจ้าหน้าที่โทรกลับ
# สถานะของลูกค้าหลังโทรครั้งล่าสุด (pending = ยังไม่เคยโทร)
LEAD_STATUS = {RESULT_CONFIRMED: "appointed", RESULT_DECLINED: "declined", RESULT_CALLBACK: "callback"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS leads (
    id           INTEGER PRIMARY KEY,
    phone        TEXT NOT NULL UNIQUE,
    name         TEXT NOT NULL,
    spoken_name  TEXT NOT NULL DEFAULT '',
    status       TEXT NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending', 'appointed', 'declined', 'callback')),
    call_count   INTEGER NOT NULL DEFAULT 0,
    last_call_at TEXT,
    created_at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS calls (
    id         INTEGER PRIMARY KEY,
    call_id    TEXT NOT NULL UNIQUE,
    lead_id    INTEGER REFERENCES leads(id),
    phone      TEXT NOT NULL,
    started_at TEXT NOT NULL,
    result     TEXT NOT NULL CHECK (result IN ('confirmed', 'declined', 'callback')),
    reason     TEXT NOT NULL DEFAULT '',
    interest   TEXT,
    branch     TEXT,
    visit_date TEXT,
    period     TEXT
);
CREATE INDEX IF NOT EXISTS calls_lead_id ON calls(lead_id);
CREATE VIEW IF NOT EXISTS appointments AS
    SELECT c.id, c.call_id, l.name, c.phone, c.interest, c.branch, c.visit_date, c.period, c.started_at
    FROM calls c LEFT JOIN leads l ON l.id = c.lead_id
    WHERE c.result = 'confirmed';
"""


@dataclass
class Lead:
    id: int
    phone: str
    name: str
    spoken_name: str

    def call_name(self) -> str:
        """ชื่อที่ AI เรียกในสาย: ใช้ spoken_name (ถ้ามี — ไว้แก้การออกเสียงของ TTS) ไม่งั้น name และเติม "คุณ" นำหน้า"""
        base = self.spoken_name or self.name
        return base if base.startswith("คุณ") else f"คุณ{base}"


# อักขระที่ชื่อลูกค้าจาก dialer มีได้ (ตัวอักษร เครื่องหมายสระ/วรรณยุกต์ เว้นวรรค จุด ขีด อะพอสโทรฟี) นอกนั้นตัดทิ้ง
_NAME_EXTRA = frozenset(" .-'")
# ตัวอักษรที่ใช้ฉีดคำสั่ง/แม่แบบ: เจอตัวใดตัวหนึ่ง ถือว่าค่าไม่ใช่ชื่อ ทิ้งทั้งค่า (ไม่พยายามกรองส่วนที่เหลือ)
_NAME_REJECT = frozenset("<>{}[]$`|;\\")


def clean_caller_name(raw: str | None) -> str:
    """ชื่อที่ dialer ส่งมากับสาย (AI_NAME) ค่าจากภายนอกที่จะถูกพูดและใส่ในตั๋ว: คืนชื่อที่ปลอดภัย หรือ "" ถ้าใช้ไม่ได้"""
    text = unicodedata.normalize("NFC", raw or "")
    if any(ch in _NAME_REJECT for ch in text):
        return ""
    kept = []
    for ch in text:
        category = unicodedata.category(ch)
        if category[0] in ("L", "M") or ch in _NAME_EXTRA or ch.isspace():
            kept.append(ch)
    cleaned = " ".join("".join(kept).split())
    cleaned = cleaned[: max(1, config.CALLER_NAME_MAX_CHARS)].rstrip(" ")
    return cleaned if any(unicodedata.category(ch)[0] == "L" for ch in cleaned) else ""


def with_honorific(name: str) -> str:
    """เติม "คุณ" นำหน้าถ้ายังไม่มี (เหมือน Lead.call_name)"""
    return name if name.startswith("คุณ") else f"คุณ{name}"


def now_iso() -> str:
    return datetime.now(config.TZ).isoformat(timespec="seconds")


def normalize_phone(raw: str) -> str:
    """เหลือเฉพาะตัวเลข และแปลงรหัสประเทศไทยเป็น 0 นำหน้า: "+66 81-234-5678" / "0066812345678" → "0812345678"
    เบอร์ที่ไม่ใช่รูปแบบไทยคืนเฉพาะตัวเลขตามเดิม (ตรวจความถูกต้องด้วย is_valid_phone)"""
    digits = re.sub(r"\D", "", raw or "")
    if digits.startswith("00"):
        digits = digits[2:]
    if digits.startswith("66") and len(digits) in (11, 12):
        digits = "0" + digits[2:]
    return digits


PHONE_MIN_DIGITS = 3  # เบอร์ภายใน (extension) เช่น 1500 — ใช้ทดสอบกับ softphone ที่ลงทะเบียนในตู้
PHONE_MAX_DIGITS = 15  # E.164


def is_valid_phone(phone: str) -> bool:
    """ตัวเลขล้วน ยาว 3-15 หลัก — รับทั้งเบอร์ไทย (0812345678) และเบอร์ภายใน (1500) ไม่ตรวจว่าเป็นเบอร์ที่มีจริงหรือไม่"""
    return phone.isdigit() and PHONE_MIN_DIGITS <= len(phone) <= PHONE_MAX_DIGITS


@contextmanager
def _tx():
    """เปิดฐานข้อมูล (สร้างตาราง/ไฟล์ถ้ายังไม่มี) — commit เมื่อสำเร็จ rollback เมื่อพลาด แล้วปิดเสมอ"""
    path = Path(config.DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    conn = sqlite3.connect(path)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(SCHEMA)
        if new:
            os.chmod(path, 0o600)  # มีชื่อ/เบอร์ลูกค้า — เปิดอ่านได้เฉพาะเจ้าของ
        with conn:
            yield conn
    finally:
        conn.close()


def _lead(row: sqlite3.Row | None) -> Lead | None:
    return Lead(row["id"], row["phone"], row["name"], row["spoken_name"]) if row else None


def find_lead(phone: str) -> Lead | None:
    with _tx() as conn:
        return _lead(conn.execute("SELECT * FROM leads WHERE phone = ?", (normalize_phone(phone),)).fetchone())


def upsert_lead(phone: str, name: str, spoken_name: str = "") -> Lead:
    p, n = normalize_phone(phone), (name or "").strip()
    if not is_valid_phone(p):
        raise ValueError(f"เบอร์ไม่ถูกต้อง: {phone!r}")
    if not n:
        raise ValueError(f"ไม่มีชื่อ (เบอร์ {p})")
    with _tx() as conn:
        conn.execute(
            "INSERT INTO leads (phone, name, spoken_name, created_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(phone) DO UPDATE SET name = excluded.name, spoken_name = excluded.spoken_name",
            (p, n, (spoken_name or "").strip(), now_iso()),
        )
        return _lead(conn.execute("SELECT * FROM leads WHERE phone = ?", (p,)).fetchone())


def import_csv(path: Path) -> tuple[int, list[str]]:
    """นำเข้ารายชื่อจากไฟล์ CSV (UTF-8) คอลัมน์ phone, name และ spoken_name (ไม่บังคับ)
    เบอร์ซ้ำ = อัปเดตชื่อ — คืน (จำนวนที่นำเข้า, ข้อความของแถวที่ข้าม)"""
    imported, errors = 0, []
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        missing = {"phone", "name"} - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"ไฟล์ต้องมีคอลัมน์ phone, name (ขาด: {', '.join(sorted(missing))})")
        for line, row in enumerate(reader, start=2):
            try:
                upsert_lead(row.get("phone", ""), row.get("name", ""), row.get("spoken_name", ""))
                imported += 1
            except ValueError as e:
                errors.append(f"แถว {line}: {e}")
    return imported, errors


def save_call(call_id: str, phone: str, started_at: str, result: str, reason: str = "", *,
              interest: str | None = None, branch: str | None = None,
              visit_date: str | None = None, period: str | None = None) -> bool:
    """บันทึกผลสาย + อัปเดตสถานะลูกค้า — call_id ซ้ำ (บันทึกไปแล้ว) คืน False ไม่นับซ้ำ"""
    p = normalize_phone(phone) or (phone or "")
    with _tx() as conn:
        row = conn.execute("SELECT id FROM leads WHERE phone = ?", (p,)).fetchone()
        lead_id = row["id"] if row else None
        cur = conn.execute(
            "INSERT INTO calls (call_id, lead_id, phone, started_at, result, reason, interest, branch, visit_date, period) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(call_id) DO NOTHING",
            (call_id, lead_id, p, started_at, result, reason, interest, branch, visit_date, period),
        )
        if cur.rowcount == 0:
            return False
        if lead_id is not None:
            conn.execute("UPDATE leads SET status = ?, call_count = call_count + 1, last_call_at = ? WHERE id = ?",
                         (LEAD_STATUS[result], now_iso(), lead_id))
    log.info("[%s] บันทึกผลสาย %s (%s) ลูกค้า=%s", call_id, result, reason, "พบ" if lead_id else "ไม่พบในรายชื่อ")
    return True


def list_leads() -> list[sqlite3.Row]:
    with _tx() as conn:
        return conn.execute("SELECT * FROM leads ORDER BY id").fetchall()


def list_appointments() -> list[sqlite3.Row]:
    with _tx() as conn:
        return conn.execute("SELECT * FROM appointments ORDER BY id").fetchall()


def list_callbacks() -> list[sqlite3.Row]:
    """สายที่คุยไม่จบ รอเจ้าหน้าที่โทรกลับ (เฉพาะสายล่าสุดของลูกค้าแต่ละคน และลูกค้ายังมีสถานะ callback)"""
    with _tx() as conn:
        return conn.execute(
            "SELECT l.name, c.phone, c.reason, c.interest, c.branch, c.visit_date, c.period, c.started_at "
            "FROM calls c JOIN leads l ON l.id = c.lead_id "
            "WHERE l.status = 'callback' AND c.id = (SELECT MAX(id) FROM calls WHERE lead_id = l.id) "
            "ORDER BY c.id"
        ).fetchall()
