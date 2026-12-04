"""ตรวจทานเสียงที่ TTS สร้าง: ให้ LLM ถอดเสียงกลับ (ไม่บอกเฉลย) แล้วเทียบกับข้อความที่ตั้งใจให้พูด

เหตุผล: เสียง Ara อ่านไม่เหมือนกันทุกครั้ง — วัดจริงพบคำหายทั้งคำ ("ฟิวเจอร์พาร์ค รังสิต" เหลือ "รังสิต") และคำเพี้ยน
("พารากอน" → "กลอน") แบบสุ่ม ไฟล์ที่ cache ไว้ถูกเล่นซ้ำทุกสาย ถ้าไฟล์นั้นเพี้ยน ลูกค้าทุกคนได้ยินคำเพี้ยน
ใช้เฉพาะงานเบื้องหลัง (prewarm / สร้างประโยคยืนยันล่วงหน้า) ไม่ใช้ตอนลูกค้ารอฟังอยู่ เพราะเพิ่มเวลา ~2 วินาที
"""
import base64
import re
from difflib import SequenceMatcher

import booking
import brain
import config
import local_ai

_PROMPT = ("ถอดเสียงพูดนี้เป็นตัวอักษรไทยล้วนตามเสียงที่ได้ยินจริงทุกพยางค์ ห้ามใช้ตัวอักษรอังกฤษและเลขอารบิก — คำภาษาอังกฤษ ชื่อเฉพาะ และตัวเลข ให้เขียนเป็นตัวไทย "
           "ตามเสียงที่ออกจริง (เช่น ได้ยิน เดอะมอลล์ ให้เขียน เดอะมอลล์ ไม่ใช่ The Mall) "
           "ถ้าคำไหนออกเสียงแปลกหรือเพี้ยน ให้เขียนตามที่เพี้ยน ห้ามแก้ให้เป็นคำที่ถูกต้อง ตอบเฉพาะข้อความที่ถอด")
# คำที่ถอดเสียงออกมาได้หลายแบบโดยที่เสียงพูดถูกแล้ว — ปรับให้เหมือนกันก่อนเทียบ ไม่ให้นับเป็นอ่านผิด
# "ทเวนตี้วัน" (ชื่อสาขา Terminal 21) ตัวถอดเสียงเขียนเป็น 21 / ยี่สิบเอ็ด บ่อย ทั้งที่เสียงพูดถูก
_SAME = (("ํา", "ำ"), ("มั้ย", "ไหม"), ("คะ", "ค่ะ"), ("ๆ", ""), ("ทเวนตี้วัน", "ยี่สิบเอ็ด"))
_TAGS = re.compile(r"<[^>]+>|\[[^\]]+\]")  # แท็กน้ำเสียงของ Ara ไม่ใช่คำพูด
_NOT_THAI = re.compile(r"[^ก-ฺเ-๎]")


def normalize(text: str) -> str:
    """เหลือเฉพาะตัวไทยที่ใช้เทียบเสียง: ตัดแท็ก/วรรค/เครื่องหมาย/ตัวอังกฤษ ตัวเลข 0-99 แปลงเป็นคำอ่าน"""
    text = _TAGS.sub("", text)
    text = re.sub(r"\d+", lambda m: booking.thai_number(int(m.group(0))) if len(m.group(0)) <= 2 else "", text)
    for a, b in _SAME:
        text = text.replace(a, b)
    return _NOT_THAI.sub("", text)


def longest_gap(expected: str, heard: str) -> tuple[int, str]:
    """ช่วงตัวอักษรต่อเนื่องที่ยาวที่สุดของข้อความที่ตั้งใจให้พูด ซึ่งไม่พบในเสียงที่ถอดได้ → (ความยาว, ข้อความช่วงนั้น)
    ใช้ช่วงที่ยาวที่สุดแทนสัดส่วนรวม เพราะคำเดียวที่เพี้ยนในประโยคยาวจะถูกเจือจางจนมองไม่เห็น
    คาลิเบรตจากคู่ (ข้อความ, เสียงที่ถอดได้) 161 คู่: ตัวสะกดต่างแต่เสียงเดียวกันขาดไม่เกิน 2 ตัว ("เซ็นทรัล"/"เซนทรัล")
    คำที่เพี้ยนจริงขาดตั้งแต่ 3 ตัว ("สามย่าน" → "สามแยก" ขาด 3, "พารากอน" → "กลอน" ขาด 4, คำหายทั้งคำขาด 13)
    คำที่ได้ยินเกินมา (เช่นชื่อแบรนด์อังกฤษที่ถูกถอดเป็นตัวไทย) ไม่นับ"""
    want, got = normalize(expected), normalize(heard)
    covered = [False] * len(want)
    for block in SequenceMatcher(None, want, got, autojunk=False).get_matching_blocks():
        covered[block.a:block.a + block.size] = [True] * block.size
    runs = re.finditer("0+", "".join("1" if c else "0" for c in covered))
    best = max(runs, key=lambda m: m.end() - m.start(), default=None)
    return (0, "") if best is None else (best.end() - best.start(), want[best.start():best.end()])


def problem(expected: str, heard: str) -> tuple[int, str]:
    """จุดที่เสียงไม่ตรงข้อความมากที่สุด → (จำนวนตัวอักษร, คำอธิบาย) — ทั้งคำที่หาย/เพี้ยน และพยางค์ที่พูดเกินมา
    พยางค์เกิน (เช่น "วันนี้นี้", "สาขาสาขา", "เสมอหน้านะคะ") คาลิเบรตจาก 146 คู่: เสียงถูกเกินไม่เกิน 2 ตัว เสียงเพี้ยนจริงเกินตั้งแต่ 3 ตัว
    ไม่ตรวจพยางค์เกินในข้อความที่มีคำอังกฤษ เพราะคำนั้นถูกถอดเป็นตัวไทยแล้วจะนับเป็นเกินเสมอ"""
    missing = longest_gap(expected, heard)
    if re.search("[A-Za-z]", _TAGS.sub("", expected)):
        return missing[0], f"ขาด {missing[1]!r}" if missing[0] else ""
    extra = longest_gap(heard, expected)
    if extra[0] > missing[0]:
        return extra[0], f"เกิน {extra[1]!r}"
    return missing[0], f"ขาด {missing[1]!r}" if missing[0] else ""


async def transcribe(wav: bytes) -> str:
    if config.VERIFY_STT == "local" and config.LOCAL_AI_URL:
        return await local_ai.transcribe(wav)
    body = {
        "models": brain._models(config.LLM_MODEL, config.LLM_FALLBACK_MODEL),
        "temperature": 0,
        "messages": [{"role": "user", "content": [
            {"type": "input_audio", "input_audio": {"data": base64.b64encode(wav).decode(), "format": "wav"}},
            {"type": "text", "text": _PROMPT},
        ]}],
    }
    payload = await brain._post(body)
    return (payload["choices"][0]["message"]["content"] or "").strip()
