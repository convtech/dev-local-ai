import json
import os
from datetime import timedelta, timezone
from pathlib import Path


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _choice(name: str, default: str, allowed: tuple[str, ...]) -> str:
    """ค่าใน env ที่ต้องเป็นหนึ่งในรายการ (ไม่สนตัวพิมพ์) — พิมพ์ผิดแล้วล้มตั้งแต่เริ่ม ไม่เดาเอง"""
    value = _env(name, default).lower()
    if value not in allowed:
        raise ValueError(f"{name} ต้องเป็นหนึ่งใน {', '.join(allowed)} (ได้ {value!r})")
    return value


APP_TITLE = "FitnessFirst IVR"
# ชื่อลูกค้าที่ dialer ส่งมา (AI_NAME) ยาวสุดกี่ตัวอักษร เกินนี้ตัดทิ้ง กันค่าผิดปกติจากภายนอกถูกพูดยาว
CALLER_NAME_MAX_CHARS = int(_env("CALLER_NAME_MAX_CHARS", "60") or "60")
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
#                 local = บริการเสียงภายในองค์กร (LOCAL_AI_URL) — ล้มเมื่อไหร่ใช้ edge แทน · ไม่ตั้ง LOCAL_AI_URL = ใช้ edge
TTS_PROVIDER = _env("TTS_PROVIDER", "ara").lower()
# บริการเสียงภายในองค์กร (STT/TTS ในวงเดียวกัน) เช่น http://127.0.0.1:8766 (อุโมงค์ SSH ไปเครื่อง GPU) — ว่าง = ไม่ใช้
LOCAL_AI_URL = _env("LOCAL_AI_URL").rstrip("/")
# บริการถอดเสียงที่แยกพอร์ต/แยกโปรเซสจากสร้างเสียง (POST {URL}/v1/audio/transcriptions) — ว่าง = ใช้ LOCAL_AI_URL เหมือนเดิม
LOCAL_STT_URL = _env("LOCAL_STT_URL").rstrip("/")
LOCAL_AI_TOKEN = _env("LOCAL_AI_TOKEN")  # ว่าง = ไม่ส่ง Authorization
LOCAL_TTS_VOICE = _env("LOCAL_TTS_VOICE")  # ว่าง = ไม่ส่งฟิลด์ voice (ใช้เสียงเริ่มต้นของเครื่อง)
LOCAL_TTS_TIMEOUT_SEC = float(_env("LOCAL_TTS_TIMEOUT_SEC", "60"))
# เครื่องปลายทางตอบ HTTP 500 เมื่อมีหลายคำขอพร้อมกัน → ส่งทีละ LOCAL_TTS_CONCURRENCY คำขอ และลองซ้ำเมื่อเจอ 5xx/ต่อไม่ได้
LOCAL_TTS_CONCURRENCY = max(1, int(_env("LOCAL_TTS_CONCURRENCY", "1")))
LOCAL_TTS_RETRIES = max(0, int(_env("LOCAL_TTS_RETRIES", "2")))
LOCAL_TTS_RETRY_DELAY_SEC = float(_env("LOCAL_TTS_RETRY_DELAY_SEC", "1"))
# local ล้มแล้ว: none = แจ้ง error ไม่ใช้เสียงจากภายนอกแทน · edge = ถอยไปใช้ edge-tts (Microsoft)
LOCAL_TTS_FALLBACK = _env("LOCAL_TTS_FALLBACK", "none").lower()
LOCAL_STT_TIMEOUT_SEC = float(_env("LOCAL_STT_TIMEOUT_SEC", "60"))
# โมเดลภาษาภายในองค์กร (เช่น http://127.0.0.1:11434 ผ่านอุโมงค์ SSH) — ว่าง = ไม่ใช้ · ใช้เมื่อ BRAIN_MODE=local
LOCAL_LLM_URL = _env("LOCAL_LLM_URL").rstrip("/")
# รูปแบบ API ของเซิร์ฟเวอร์โมเดล: ollama = /api/chat (ค่าเริ่มต้น) · openai = /v1/chat/completions (vLLM, llama.cpp server ฯลฯ)
LOCAL_LLM_API = _choice("LOCAL_LLM_API", "ollama", ("ollama", "openai"))
LOCAL_LLM_MODEL = _env("LOCAL_LLM_MODEL", "qwen3:4b")
LOCAL_LLM_TOKEN = _env("LOCAL_LLM_TOKEN")  # ว่าง = ไม่ส่ง Authorization
# เกินเวลานี้ถือว่าล้ม แล้วบอทถอยไปจับคำ (ลูกค้าไม่ควรรอเกินนี้ต่อเทิร์น)
LOCAL_LLM_TIMEOUT_SEC = float(_env("LOCAL_LLM_TIMEOUT_SEC", "8"))
# ตัวตัดสินเทิร์นสายเข้าเมื่อ BRAIN_MODE=local: rules = จับคำ (ค่าเริ่มต้น) · llm = LOCAL_LLM_URL (ล้มแล้วถอยไปจับคำ)
# inbound-llm patch: which stage uses the local LLM when BRAIN_MODE=llm (STT/TTS stay on OpenRouter)
INBOUND_LLM = _choice("INBOUND_LLM", "openrouter", ("openrouter", "local"))
LOCAL_BRAIN = _env("LOCAL_BRAIN", "rules").lower()
if LOCAL_BRAIN not in ("rules", "llm"):
    raise ValueError(f"LOCAL_BRAIN ต้องเป็น rules หรือ llm (ได้ {LOCAL_BRAIN!r})")
# ตัวถอดเสียงที่ใช้ตรวจทานเสียง TTS (งานเบื้องหลัง): llm = โมเดลผ่าน OpenRouter · local = บริการเสียงภายใน
VERIFY_STT = _env("VERIFY_STT", "llm").lower()
# ตัวฟัง/จัดคำตอบของ "สายออก": llm = โมเดลภาษาผ่าน OpenRouter (ฟังเสียงตรงๆ) · local = ถอดเสียงด้วยบริการเสียงภายใน (LOCAL_AI_URL)
# แล้วจับคำสำคัญ ไม่เรียก OpenRouter เลย (สายเข้ายังใช้ OpenRouter) — ช้ากว่าและแม่นน้อยกว่า ใช้ทดสอบ
BRAIN_MODE = _env("BRAIN_MODE", "llm").lower()
if BRAIN_MODE not in ("llm", "local"):
    raise ValueError(f"BRAIN_MODE ต้องเป็น llm หรือ local (ได้ {BRAIN_MODE!r})")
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
MORNING_END_HOUR = int(_env("MORNING_END_HOUR", "16"))
OPEN_HOUR = int(_env("OPEN_HOUR", "6"))  # เวลาเปิดสาขา (ชั่วโมง) นัดเข้าชมที่เร็วกว่านี้ไม่รับ
CLOSE_HOUR = int(_env("CLOSE_HOUR", "22"))
# สายโทรออก: ช่วงเย็นรับนัดถึงกี่โมง (ชั่วโมง 0-23, สามทุ่ม = 21) ลูกค้าพูดเวลาเกินนี้บอทปฏิเสธแล้วถามใหม่ และประโยคยืนยันช่วงเย็นบอกว่าให้มาใช้บริการไม่เกินเวลานี้
EVENING_END_HOUR = int(_env("EVENING_END_HOUR", "21"))
# ลูกค้ายังขอเวลาเกิน EVENING_END_HOUR หลังบอทเตือนแล้วกี่ครั้ง ถึงจะจบสายแล้วให้เจ้าหน้าที่โทรกลับ
LATE_EVENING_RETRIES = int(_env("LATE_EVENING_RETRIES", "1"))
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
AUDIOSOCKET_HOST = _env("AUDIOSOCKET_HOST", "127.0.0.1")
AUDIOSOCKET_PORT = int(_env("AUDIOSOCKET_PORT", "4575"))
INBOUND_AGENT_DIAL = _env("INBOUND_AGENT_DIAL", "")  # ว่าง = ไม่โอน แม้ลูกค้าขอเจ้าหน้าที่
# ตัวเลือก Dial ตอนโอนหาเจ้าหน้าที่: <วินาทีที่รอรับ>,<options> — m = ผู้โทรได้ยินเพลงรอสาย (r = เสียงเรียกแทน)
INBOUND_AGENT_DIAL_OPTS = _env("INBOUND_AGENT_DIAL_OPTS", "30,m")
# บอทไม่เข้าใจติดกันครบจำนวนนี้: โอนเจ้าหน้าที่ (หรือแจ้งว่าจะโทรกลับแล้ววางสายถ้า INBOUND_AGENT_DIAL ว่าง) — ครั้งที่ 2 บอกตัวเลือก
INBOUND_MAX_MISSES = int(_env("INBOUND_MAX_MISSES", "3"))
# หลังได้ยินเสียงพูดแล้ว เงียบต่อเนื่องเท่านี้จึงถือว่าพูดจบ (สายเข้า AudioSocket)
INBOUND_SILENCE_SEC = float(_env("INBOUND_SILENCE_SEC", "1.2"))
# codec เสียงขาเข้าจาก Dial(AudioSocket) — Asterisk 18 ส่งตาม codec ของขาผู้โทร ไม่แปลงเป็น slin
# auto = เฟรมหาร 320 ลงตัวเป็น slin นอกนั้นแยก ulaw/alaw จากช่วงเงียบเอง · ulaw / alaw / slin = บังคับ
AUDIOSOCKET_INBOUND_CODEC = _env("AUDIOSOCKET_INBOUND_CODEC", "auto").lower()
if AUDIOSOCKET_INBOUND_CODEC not in ("auto", "ulaw", "alaw", "slin"):
    raise ValueError(f"AUDIOSOCKET_INBOUND_CODEC ต้องเป็น auto/ulaw/alaw/slin (ได้ {AUDIOSOCKET_INBOUND_CODEC!r})")
# การจับเสียงพูดสายเข้า (rms 16-bit ต่อ 20 ms หลังถอด ulaw): ต่ำกว่านี้นับเป็นเงียบ · พูดแทรกตอนบอทพูดใช้ INBOUND_BARGE_RMS แยกต่างหาก
INBOUND_SPEECH_RMS = int(_env("INBOUND_SPEECH_RMS", "300"))
# เก็บเสียงก่อนเริ่มพูดกี่มิลลิวินาที กันพยางค์แรกขาด / เสียงพูดรวมต่ำสุดที่นับ (สั้นกว่านี้ = เสียงรบกวน ไม่ส่งถอดเสียง)
# พูดแทรกตอนบอทพูด: ต้องดังถึงระดับนี้ติดต่อกันนานเท่านี้ เสียงคนรอบข้างที่เบากว่า/สั้นกว่าจะไม่ตัดบอท
INBOUND_BARGE_RMS = int(_env("INBOUND_BARGE_RMS", "1200"))
INBOUND_BARGE_MS = int(_env("INBOUND_BARGE_MS", "200"))
INBOUND_PREROLL_MS = int(_env("INBOUND_PREROLL_MS", "300"))
INBOUND_MIN_SPEECH_MS = int(_env("INBOUND_MIN_SPEECH_MS", "200"))
# พูดยาวสุดกี่วินาทีต่อหนึ่งเทิร์น เกินนี้ส่งถอดเสียงเลย
INBOUND_MAX_SPEECH_SEC = float(_env("INBOUND_MAX_SPEECH_SEC", "15"))
# เสียงที่ส่งให้โมเดลถอดเสียง: 16000 = ขยายจาก 8 kHz (ค่าเริ่มต้น) หรือ 8000 = ส่งตามสาย · ขยายความดังให้ด้วย (0 = ปิด)
INBOUND_STT_RATE = int(_env("INBOUND_STT_RATE", "16000"))
if INBOUND_STT_RATE not in (8000, 16000):
    raise ValueError(f"INBOUND_STT_RATE ต้องเป็น 8000 หรือ 16000 (ได้ {INBOUND_STT_RATE})")
INBOUND_STT_NORMALIZE = _env("INBOUND_STT_NORMALIZE", "1") != "0"
# โมเดลถอดเสียงสายเข้า — ว่าง = ใช้ LLM_MODEL (ล้มแล้วถอยไป LLM_FALLBACK_MODEL)
INBOUND_STT_MODEL = _env("INBOUND_STT_MODEL", "")
# ดีบัก: เก็บ wav ที่ส่งถอดเสียงทุกเทิร์นไว้ฟังย้อนหลัง — ว่าง = ไม่เก็บ (เป็นเสียงลูกค้า ลบเองเมื่อไล่ปัญหาเสร็จ)
INBOUND_SAVE_WAV_DIR = _env("INBOUND_SAVE_WAV_DIR", "")
# สรุปเคสของหายด้วยโมเดลตอนวางสาย (ไม่ใช่เทมเพลตจากคำพูดดิบ) · เกินเวลานี้หรือล้มเหลวถอยไปใช้เทมเพลต ตั๋วไม่รอนานกว่านี้
INBOUND_AI_SUMMARY = _env("INBOUND_AI_SUMMARY", "1") != "0"
INBOUND_SUMMARY_TIMEOUT_SEC = float(_env("INBOUND_SUMMARY_TIMEOUT_SEC", "8"))
# บอทพูดจบแล้วผู้โทรเงียบกี่วินาที จึงขอโทษว่าไม่ได้ยินแล้วพูดประโยคเดิมซ้ำ — 0 = ไม่ถามซ้ำ
# สายเข้า: ส่งเสียงเงียบเฟรมละ 20 ms ตอบทุกเฟรมที่ได้รับขณะบอทไม่ได้พูด (กันตู้ต้นทางตัดสายเพราะเสียงขาด) · 0 = ปิด
INBOUND_KEEPALIVE_SILENCE = _env("INBOUND_KEEPALIVE_SILENCE", "1") != "0"
# สายเข้า: ให้ตัวถอดเสียงบอกอารมณ์ผู้โทรจากน้ำเสียงต่อท้ายข้อความ แล้วใส่ในตั๋ว (แจ้งเตือนอย่างเดียว) · 0 = ปิด
INBOUND_EMOTION = _env("INBOUND_EMOTION", "1") != "0"
# สายเข้า: เบอร์ที่ยังไม่มีชื่อในระบบ ถามชื่อก่อนจบสายแล้วจำไว้กับเบอร์นั้น · 0 = ปิด
INBOUND_ASK_NAME = _env("INBOUND_ASK_NAME", "1") != "0"
INBOUND_NO_SPEECH_SEC = float(_env("INBOUND_NO_SPEECH_SEC", "8"))
# ถามซ้ำได้กี่ครั้งติดกัน ก่อนบอกว่าเจ้าหน้าที่จะติดต่อกลับแล้ววางสาย
INBOUND_NO_SPEECH_REPROMPTS = int(_env("INBOUND_NO_SPEECH_REPROMPTS", "2"))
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
# QCRM คนละเครื่องกับบอท — ว่าง = ไม่ยิง (สายยังคุยต่อได้) ห้ามเดาเป็น localhost
QCRM_BASE_URL = _env("QCRM_BASE_URL").rstrip("/")
LEAD_BOT_TOKEN = _env("LEAD_BOT_TOKEN")
QCRM_TIMEOUT_SEC = float(_env("QCRM_TIMEOUT_SEC", "3"))
# เวลานัดทัวร์ที่ส่งให้เจ้าหน้าที่ยืนยัน (สายออกตอบเป็นช่วงเช้า/เย็น)
TOUR_MORNING = _env("TOUR_MORNING", "10:00")
TOUR_EVENING = _env("TOUR_EVENING", "18:00")
# คิวโทรออกจากเว็บ: เพดานครั้งต่อเบอร์ และเพดานสายที่โทรพร้อมกัน
OUTBOUND_MAX_ATTEMPTS = int(_env("OUTBOUND_MAX_ATTEMPTS", "3"))
OUTBOUND_MAX_CONCURRENT = int(_env("OUTBOUND_MAX_CONCURRENT", "2"))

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
# คำเรียกสั้นของสาขาที่ใช้เฉพาะสายเข้า (id สาขา -> คำ) ไม่แก้ branches.json เพราะรายการนั้นถูกใช้เป็นตัวเลือกของสายออกด้วย
INBOUND_BRANCH_ALIASES: dict[str, list[str]] = json.loads(
    (_HERE / "flows" / "fitness_first" / "inbound_aliases.json").read_text(encoding="utf-8"))
BRANCH_AMBIGUOUS: list[dict] = _BRANCH_FILE.get("ambiguous", [])  # คำสั้นที่ใช้ร่วมกันหลายสาขา (ดู phonetic.ambiguous_alternatives)
BRANCH_BY_ID: dict[str, dict] = {b["id"]: b for b in BRANCHES}
_pron = json.loads((_HERE / "pronunciations.json").read_text(encoding="utf-8"))
# คำที่เสียง TTS อ่านผิด → ข้อความที่ส่งให้ TTS แทน (ดู tts.speakable)
PRONUNCIATIONS: dict[str, str] = _pron["replace"]
# คำที่อ่านเพี้ยนเมื่อต่อท้ายคำก่อนหน้า แต่อ่านนิ่งเมื่อขึ้นต้นประโยค → สร้างเสียงแยกท่อนก่อนคำนี้แล้วต่อกัน (ดู tts.segments)
SPLIT_BEFORE: list[str] = [w for w in _pron.get("split_before", []) if isinstance(w, str) and w.strip()]
# คำที่ตัวถอดเสียงสายเข้าฟังเพี้ยนซ้ำๆ → คำที่ถูก (ดู stt_corrections.py)
_stt_fix = json.loads((_HERE / "flows" / "fitness_first" / "stt_corrections.json").read_text(encoding="utf-8"))
STT_CORRECTIONS: dict[str, str] = {
    wrong: right for wrong, right in _stt_fix.get("replace", {}).items()
    if isinstance(wrong, str) and isinstance(right, str) and wrong.strip() and right.strip()
}
# เว้นช่วงระหว่างท่อนที่ต่อกัน (มิลลิวินาที)
SPLIT_GAP_MS = int(_env("SPLIT_GAP_MS", "120"))


def backend_names() -> dict:  # inbound-llm patch
    """Which service answers each stage; used by the startup and per-turn log lines."""
    local_brain = BRAIN_MODE == "local"
    llm_local = (local_brain and LOCAL_BRAIN == "llm") or (not local_brain and INBOUND_LLM == "local")
    return {"stt": "local" if local_brain else "openrouter",
            "llm": "local-llm" if llm_local else ("rules" if local_brain else "openrouter"),
            "tts": TTS_PROVIDER}
