import json
import os
from datetime import timedelta, timezone
from pathlib import Path


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


APP_TITLE = "FitnessFirst IVR"
BRAND_NAME = _env("BRAND_NAME", "Fitness First")  # ใช้พูดในสายด้วย — เว้นวรรคให้ TTS อ่านเป็น 2 คำ
# ชื่อที่ AI แนะนำตัว ("ดิฉัน <ชื่อ> จาก Fitness First") — ว่าง = ไม่พูดชื่อ
AGENT_NAME = _env("AGENT_NAME")

OPENROUTER_API_KEY = _env("OPENROUTER_API_KEY")
# โมเดลบน OpenRouter ที่ฟังเสียงผู้โทร + จัดคำตอบเข้าตัวเลือก (ต้องรับ input_audio ได้ เช่น Gemini)
LLM_MODEL = _env("LLM_MODEL", "google/gemini-3.5-flash-lite")
# ระดับการคิดก่อนตอบ (OpenRouter reasoning.effort): ว่าง = ค่าเริ่มต้นของโมเดล, minimal / low / medium / high
LLM_REASONING = _env("LLM_REASONING")
# ให้ OpenRouter เลือกผู้ให้บริการของโมเดลที่ตอบไวที่สุด (วัดแล้วเร็วขึ้น ~0.25 วิต่อคำตอบ) — ว่าง = ให้ OpenRouter เลือกเอง
LLM_PROVIDER_SORT = _env("LLM_PROVIDER_SORT", "latency")
# ขั้นถามสาขา: ถอดเสียงล้วนอีกรอบ (พร้อมกันกับการจับคำตอบ ไม่ทำให้ช้า) แล้วเทียบเสียงกับชื่อสาขา แก้กรณี AI ถูกรายชื่อชี้นำ — 0 = ปิด
BRANCH_PHONETIC = _env("BRANCH_PHONETIC", "1") != "0"
# โมเดลสำรองเมื่อ LLM_MODEL ถูกจำกัดความถี่/ล่ม (OpenRouter สลับให้เองในคำขอเดียว) — ว่าง = ไม่มี
# โมเดลเฉพาะขั้นถามสาขา (ฟังยากสุด) — ว่าง = ใช้ LLM_MODEL · ใช้ไม่ได้ (ถูกบัญชีปฏิเสธ/ล่ม) ระบบถอยไปใช้ LLM_MODEL เอง
LLM_MODEL_BRANCH = _env("LLM_MODEL_BRANCH", "")
LLM_FALLBACK_MODEL = _env("LLM_FALLBACK_MODEL", "google/gemini-2.5-flash")

# เสียงพูดของ AI: ara = Ara (x-ai/grok-voice-tts-1.0 ผ่าน OpenRouter ใช้ key เดียวกับ LLM)
#                 edge = edge-tts ของ Microsoft (ฟรี) — ara ล้มเมื่อไหร่จะใช้ edge แทนอัตโนมัติ
TTS_PROVIDER = _env("TTS_PROVIDER", "ara").lower()
ARA_TTS_MODEL = _env("ARA_TTS_MODEL", "x-ai/grok-voice-tts-1.0")
ARA_TTS_VOICE = _env("ARA_TTS_VOICE", "Ara")
ARA_TTS_TIMEOUT_SEC = float(_env("ARA_TTS_TIMEOUT_SEC", "15"))
EDGE_TTS_VOICE = _env("EDGE_TTS_VOICE", "th-TH-PremwadeeNeural")
EDGE_TTS_FALLBACK_VOICE = _env("EDGE_TTS_FALLBACK_VOICE", "th-TH-NiwatNeural")

# ---- การนัดหมาย ----
# ลูกค้าตอบนอกตัวเลือก/ไม่ได้ยินเสียง → พูดซ้ำกี่ครั้งก่อนยอมแพ้ (ยอมแพ้ = บันทึกรอเจ้าหน้าที่โทรกลับ)
QUESTION_RETRIES = int(_env("QUESTION_RETRIES", "1"))
# ลูกค้าไม่ยืนยันนัด → ถามสาขา/วัน/ช่วงเวลาใหม่ได้กี่รอบ (รวมรอบแรก)
CONFIRM_ROUNDS = int(_env("CONFIRM_ROUNDS", "2"))
# เลือกวัน/ช่วงเวลาที่ผ่านไปแล้ว (เช่น วันนี้ช่วงเช้าตอนบ่าย) ถามใหม่ได้กี่ครั้ง
DAY_ATTEMPTS = int(_env("DAY_ATTEMPTS", "3"))
# ช่วงเช้าสิ้นสุดกี่โมง / สาขาปิดกี่โมง (ช่วงเย็นสิ้นสุดตอนปิดสาขา) ชั่วโมง 0-23 — ใช้ตัดสินว่าช่วงของ "วันนี้" ผ่านไปแล้วหรือยัง
MORNING_END_HOUR = int(_env("MORNING_END_HOUR", "12"))
CLOSE_HOUR = int(_env("CLOSE_HOUR", "22"))
# เขตเวลาที่ใช้ตัดสินว่า "วันนี้" คือวันไหน (ชั่วโมงจาก UTC; ไทย = 7)
TZ = timezone(timedelta(hours=int(_env("TZ_OFFSET_HOURS", "7"))))

# ---- การฟังผู้โทร (RECORD FILE) ----
RECORD_SILENCE_SEC = int(_env("RECORD_SILENCE_SEC", "2"))
RECORD_MAX_SEC = int(_env("RECORD_MAX_SEC", "15"))
# หลัง AI ถามจบ รอให้ผู้โทรเริ่มพูดได้นานสุดกี่วินาที ก่อนถือว่าไม่ได้ยินเสียง
LISTEN_START_SEC = int(_env("LISTEN_START_SEC", "6"))
# เกณฑ์ตัดสินว่า "มีเสียงพูด" (rms 16-bit ต่อช่วง 20 ms) และเสียงพูดต่ำสุดที่นับ — สายมือถือเสียงเบา ลดค่าถ้าตัดคำสั้นๆ เช่น "ใช่" ทิ้ง
VAD_THRESHOLD = int(_env("VAD_THRESHOLD", "250"))
VAD_MIN_SPEECH_MS = int(_env("VAD_MIN_SPEECH_MS", "200"))
# หลังประโยคสุดท้ายก่อนวางสาย เล่นความเงียบต่ออีกกี่วินาที — ไม่งั้นปลายสายได้ยินคำท้ายประโยค (ค่ะ/นะคะ) ไม่ครบ
# เพราะ Asterisk วางสายทันทีที่ไฟล์เล่นจบ แต่เสียงยังค้างในบัฟเฟอร์ปลายสาย (เพิ่มค่านี้ถ้ายังขาด)
CLOSING_TAIL_SEC = float(_env("CLOSING_TAIL_SEC", "1.5"))
# AI คิดนานเกินกี่วินาที → พูด "ขอเวลาตรวจสอบสักครู่นะคะ" แล้วเปิดเพลงรอสาย
# คำที่ AI พูดรับทันทีที่ลูกค้าพูดจบ ระหว่างรอ LLM คิด (~2 วินาที) ไม่ให้ลูกค้ารู้สึกว่าระบบค้าง — ว่าง = ไม่พูดรับ
# ตรวจทานเสียงที่สร้างไว้ล่วงหน้า (ประโยคตายตัว + ประโยคยืนยัน): ให้ LLM ฟังทวน อ่านไม่ตรงข้อความให้สร้างใหม่ — 0 = ปิด
TTS_VERIFY = _env("TTS_VERIFY", "1") != "0"
TTS_VERIFY_RETRIES = int(_env("TTS_VERIFY_RETRIES", "2"))  # อ่านไม่ตรง สร้างใหม่ได้กี่ครั้ง (เก็บเทคที่ตรงที่สุด)
TTS_VERIFY_MAX_GAP = int(_env("TTS_VERIFY_MAX_GAP", "3"))  # ข้อความขาดต่อเนื่องกี่ตัวอักษรขึ้นไปถือว่าอ่านผิด (ดู verify.longest_gap)
ACK_TEXT = _env("ACK_TEXT", "")  # ผู้ใช้ให้เอาคำรับ "ค่ะ" ออก (2026-11-12) — ค่าเริ่มต้นจึงว่าง
HOLD_AFTER_SEC = float(_env("HOLD_AFTER_SEC", "4"))
# รอ AI นานสุดกี่วินาที ก่อนถือว่าขัดข้อง
LLM_TIMEOUT_SEC = float(_env("LLM_TIMEOUT_SEC", "20"))

# บนเครื่อง Asterisk จริงให้ฟังแค่ 127.0.0.1 (ใน Docker ต้องเป็น 0.0.0.0)
AGI_HOST = _env("AGI_HOST", "0.0.0.0")
AGI_PORT = int(_env("AGI_PORT", "4573"))
HTTP_PORT = int(_env("HTTP_PORT", "8095"))
# ถ้าตั้งไว้ /events ต้องเปิดด้วย ?token=<ค่านี้> (บทสนทนามีข้อมูลส่วนตัวของลูกค้า)
MONITOR_TOKEN = _env("MONITOR_TOKEN")

# โฟลเดอร์ที่ Asterisk กับ ai-agent เห็นร่วมกัน — path ต้องเหมือนกันทั้ง 2 ฝั่ง (ไฟล์เสียงเท่านั้น)
AUDIO_DIR = Path(_env("AUDIO_DIR", "/var/lib/asterisk/sounds/ai"))
TTS_DIR = AUDIO_DIR / "tts"
REC_DIR = AUDIO_DIR / "rec"
# ลบเสียงลูกค้าที่อัดไว้ และ cache เสียง AI (มีชื่อลูกค้า) ที่เก่ากว่ากี่วัน — 0 = ไม่ลบ (PDPA: ตั้งตามนโยบายขององค์กร)
RETENTION_DAYS = float(_env("RETENTION_DAYS", "7"))
CLEANUP_INTERVAL_SEC = int(_env("CLEANUP_INTERVAL_SEC", "3600"))
# ฐานข้อมูลลูกค้า/ผลการโทร (SQLite) — ข้อมูลส่วนตัวของลูกค้า ต้องจำกัดสิทธิ์/ลบตามนโยบาย PDPA
DATA_DIR = Path(_env("DATA_DIR", "/data"))
DB_PATH = DATA_DIR / "fitness.db"

_HERE = Path(__file__).parent
# ภาษาของชื่อสาขาที่ AI พูด: th (ค่าเริ่มต้น — วัดแล้วอ่านผิด 7%) / en (อ่านผิด 25% วัดจาก 36 สาขา x 3 รอบ) — ชื่อทั้งสองภาษาอยู่ใน aliases เสมอ
BRANCH_NAME_LANG = _env("BRANCH_NAME_LANG", "th")


def apply_branch_names(branches: list[dict], lang: str) -> list[dict]:
    """ตั้ง name (ชื่อที่ AI พูด) ตามภาษา แล้วใส่ชื่ออีกภาษาไว้ใน aliases — ไม่มี name_en ใช้ชื่อไทยต่อ"""
    if lang not in ("th", "en"):
        raise ValueError(f"BRANCH_NAME_LANG ต้องเป็น th หรือ en (ได้ {lang!r})")
    for b in branches:
        thai, english = b["name"], b.get("name_en", "")
        spoken, other = (english, thai) if lang == "en" and english else (thai, english)
        b["name"] = spoken
        if spoken != thai:
            b.pop("clarify_name", None)  # ชื่อเต็มตอนถามย้ำเป็นภาษาไทย — โหมดอังกฤษพูดอังกฤษทั้งประโยค
        b["aliases"] = [*b["aliases"], *(n for n in (other,) if n and n not in b["aliases"])]
    return branches


_BRANCH_FILE = json.loads((_HERE / "branches.json").read_text(encoding="utf-8"))
BRANCHES: list[dict] = apply_branch_names(_BRANCH_FILE["branches"], BRANCH_NAME_LANG)
BRANCH_AMBIGUOUS: list[dict] = _BRANCH_FILE.get("ambiguous", [])  # คำสั้นที่ใช้ร่วมกันหลายสาขา (ดู phonetic.ambiguous_alternatives)
BRANCH_BY_ID: dict[str, dict] = {b["id"]: b for b in BRANCHES}
_pron = json.loads((_HERE / "pronunciations.json").read_text(encoding="utf-8"))
# คำที่เสียง TTS อ่านผิด → ข้อความที่ส่งให้ TTS แทน (ดู tts.speakable)
PRONUNCIATIONS: dict[str, str] = _pron["replace"]
# คำที่อ่านเพี้ยนเมื่อต่อท้ายคำก่อนหน้า แต่อ่านนิ่งเมื่อขึ้นต้นประโยค → สร้างเสียงแยกท่อนก่อนคำนี้แล้วต่อกัน (ดู tts.segments)
SPLIT_BEFORE: list[str] = [w for w in _pron.get("split_before", []) if isinstance(w, str) and w.strip()]
# เว้นช่วงระหว่างท่อนที่ต่อกัน (มิลลิวินาที)
SPLIT_GAP_MS = int(_env("SPLIT_GAP_MS", "120"))