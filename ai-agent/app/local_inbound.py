"""สายเข้าแบบไม่ใช้โมเดลภาษา (BRAIN_MODE=local): สร้าง JSON เครื่องมือของเทิร์นด้วยการจับคำ
รูปแบบผลลัพธ์เหมือนที่โมเดลคืน (tool, say, branch_id, package_id, customer_name, visit_date, visit_time) จึงเข้า inbound_dialog.decide ตัวเดิมได้เลย
— ราคา ประโยคตอบ และการตรวจวันเวลายังมาจากไฟล์/โค้ดเดิม ที่นี่แค่ "เดา" เจตนาและดึงวันเวลาจากคำพูด · ไม่แน่ใจ = none (บอทถามซ้ำ)"""
import json
import re
from datetime import date, timedelta

import config
import inbound_dialog
import local_rules
import phonetic

_INBOUND = local_rules.KEYWORDS["inbound"]
_THAI_DIGITS = local_rules._THAI_DIGITS

_UNITS = ("หนึ่ง", "สอง", "สาม", "สี่", "ห้า", "หก", "เจ็ด", "แปด", "เก้า")
_NUM = {"นึง": 1, "สิบ": 10, "สิบเอ็ด": 11, "ยี่สิบ": 20, "ยี่สิบเอ็ด": 21}
_NUM.update({word: n for n, word in enumerate(_UNITS, 1)})
_NUM.update({"สิบ" + word: 10 + n for n, word in enumerate(_UNITS, 1) if n > 1})
_NUM.update({"ยี่สิบ" + word: 20 + n for n, word in enumerate(_UNITS, 1) if n > 1})
_NUM.update({"สามสิบ": 30, "สามสิบเอ็ด": 31})  # วันที่ 30/31 ของเดือน
_NUM_RE = "(?:" + "|".join(sorted(map(re.escape, _NUM), key=len, reverse=True)) + r"|\d{1,2})"

_WEEKDAYS = (("จันทร์", 0), ("อังคาร", 1), ("พุธ", 2), ("พฤหัส", 3), ("ศุกร์", 4), ("เสาร์", 5), ("อาทิตย์", 6))


def _num(token: str) -> int:
    return int(token) if token.isdigit() else _NUM[token]


def _compact(text: str) -> str:
    return "".join((text or "").translate(_THAI_DIGITS).split()).casefold()


def _hhmm(hour: int, minute: int = 0) -> str:
    return f"{hour:02d}:{minute:02d}" if 0 <= hour <= 23 and 0 <= minute <= 59 else ""


def _half(compact: str, end: int) -> int:
    return 30 if compact.startswith("ครึ่ง", end) else 0


def _time(compact: str) -> str:
    """เวลาที่พูด (HH:MM) หรือ "" · พูดแค่ช่วงของวัน (เช้า/เย็น) ไม่นับเป็นเวลา"""
    if m := re.search(r"(\d{1,2})[:.](\d{2})", compact):
        return _hhmm(int(m.group(1)), int(m.group(2)))
    if m := re.search(rf"({_NUM_RE})นาฬิกา", compact):
        return _hhmm(_num(m.group(1)), _half(compact, m.end()))
    if m := re.search(rf"บ่าย(?:โมง|({_NUM_RE})(?:โมง)?)", compact):
        hour = 13 if m.group(1) is None else 12 + _num(m.group(1))
        return _hhmm(hour, _half(compact, m.end()))
    if m := re.search(rf"({_NUM_RE})โมงเย็น", compact):
        return _hhmm(12 + _num(m.group(1)), _half(compact, m.end()))
    if m := re.search(rf"({_NUM_RE})โมงเช้า", compact):
        n = _num(m.group(1))
        return _hhmm(6 + n if n <= 5 else n, _half(compact, m.end()))
    if m := re.search(rf"({_NUM_RE})?ทุ่ม", compact):
        return _hhmm(18 + (_num(m.group(1)) if m.group(1) else 1), _half(compact, m.end()))
    if m := re.search(r"(?<!ก่อน)(?<!หลัง)เที่ยง(?!คืน)", compact):
        return _hhmm(12, _half(compact, m.end()))
    if m := re.search(rf"({_NUM_RE})โมง", compact):
        n = _num(m.group(1))
        return _hhmm(n if n >= 6 else 12 + n, _half(compact, m.end()))  # "สองโมง" ลอยๆ ในที่นี้ถือเป็นบ่าย (นัดเข้าชมไม่มีตี/เช้ามืด)
    return ""


def _date(compact: str, today: date) -> str:
    if "มะรืน" in compact:
        return (today + timedelta(days=2)).isoformat()
    if "พรุ่ง" in compact:
        return (today + timedelta(days=1)).isoformat()
    if "วันนี้" in compact:
        return today.isoformat()
    if m := re.search(rf"วันที่({_NUM_RE})", compact):
        day = _num(m.group(1))  # ตัวเลขหรือคำอ่าน (Whisper มักถอดวันที่เป็นคำ เช่น ยี่สิบห้า)
        for month_offset in (0, 1, 2):
            year, month = today.year + (today.month - 1 + month_offset) // 12, (today.month - 1 + month_offset) % 12 + 1
            try:
                candidate = date(year, month, day)
            except ValueError:
                continue
            if candidate >= today:
                return candidate.isoformat()
        return ""
    named = [index for word, index in _WEEKDAYS if word in compact]
    if len(named) == 1:
        ahead = (named[0] - today.weekday()) % 7 or 7  # วันเดียวกับวันนี้ = สัปดาห์หน้า
        return (today + timedelta(days=ahead)).isoformat()
    return ""


def parse_slot(text: str, today: date) -> tuple[str, str]:
    """(วันที่ YYYY-MM-DD, เวลา HH:MM) ที่ลูกค้าพูดถึงในประโยคนี้ — ส่วนที่ไม่ได้พูดเป็นค่าว่าง ไม่เดา"""
    compact = _compact(text)
    return _date(compact, today), _time(compact)


def _package(compact: str, offers: dict, branch_id: str) -> str:
    pool = [offers[branch_id]] if branch_id in offers else list(offers.values())
    for offer in pool:
        for package in offer.packages:
            if _compact(package.spoken) in compact or package.id.casefold() in compact:
                return package.id
    return ""


def _name(compact: str) -> str:
    m = re.search(r"ชื่อ(?!สาขา)([ก-๙]{2,15}?)(?:ครับ|ค่ะ|คะ|นะ|อยาก|ขอ|สนใจ|$)", compact)
    return m.group(1) if m else ""


def tool_json(transcript: str, has_visit: bool, today: date, offers: dict, phase: str = "open") -> str:
    text = transcript or ""
    compact = _compact(text)
    visit_date, visit_time = parse_slot(text, today)
    branch_id, _choices = phonetic.pick_any_branch(
        text, config.BRANCHES, config.BRANCH_AMBIGUOUS, strict=phase != inbound_dialog.MEMBER_BRANCH_PHASE,
        extra_aliases=config.INBOUND_BRANCH_ALIASES,
    ) if compact else ("", [])
    has_slot = bool(visit_date or visit_time)
    agrees = "ไม่" not in compact and any(word in compact for word in _INBOUND["agree"])
    asks_price = any(word in compact for word in _INBOUND["price"])

    if has_visit and inbound_dialog._asks_about_the_visit(text):
        tool = "recall"
    elif inbound_dialog._asks_for_human(text):
        tool = "handoff"
    elif phase in ("quoted", "slot", "booked") and has_slot:
        tool = "book"
    elif phase in ("quoted", "slot") and agrees:
        tool = "book"
    elif phase in ("open", inbound_dialog.MEMBER_BRANCH_PHASE) and (branch_id or asks_price):
        tool = "quote"
    elif has_slot:
        tool = "book"
    else:
        tool = "none"
    return json.dumps({
        "tool": tool, "say": "", "branch_id": branch_id, "package_id": _package(compact, offers, branch_id),
        "customer_name": _name(compact), "visit_date": visit_date, "visit_time": visit_time,
    }, ensure_ascii=False)
