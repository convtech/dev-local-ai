"""ตรรกะนัดทดลองเล่น: ตัวเลือกคำตอบของแต่ละขั้น, วัน/ช่วงเวลา, ประโยคทวนยืนยัน
ไม่ยุ่งกับเสียง LLM หรือฐานข้อมูล เพื่อให้ทดสอบได้ตรงๆ ("วันนี้" ส่งเข้ามาเป็นพารามิเตอร์)"""
import re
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
    """ช่วงของ "วันนี้" ผ่านไปแล้วไหม (เช้าสิ้นสุด MORNING_END_HOUR, เย็นสิ้นสุด EVENING_END_HOUR) — พรุ่งนี้ไม่เคยผ่าน"""
    if period not in PERIODS:
        raise ValueError(f"ช่วงเวลาไม่ถูกต้อง: {period!r}")
    if day != "today":
        return False
    return now.hour >= (config.MORNING_END_HOUR if period == "morning" else config.EVENING_END_HOUR)


_THAI_DIGITS = str.maketrans("๐๑๒๓๔๕๖๗๘๙", "0123456789")
_HOUR_WORDS = {"หนึ่ง": 1, "สอง": 2, "สาม": 3, "สี่": 4, "ห้า": 5, "หก": 6, "เจ็ด": 7, "แปด": 8, "เก้า": 9}
_WORD_ALT = "|".join(_HOUR_WORDS)
# "สี่ทุ่ม" "4ทุ่ม" "ทุ่ม" (ว่าง = หนึ่งทุ่ม) + ต่อท้าย ครึ่ง/กว่า · หน้าอาจมี "หลัง"
_THUM = re.compile(rf"(หลัง)?(\d{{1,2}}|{_WORD_ALT})?ทุ่ม(ครึ่ง|กว่า)?")
_CLOCK = re.compile(r"(\d{1,2})[:.](\d{2})")
_HOUR_N = re.compile(r"(\d{1,2})นาฬิกา")
_AFTER_MIDNIGHT = re.compile(rf"ตี(\d|{_WORD_ALT})")
_BEFORE_DAWN = frozenset({"1", "2", "3", "หนึ่ง", "สอง", "สาม"})


def spoken_hour(hour: int) -> str:
    """อ่านชั่วโมงเป็นคำพูดไทย (เช่น 21 → สามทุ่ม) ใช้ในประโยคที่ AI พูดเรื่องเวลาปิดรับนัด"""
    thum = ["หนึ่ง", "สอง", "สาม", "สี่", "ห้า", "หก"]
    if 19 <= hour <= 24:
        return "เที่ยงคืน" if hour == 24 else thum[hour - 19] + "ทุ่ม"
    afternoon = {13: "บ่ายโมง", 14: "บ่ายสองโมง", 15: "บ่ายสามโมง", 16: "บ่ายสี่โมง", 17: "ห้าโมงเย็น", 18: "หกโมงเย็น"}
    if hour in afternoon:
        return afternoon[hour]
    return f"{thai_number(hour)}นาฬิกา"


def _clock_stem(hour: int) -> tuple[str, str]:
    """(คำชั่วโมง, คำท้ายที่ใช้เมื่อเป็นเวลาตรง) เช่น 18 → ("หกโมง", "เย็น") ใส่ "เย็น" เฉพาะเวลาตรง (หกโมงครึ่ง ไม่ใช่ หกโมงเย็นครึ่ง)"""
    if hour == 0:
        return "เที่ยงคืน", ""
    if hour <= 5:
        return "ตี" + thai_number(hour), ""
    if hour <= 11:
        return thai_number(hour) + "โมง", ""
    if hour == 12:
        return "เที่ยง", ""
    if hour == 13:
        return "บ่ายโมง", ""
    if hour <= 16:
        return "บ่าย" + thai_number(hour - 12) + "โมง", ""
    if hour <= 18:
        return thai_number(hour - 12) + "โมง", "เย็น"
    return thai_number(hour - 18) + "ทุ่ม", ""


def spoken_clock(hhmm: str) -> str:
    """เวลานัด HH:MM เป็นคำพูดไทยแบบ "สิบโมง" / "บ่ายสองโมงครึ่ง" — ไม่ให้ TTS อ่าน "10:00 น." ผิดจังหวะ
    ไม่ใช่เวลา HH:MM ที่ถูกต้อง = คืนค่าเดิม"""
    m = re.fullmatch(r"(\d{2}):(\d{2})", hhmm or "")
    if not m:
        return hhmm
    hour, minute = int(m.group(1)), int(m.group(2))
    if hour > 23 or minute > 59:
        return hhmm
    stem, tail = _clock_stem(hour)
    if minute == 0:
        return stem + tail
    if minute == 30:
        return stem + "ครึ่ง"
    return f"{stem}{tail} {thai_number(minute)}นาที"


def _word_or_digit(token: str) -> int:
    return int(token) if token.isdigit() else _HOUR_WORDS[token]


def mentions_late_evening(text: str) -> bool:
    """ลูกค้าพูดเวลาที่เกิน EVENING_END_HOUR (เช่น สี่ทุ่ม ห้าทุ่ม 22:00 เที่ยงคืน ตีหนึ่ง ดึก) ไหม
    เวลาพอดี (สามทุ่ม) และก่อนหน้านั้นผ่าน · สามทุ่มครึ่ง/สามทุ่มกว่า/หลังสามทุ่ม ถือว่าเกิน
    ถอดเสียงภาษาไทยมีเว้นวรรคระหว่างคำ จึงตัดช่องว่างก่อนเทียบ"""
    compact = "".join((text or "").translate(_THAI_DIGITS).split())
    if not compact:
        return False
    limit = config.EVENING_END_HOUR
    for match in _THUM.finditer(compact):
        after_word, number, tail = match.groups()
        hour = 18 + (_word_or_digit(number) if number else 1)
        if hour > limit or (hour == limit and (tail or after_word)):
            return True
    for match in _CLOCK.finditer(compact):
        if int(match.group(1)) * 60 + int(match.group(2)) > limit * 60:
            return True
    for match in _HOUR_N.finditer(compact):
        if int(match.group(1)) > limit:
            return True
    if "เที่ยงคืน" in compact:
        return True
    for match in _AFTER_MIDNIGHT.finditer(compact):
        if match.group(1) in _BEFORE_DAWN:
            return True
    return "ดึก" in compact.replace("ไม่ดึก", "")


def spoken_date(day: str, d: date) -> str:
    """ใส่ในช่อง "วัน ___" ของสคริปต์: "วันพรุ่งนี้ ที่ เจ็ด พฤศจิกายน" """
    return f"วัน{_DAY_WORD[day]} ที่ {thai_number(d.day)} {_MONTHS[d.month - 1]}"


def confirm_text(name: str, branch_id: str, day: str, d: date, period: str) -> str:
    """ประโยคขอยืนยันนัด ตรงตามสคริปต์: "คุณ.....สามารถยืนยันนัดวัน ___ เวลา ___ สาขา ___ นะคะ แล้วพบกันที่คลับ ... ค่ะ" """
    branch = config.BRANCH_BY_ID[branch_id]["name"]
    if period == "evening":
        # ช่วงเย็นแจ้งลูกค้าด้วยว่าให้มาใช้บริการไม่เกินเวลาที่กำหนด (เวลานัดในตั๋วยังเป็น TOUR_EVENING)
        return script_data.text("confirm_evening", name=name, date=spoken_date(day, d), period=PERIODS[period],
                                branch=branch, limit=spoken_hour(config.EVENING_END_HOUR))
    return script_data.text("confirm", name=name, date=spoken_date(day, d), period=PERIODS[period], branch=branch)
