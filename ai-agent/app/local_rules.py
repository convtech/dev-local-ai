"""จัดคำตอบของลูกค้า (ข้อความที่ถอดเสียงแล้ว) เข้าตัวเลือกของขั้นด้วยการจับคำ — ใช้ในโหมด BRAIN_MODE=local ที่ไม่มีโมเดลภาษา

ขั้นสนใจ/ยืนยัน: มีคำปฏิเสธ ("ไม่") ชนะคำตอบรับเสมอ · คำรับสั้นๆ ("ครับ"/"ค่ะ") ที่พูดลอยๆ นับเป็นรับ
ขั้นอื่น: นับคำของแต่ละตัวเลือก ชนะเมื่อมีตัวเลือกเดียวที่ได้คะแนนสูงสุด เสมอ/ไม่เจอเลย = ไม่ชัด (บอทถามซ้ำ)
คำสำคัญอยู่ใน flows/fitness_first/local_keywords.json แก้ได้โดยไม่แตะโค้ด · ขั้นสาขาไม่ผ่านที่นี่ (ใช้ phonetic.py)"""
import json
import re
from pathlib import Path

UNCLEAR = "unclear"
KEYWORDS = json.loads((Path(__file__).parent / "flows" / "fitness_first" / "local_keywords.json").read_text(encoding="utf-8"))

_THAI_DIGITS = str.maketrans("๐๑๒๓๔๕๖๗๘๙", "0123456789")
_CLOCK = re.compile(r"(\d{1,2})[:.](\d{2})|(\d{1,2})นาฬิกา")
_YES_NO_STAGES = ("interest", "confirm")


def _compact(text: str) -> str:
    return "".join((text or "").translate(_THAI_DIGITS).split()).casefold()


def _score(text: str, table: dict[str, list[str]]) -> dict[str, int]:
    """นับคำของแต่ละตัวเลือก · คำที่ยาวกว่าจองช่วงตัวอักษรก่อน คำสั้นที่อยู่ข้างในไม่นับซ้ำ"""
    pairs = sorted(((word.casefold(), option) for option, words in table.items() for word in words), key=lambda p: -len(p[0]))
    used = [False] * len(text)
    scores = {option: 0 for option in table}
    for word, option in pairs:
        start = text.find(word)
        while start != -1:
            end = start + len(word)
            if not any(used[start:end]):
                used[start:end] = [True] * len(word)
                scores[option] += 1
            start = text.find(word, start + 1)
    return scores


def _unique_best(scores: dict[str, int]) -> str:
    top = max(scores.values(), default=0)
    winners = [option for option, score in scores.items() if score == top]
    return winners[0] if top > 0 and len(winners) == 1 else UNCLEAR


def _clock_vote(text: str, scores: dict[str, int]) -> None:
    """เวลาแบบตัวเลข (20:00 / 10.30 / 16 นาฬิกา) นับเป็นเสียงหนึ่งของช่วงเช้า/เย็น"""
    for match in _CLOCK.finditer(text):
        hour = int(match.group(1) or match.group(3))
        scores["evening" if hour >= KEYWORDS["clock_evening_from_hour"] else "morning"] += 1


def is_declined(text: str) -> bool:
    """ลูกค้าบอกไม่สนใจ/ไม่สะดวกคุย/ขอวางสาย (ทุกขั้นยกเว้นขั้นสนใจที่ตอบ "no" แทน)"""
    compact = _compact(text)
    return any(word in compact for word in KEYWORDS["decline"])


def understand(stage: str, text: str) -> tuple[str, bool]:
    """(ตัวเลือกที่ตอบ หรือ unclear, ลูกค้าปฏิเสธ/ไม่สะดวกคุยไหม) · ขั้นสนใจไม่ตั้งค่าปฏิเสธ (ตอบ "no" แทน)"""
    table = KEYWORDS["stages"].get(stage)
    if table is None:
        raise ValueError(f"ขั้น {stage!r} ไม่มีคำสำคัญสำหรับโหมด local")
    compact = _compact(text)
    declined = stage != "interest" and is_declined(text)
    if not compact:
        return UNCLEAR, False
    if stage in _YES_NO_STAGES:
        scores = _score(compact, table)
        if scores["no"]:
            return "no", declined
        if scores["yes"] or compact in KEYWORDS["yes_exact"]:
            return "yes", declined
        return UNCLEAR, declined
    scores = _score(compact, table)
    if stage == "period":
        _clock_vote(compact, scores)
    return _unique_best(scores), declined
