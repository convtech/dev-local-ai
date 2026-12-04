"""อ่านชื่อผู้โทรจากคำตอบ "ขออนุญาตทราบชื่อ" ที่ถอดเสียงมา

ข้อความถอดเสียงมีช่องว่างระหว่างคำและมีคำลงท้าย/สรรพนามปน จึงตัดคำเหล่านั้นแล้วเก็บชื่อต้นกับนามสกุลไม่เกินสองคำ
ไม่แน่ใจว่าเป็นชื่อ = คืนค่าว่าง (ดีกว่าจำชื่อผิดไว้ผูกกับเบอร์) · ไม่ใช้โมเดล ผลคงที่และทดสอบได้"""
from __future__ import annotations

import re

import inbound_dialog

# ปฏิเสธไม่บอกชื่อ (เทียบหลังตัดช่องว่าง)
_DECLINES = ("ไม่ต้อง", "ไม่บอก", "ไม่สะดวก", "ไม่ขอ", "ไม่อยากบอก", "ไม่แจ้ง", "ขอไม่", "ไม่ให้")
# คำที่ไม่ใช่ชื่อ: คำลงท้าย สรรพนาม คำนำหน้าชื่อ คำรับ/ทัก
_NOT_NAME = frozenset({
    "ครับ", "ค่ะ", "คะ", "นะ", "นะครับ", "นะคะ", "จ้ะ", "จ้า", "ครับผม", "คับ",
    "ผม", "ดิฉัน", "ฉัน", "หนู", "เรา", "เค้า", "เขา", "ชื่อ", "เรียก", "เรียกว่า", "ว่า", "คือ", "ก็", "เป็น", "ชื่อเล่น",
    "คุณ", "นาย", "นาง", "นางสาว", "น.ส.", "น้อง", "พี่", "ป้า", "ลุง", "เจ๊", "เฮีย", "อา",
    "เอ่อ", "อ่า", "เอ", "อืม", "อ๋อ", "ค่า", "ได้", "ใช่", "โอเค", "ตกลง", "ขอบคุณ", "สวัสดี", "ไม่", "มี", "หน่อย",
})
# ถ้าคำตอบมีคำเหล่านี้ แปลว่าลูกค้ากำลังถาม/ขอเรื่องอื่น ไม่ใช่บอกชื่อ
_NOT_AN_ANSWER = ("ราคา", "เท่า", "กี่", "ไหม", "อะไร", "ที่ไหน", "ยังไง", "แพ็กเกจ", "แพ็คเกจ", "สาขา", "นัด", "สมัคร", "โอน", "เจ้าหน้าที่", "บาท")
_THAI_OR_LATIN_WORD = re.compile(r"^[ก-๙a-zA-Z.]{2,20}$")
_TRAILING_POLITE = re.compile(r"(ครับผม|ครับ|ค่ะ|คะ|คับ)$")
_AFTER_NAME_IS = re.compile(r"ชื่อ(?:เล่น)?(?:ว่า)?\s*(.*)$")
_CALLED = re.compile(r"เรียก(?:ว่า)?\s*(.*)$")
_MAX_WORDS = 2
_MAX_INPUT_TOKENS = 6  # ยาวกว่านี้เป็นประโยค ไม่ใช่การบอกชื่อ


def declined(heard: str) -> bool:
    compact = "".join(inbound_dialog.strip_stt_tags(heard or "").split())
    return any(phrase in compact for phrase in _DECLINES)


def extract_name(heard: str) -> str:
    text = inbound_dialog.strip_stt_tags(heard or "")
    if not text or declined(text):
        return ""
    for pattern in (_AFTER_NAME_IS, _CALLED):
        match = pattern.search(text)
        if match and match.group(1).strip():
            text = match.group(1)
            break
    if any(hint in "".join(text.split()) for hint in _NOT_AN_ANSWER):
        return ""
    tokens = text.split()
    if len(tokens) > _MAX_INPUT_TOKENS:
        return ""
    words: list[str] = []
    for token in tokens:
        token = _TRAILING_POLITE.sub("", token).strip(".")
        if not token or token in _NOT_NAME:
            continue
        if not _THAI_OR_LATIN_WORD.match(token):
            return ""  # มีตัวเลขหรือสัญลักษณ์ปน ไม่ใช่ชื่อ
        words.append(token)
    if not words:
        return ""
    if all(re.fullmatch(r"[a-zA-Z.]+", w) for w in words) and len(words) > 1:
        return ""  # ประโยคอังกฤษ ("My name is John") ไม่เดา
    return " ".join(words[:_MAX_WORDS])
