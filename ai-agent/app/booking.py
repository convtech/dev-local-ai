"""ตรรกะนัดทดลองเล่น: ตัวเลือกคำตอบของแต่ละขั้น, วัน/ช่วงเวลา, ประโยคทวนยืนยัน
ไม่ยุ่งกับเสียง LLM หรือฐานข้อมูล เพื่อให้ทดสอบได้ตรงๆ ("วันนี้" ส่งเข้ามาเป็นพารามิเตอร์)"""
from datetime import date, datetime, timedelta

import config
import script_data

# ความสนใจ (ขั้นที่ 2 ของสคริปต์) — key = ค่าที่เก็บ, value = คำที่ใช้บรรยายให้ LLM
# ถ้อยคำทั้งหมดอยู่ใน flows/fitness_first/stages.json (แก้ที่นั่น ไม่ต้องแก้โค้ด)
_FOCUS = script_data.stage("focus")["options"]
_DAY = script_data.stage("day")["options"]
_PERIOD = script_data.stage("period")["options"]
INTERESTS = {value: spec["desc"] for value, spec in _FOCUS.items()}
DAYS = {value: spec["desc"] for value, spec in _DAY.items()}
PERIODS = {value: spec["spoken"] for value, spec in _PERIOD.items()}
_DAY_WORD = {value: spec["spoken"] for value, spec in _DAY.items()}  # ต่อท้ายคำว่า "วัน" → วันนี้ / วันพรุ่งนี้

_MONTHS = ["มกราคม", "กุมภาพันธ์", "มีนาคม", "เมษายน", "พฤษภาคม", "มิถุนายน",
           "กรกฎาคม", "สิงหาคม", "กันยายน", "ตุลาคม", "พฤศจิกายน", "ธันวาคม"]
_UNITS = ["ศูนย์", "หนึ่ง", "สอง", "สาม", "สี่", "ห้า", "หก", "เจ็ด", "แปด", "เก้า"]


def thai_number(n: int) -> str:
    """อ่านเลข 0-99 เป็นคำไทย (เช่น 21 → ยี่สิบเอ็ด) — ไม่ให้ TTS อ่านเลขอารบิกผิดจังหวะ"""
    if not 0 <= n <= 99:
        raise ValueError(f"อ่านเลขนอกช่วง 0-99 ไม่ได้: {n}")
    if n < 10:
        return _UNITS[n]
    tens, unit = divmod(n, 10)
    head = "สิบ" if tens == 1 else ("ยี่สิบ" if tens == 2 else _UNITS[tens] + "สิบ")
    if unit == 0:
        return head
    return head + ("เอ็ด" if unit == 1 else _UNITS[unit])


def visit_date(day: str, today: date) -> date:
    if day not in DAYS:
        raise ValueError(f"วันไม่ถูกต้อง: {day!r}")
    return today + timedelta(days=1 if day == "tomorrow" else 0)


def period_passed(day: str, period: str, now: datetime) -> bool:
    """ช่วงของ "วันนี้" ผ่านไปแล้วไหม (เช้าสิ้นสุด MORNING_END_HOUR, เย็นสิ้นสุด CLOSE_HOUR) — พรุ่งนี้ไม่เคยผ่าน"""
    if period not in PERIODS:
        raise ValueError(f"ช่วงเวลาไม่ถูกต้อง: {period!r}")
    if day != "today":
        return False
    return now.hour >= (config.MORNING_END_HOUR if period == "morning" else config.CLOSE_HOUR)


def spoken_date(day: str, d: date) -> str:
    """ใส่ในช่อง "วัน ___" ของสคริปต์: "วันพรุ่งนี้ ที่ เจ็ด พฤศจิกายน" """
    return f"วัน{_DAY_WORD[day]} ที่ {thai_number(d.day)} {_MONTHS[d.month - 1]}"


def confirm_text(name: str, branch_id: str, day: str, d: date, period: str) -> str:
    """ประโยคขอยืนยันนัด ตรงตามสคริปต์: "คุณ.....สามารถยืนยันนัดวัน ___ เวลา ___ สาขา ___ นะคะ แล้วพบกันที่คลับ ... ค่ะ" """
    branch = config.BRANCH_BY_ID[branch_id]["name"]
    return script_data.text("confirm", name=name, date=spoken_date(day, d), period=PERIODS[period], branch=branch)
