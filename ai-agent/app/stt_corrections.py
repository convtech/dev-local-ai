"""แก้คำที่ตัวถอดเสียงสายเข้าฟังเพี้ยนซ้ำๆ ด้วยพจนานุกรมใน flows/fitness_first/stt_corrections.json
ใช้ก่อนเลือกเครื่องมือและจับสาขา ผลที่แก้แล้วไม่ถูกแก้ซ้ำด้วยกฎอื่น"""
from __future__ import annotations

import re

import config


def _pattern(wrong: str) -> str:
    # ตัวถอดเสียงมักแทรกช่องว่างกลางคำ ("ไข่ หวาน") จึงยอมให้มีช่องว่างระหว่างตัวอักษร
    return r"\s*".join(re.escape(ch) for ch in wrong if not ch.isspace())


def apply(text: str) -> str:
    table = config.STT_CORRECTIONS
    if not text or not table:
        return text
    # คำยาวก่อน: ให้ "สยามภาระก้อน" ชนะ "ภาระก้อน" ที่อยู่ข้างใน
    ordered = sorted(table, key=lambda wrong: -len(wrong.replace(" ", "")))
    regex = re.compile("|".join(f"(?P<g{i}>{_pattern(wrong)})" for i, wrong in enumerate(ordered)))
    return regex.sub(lambda m: table[ordered[int(m.lastgroup[1:])]], text)
