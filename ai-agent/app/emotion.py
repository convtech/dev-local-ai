"""อารมณ์ผู้โทรจากน้ำเสียง (ไม่ใช่จากคำพูด)

ตัวถอดเสียง (Gemini รับเสียงตรงๆ) ถูกสั่งให้ต่อท้ายข้อความด้วยป้ายบรรทัดเดียว เช่น [อารมณ์: โกรธ 4]
โมดูลนี้แยกป้ายออกจากข้อความก่อนส่งต่อ (ข้อความที่ใช้ตัดสินใจจึงเหมือนเดิม) แล้วสะสมผลต่อสายเพื่อใส่ในตั๋ว
ช่วงแรกใช้แจ้งเตือนเจ้าหน้าที่อย่างเดียว ยังไม่ให้บอทตัดสินใจเอง"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

CALM, FRUSTRATED, ANGRY, WORRIED = "ปกติ", "หงุดหงิด", "โกรธ", "กังวล"
LABELS = (CALM, FRUSTRATED, ANGRY, WORRIED)
# ลำดับความรุนแรงของป้าย (ใช้หาช่วงที่แย่ที่สุดของสาย)
_RANK = {CALM: 0, WORRIED: 1, FRUSTRATED: 2, ANGRY: 3}
_DEFAULT_LEVEL = {CALM: 1, WORRIED: 3, FRUSTRATED: 3, ANGRY: 4}

_TAG = re.compile(r"\[\s*อารมณ์\s*[:：]\s*([^\]\s\d]+)\s*([1-5])?\s*\]")

# ใส่ต่อท้ายคำสั่งถอดเสียง (ดู brain._inbound_stt_hint)
PROMPT_SUFFIX = (
    " หลังข้อความที่ถอดได้ ให้ขึ้นบรรทัดใหม่ แล้วระบุอารมณ์ของผู้พูดจากน้ำเสียง (ไม่ใช่จากเนื้อหาคำพูด) ในรูป "
    "[อารมณ์: <ปกติ|หงุดหงิด|โกรธ|กังวล> <ระดับ 1-5>] เช่น [อารมณ์: โกรธ 4] ใช้ ปกติ เมื่อน้ำเสียงเรียบหรือไม่แน่ใจ "
    "ถ้าไม่มีเสียงพูดให้ตอบว่างเหมือนเดิมโดยไม่ต้องมีป้าย"
)


@dataclass(frozen=True)
class Reading:
    label: str
    level: int  # 1-5 ความแรงของอารมณ์นั้น


def parse_tag(text: str | None) -> tuple[str, Reading | None]:
    """แยกป้ายอารมณ์ออกจากข้อความ · คืน (ข้อความที่ตัดป้ายแล้ว, ค่าที่อ่านได้ — ป้ายสุดท้ายที่ใช้ได้ หรือ None)"""
    if not text:
        return "", None
    reading: Reading | None = None
    for match in _TAG.finditer(text):
        label = match.group(1)
        if label not in LABELS:
            continue
        level = int(match.group(2)) if match.group(2) else _DEFAULT_LEVEL[label]
        reading = Reading(label, level)
    cleaned = re.sub(r"\s+", " ", _TAG.sub(" ", text)).strip()
    return cleaned, reading


def is_upset(reading: Reading | None) -> bool:
    return reading is not None and reading.label in (FRUSTRATED, ANGRY)


@dataclass
class CallEmotion:
    """สะสมอารมณ์ทุกประโยคของลูกค้าในสายเดียว"""
    readings: list[Reading] = field(default_factory=list)

    def note(self, reading: Reading | None) -> None:
        if reading is not None:
            self.readings.append(reading)

    @property
    def total(self) -> int:
        return len(self.readings)

    @property
    def upset_turns(self) -> int:
        return sum(1 for r in self.readings if is_upset(r))

    @property
    def peak(self) -> Reading | None:
        if not self.readings:
            return None
        return max(self.readings, key=lambda r: (_RANK[r.label], r.level))

    def summary_line(self) -> str:
        """บรรทัดเดียวต่อท้ายสรุปตั๋ว · หน้าเว็บอ่านป้ายจากบรรทัดนี้ (รูปแบบ 'อารมณ์ผู้โทร: <ป้าย>')"""
        peak = self.peak
        if peak is None:
            return ""
        if self.upset_turns:
            return f"อารมณ์ผู้โทร: {peak.label} (ระดับ {peak.level} · หงุดหงิดหรือโกรธ {self.upset_turns} จาก {self.total} รอบ)"
        return f"อารมณ์ผู้โทร: {peak.label} (ตรวจ {self.total} รอบ)"
