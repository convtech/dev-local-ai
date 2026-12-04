"""AI โทรออกชวนลูกค้าทดลองเล่นฟรีของ Fitness First: FastAGI (port 4573) + HTTP/SSE (port 8095)

flow ของสายที่ระบบโทรออกหาลูกค้า (dialplan รับสายแล้วเรียก agi://.../booking) ตามสคริปต์ "AI Outbound Script":
  ทักทายด้วยชื่อลูกค้า (ค้นจากเบอร์ในฐานข้อมูล leads) → เสนอสิทธิ์ทดลองฟรี: สนใจไหม
  → ความสนใจ (คลาส / Boditrax / เวท) → สาขา → วันนี้/พรุ่งนี้ → ช่วงเช้า/เย็น → ทวนยืนยัน → ขอบคุณ
  ทุกขั้น: [ถาม → อัดเสียง (ไม่มีเสียงติ๊ด) → LLM จัดคำตอบเข้าตัวเลือก] ฟังไม่ออก/ตอบนอกตัวเลือก พูดซ้ำได้ QUESTION_RETRIES ครั้ง
  ไม่สนใจ → ลาแล้วบันทึก declined · คุยไม่จบ (ไม่ได้ยิน/ไม่ยืนยัน/วางสาย/ระบบขัดข้อง) → บันทึก callback (ไม่โอนสาย)
"""
import array
import asyncio
import contextlib
import io
import logging
import math
import sqlite3
import uuid
import wave
from datetime import datetime
from pathlib import Path

from aiohttp import web

import booking
import brain
import config
import events
import inbound_live
import inbound_store
import leads
import outbound_queue
import phonetic
import qcrm_client
import retention
import script_data
import topics
import tts
from agi import AGI, Hangup

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("main")
logging.getLogger("aiohttp.access").setLevel(logging.WARNING)

DEFAULT_NAME = "คุณลูกค้า"  # ไม่พบเบอร์ในรายชื่อ — ยังโทรต่อได้ แต่เรียกชื่อไม่ได้
def intro_text(name: str) -> str:
    """ชื่อ AI ("ดิฉัน <AGENT_NAME> จาก ...") ว่าง = ไม่พูดชื่อ · อ่านชื่อแบรนด์/ชื่อ AI ตอนเรียก ไม่ใช่ตอน import"""
    agent_part = f" {config.AGENT_NAME}" if config.AGENT_NAME else ""
    return script_data.text("intro", name=name, brand=config.BRAND_NAME, agent_part=agent_part)


def offer_text(name: str) -> str:
    return script_data.text("offer", name=name)


def opening_text(name: str) -> str:
    """ประโยคเปิดสาย + ประโยคเสนอสิทธิ์ สร้างเป็นเสียงเดียวต่อเนื่อง (ผู้ใช้เลือกแบบ R2 หลังฟังเทียบ)
    แยก 2 ไฟล์เสียงแล้วต่อกัน แต่ละไฟล์จบด้วยน้ำเสียงจบประโยค ฟังเป็นหุ่นยนต์"""
    return f"{intro_text(name)}\n{offer_text(name)}"


def invite_text(name: str) -> str:
    return script_data.text("invite", name=name, brand=config.BRAND_NAME)


# ถ้อยคำที่ AI พูด อยู่ใน flows/fitness_first/script.json (ลำดับขั้นยังอยู่ที่ Call.flow ด้านล่าง)
Q_FOCUS = script_data.text("q_focus")
Q_BRANCH = script_data.text("q_branch")
Q_DAY = script_data.text("q_day")
Q_PERIOD = script_data.text("q_period")
THANKS = script_data.text("thanks")
BYE_DECLINED = script_data.text("bye_declined")
CLARIFY = script_data.text("clarify")
NOT_HEARD = script_data.text("not_heard")  # ตามด้วยคำถามเดิมเสมอ (ดู ask) — ไม่มีเสียงสัญญาณแล้ว ห้ามบอกให้รอ
ASK_AGAIN = script_data.text("ask_again")
PERIOD_PASSED = {p: script_data.text("period_passed", label=label) for p, label in booking.PERIODS.items()}
LATE_EVENING = script_data.text("late_evening", limit=booking.spoken_hour(config.EVENING_END_HOUR))
LATE_GIVE_UP = script_data.text("late_give_up")
GIVE_UP = script_data.text("give_up")
SYSTEM_ERROR = script_data.text("system_error")
HOLD = script_data.text("hold")
BRANCH_REASK = script_data.text("branch_reask")  # ถามสาขาใหม่แบบเปิด (ครั้งเดียว) เมื่อ: คำตอบรอบถามย้ำเสียงไม่สนับสนุน · สาขาที่ AI เลือกเสียงไม่รองรับเลย (brain.Heard.unsupported) · ลูกค้าเงียบ/ตอบไม่ชัดรอบถามย้ำ (ดู resolve_branch)


START_BRANCH = "branch"  # AI_START จาก dialplan: เริ่มที่คำถามสาขา (เบอร์ทดสอบ 5600 ไว้ไล่ทดสอบสาขาทีละสาย)


def has_speech(wav: bytes, min_sec: float | None = None, rms_threshold: int | None = None) -> bool:
    """เช็กว่ามีเสียงพูดจริงไหม — ถ้าส่งไฟล์เงียบไปให้ LLM มันจะแต่งประโยคขึ้นมาเอง (hallucinate)"""
    try:
        with wave.open(io.BytesIO(wav)) as w:
            if w.getsampwidth() != 2:
                return True
            rate = w.getframerate()
            samples = array.array("h", w.readframes(w.getnframes()))
    except (wave.Error, EOFError):
        return False
    min_sec = config.VAD_MIN_SPEECH_MS / 1000 if min_sec is None else min_sec
    rms_threshold = config.VAD_THRESHOLD if rms_threshold is None else rms_threshold
    frame = max(1, rate // 50)  # ช่วงละ 20ms
    loud = 0
    for i in range(0, len(samples) - frame + 1, frame):
        chunk = samples[i:i + frame]
        if math.sqrt(sum(s * s for s in chunk) / frame) > rms_threshold:
            loud += 1
    return loud * 0.02 >= min_sec


def audio_level(pcm: bytes) -> tuple[int, int]:
    samples = array.array("h", pcm[: len(pcm) // 2 * 2])
    if not samples:
        return 0, 0
    return max(abs(s) for s in samples), int(math.sqrt(sum(s * s for s in samples) / len(samples)))


def pcm_to_wav(pcm: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(pcm)
    return buf.getvalue()


class Declined(Exception):
    """ลูกค้าไม่สนใจ/ไม่สะดวก/ขอวางสาย"""

    def __init__(self, reason: str = "declined"):
        super().__init__(reason)
        self.reason = reason


class GiveUp(Exception):
    """คุยต่อไม่ได้ (ไม่ได้ยินเสียง ตอบนอกตัวเลือก ไม่ยืนยัน) — บันทึกให้เจ้าหน้าที่โทรกลับ"""

    def __init__(self, reason: str, farewell: str = ""):
        super().__init__(reason)
        self.reason = reason
        self.farewell = farewell  # ประโยคลาที่ใช้แทน GIVE_UP (ว่าง = ใช้ GIVE_UP)


class Call:
    def __init__(self, agi: AGI, callee: str, lead: leads.Lead | None, start: str = "", retry_line: str = "",
                 known_name: str = "", full_name: str = ""):
        self.agi = agi
        self.id = agi.env.get("agi_uniqueid", "?")
        self.callee = callee
        self.start = start  # "branch" = เบอร์ทดสอบ 5600: ข้ามขั้นแรกๆ เริ่มที่คำถามสาขา (dialplan ตั้ง AI_START)
        self.lead = lead
        # ชื่อจาก dialer (ข้อมูลของแคมเปญที่โทรอยู่) มาก่อนรายชื่อในเครื่อง
        self.name = leads.with_honorific(known_name) if known_name else (lead.call_name() if lead else DEFAULT_NAME)
        # ตั๋วเก็บชื่อเต็มให้เจ้าหน้าที่ใช้ (ที่ AI พูดคือ self.name ซึ่งอาจเป็นแค่ชื่อต้น)
        self.ticket_name = leads.with_honorific(full_name) if full_name else self.name
        self.retry_line = retry_line
        self.started_at = leads.now_iso()
        self.answers: dict[str, str] = {}  # interest / branch / visit_date / period เท่าที่ลูกค้าตอบแล้ว
        self.saved = False
        self.lines: list[str] = []  # บทสนทนาที่ขึ้นตั๋ว: "ระบบ: …" / "ลูกค้า: …"
        self.start_task: asyncio.Task | None = None  # ตั๋วเริ่มสาย ผลสายรอให้ส่งก่อนเสมอ
        self._turn = 0
        self.late_evening_warnings = 0  # ครั้งที่เตือนลูกค้าว่ารับนัดไม่เกิน EVENING_END_HOUR
        self.last_heard: brain.Heard | None = None  # คำตอบล่าสุดที่จับได้ (ask คืนแค่ตัวเลือก — ใช้ดู alternatives ของขั้นสาขา)
        self._prefetch: list[asyncio.Future] = []  # งานสร้างเสียงประโยคยืนยันล่วงหน้า (ดู prefetch_confirm)

    def publish(self, type_: str, **data) -> None:
        text = str(data.get("text") or "").strip()
        if text and type_ == "ai":
            self.lines.append(f"ระบบ: {text}")
        elif text and type_ == "caller":
            self.lines.append(f"ลูกค้า: {text}")
        events.publish(self.id, type_, callee=self.callee, **data)

    def save(self, result: str, reason: str = "") -> None:
        """บันทึกผลสายครั้งเดียว (เรียกซ้ำไม่ทำอะไร) — เขียนฐานข้อมูลไม่ได้ให้ log ชัดเจน ไม่ให้สายล้มกลางคัน"""
        if self.saved:
            return
        self.saved = True
        try:
            leads.save_call(self.id, self.callee, self.started_at, result, reason, **self.answers)
        except (sqlite3.Error, OSError) as e:
            log.error("[%s] บันทึกผลสายลงฐานข้อมูลไม่ได้ (result=%s reason=%s): %s", self.id, result, reason, e)
        self.publish("result", result=result, reason=reason, **self.answers)
        try:
            outbound_queue.note_result(self.callee, result)
        except (sqlite3.Error, OSError) as e:
            log.error("[%s] อัปเดตคิวโทรออกไม่ได้: %s", self.id, e)
        qcrm_client.schedule(qcrm_client.push_outbound_after(self, result))

    async def say(self, text: str) -> None:
        self.publish("ai", text=text)
        await self.play(text)

    async def play(self, text: str) -> None:
        """เล่นเสียงทีละชิ้นทันทีที่มี PCM พอหนึ่งชิ้น ระหว่างที่ส่วนที่เหลือยังถูกสร้าง"""
        pending = bytearray()
        step = tts.SLICE_BYTES
        async with contextlib.aclosing(tts.iter_pcm(text)) as stream:
            async for chunk in stream:
                pending.extend(chunk)
                while len(pending) >= step:
                    await self._play_slice(bytes(pending[:step]))
                    del pending[:step]
        if pending:
            await self._play_slice(bytes(pending))

    async def _play_slice(self, pcm: bytes) -> None:
        path = tts.write_slice(pcm)
        try:
            await self.agi.stream_file(path)
        finally:
            Path(path + ".wav").unlink(missing_ok=True)

    async def say_final(self, text: str) -> None:
        """ประโยคสุดท้ายก่อนวางสาย — เล่นความเงียบต่ออีก CLOSING_TAIL_SEC วินาที
        dialplan วางสายทันทีที่ AGI จบ ปลายสายจะได้ยินคำท้ายประโยค (ค่ะ/นะคะ) ไม่ครบถ้าไม่เว้นช่วงนี้"""
        await self.say(text)
        silence = tts.make_silence()
        for _ in range(math.ceil(config.CLOSING_TAIL_SEC / tts.SILENCE_SEC)):
            await self.agi.stream_file(silence)

    async def listen(self, turn: int) -> bytes:
        # เริ่มอัดทันทีที่ AI พูดจบ ไม่มีเสียงติ๊ด — ผู้ใช้ขอให้คุยเหมือนคนคุยกัน
        self.publish("listening")
        # RECORD FILE หยุดเมื่อเงียบ RECORD_SILENCE_SEC ตั้งแต่วินาทีแรก — ผู้โทรที่ยังไม่ทันเริ่มพูดจะโดนตัด
        # ถ้ายังไม่มีเสียงพูดจึงอัดต่อจนครบ LISTEN_START_SEC แล้วต่อเสียงทุกช่วงเข้าด้วยกัน
        loop = asyncio.get_running_loop()
        start = loop.time()
        pcm = b""
        part = 0
        while True:
            part += 1
            rec = config.REC_DIR / f"{self.id}-{turn}-{part}"
            t0 = loop.time()
            why = await self.agi.record_file(str(rec), config.RECORD_MAX_SEC, config.RECORD_SILENCE_SEC)
            seg = await self._read_recording(rec)
            pcm += seg
            wav = pcm_to_wav(pcm)
            waited = loop.time() - start
            peak, rms = audio_level(seg)
            log.info("[%s] รอบ %d ช่วง %d: อัด %.1f วิ (ไฟล์ %.1f วิ) peak=%d rms=%d หยุดเพราะ %s",
                     self.id, turn, part, loop.time() - t0, len(seg) / 16000, peak, rms, why)
            if has_speech(wav) or waited >= config.LISTEN_START_SEC or "dtmf" in why or part >= 8:
                break
            log.info("[%s] รอบ %d: ยังไม่มีเสียงพูดหลัง %.1f วิ — รอต่อ", self.id, turn, waited)
        return wav

    async def _read_recording(self, rec) -> bytes:
        # res_agi ของ Asterisk 11 ตอบ "200 result=" ก่อน ast_closestream() → header ของ wav ยังบอกความยาว 0
        # จึงรอให้ไฟล์เขียนเสร็จ แล้วอ่าน PCM หลัง header 44 byte เอง
        path = rec.parent / (rec.name + ".wav")  # ห้ามใช้ with_suffix: uniqueid มีจุด เช่น 1790579863.7-1-1
        size = -1
        for _ in range(10):
            await asyncio.sleep(0.05)
            if path.exists() and path.stat().st_size == size:
                break
            size = path.stat().st_size if path.exists() else -1
        if size <= 44:
            return b""
        pcm = path.read_bytes()[44:]
        return pcm[: len(pcm) // 2 * 2]

    async def think(self, wav: bytes, stage: str, question: str, ack: str = "", only: list[str] | None = None) -> brain.Heard:
        """ให้ LLM ฟังเสียง — ack = ไฟล์เสียงคำรับ เล่นทันทีหลังส่งเสียงให้ LLM (ไม่ทำให้ช้าลง)
        ระหว่างรอส่งความเงียบออกต่อเนื่อง (สายนอกบางผู้ให้บริการตัดสายถ้าฝั่งเราไม่ส่งเสียงเกิน ~9–10 วินาที)
        เกิน HOLD_AFTER_SEC พูด "ขอเวลาตรวจสอบสักครู่นะคะ" หนึ่งครั้ง ไม่ใช้เพลงรอสาย (MOH ร่วมกับ RECORD FILE เคยทำ Asterisk ล่ม)
        เกิน LLM_TIMEOUT_SEC → asyncio.TimeoutError"""
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        task = asyncio.ensure_future(brain.classify(wav, stage, question, only=only) if only else brain.classify(wav, stage, question))
        held = False
        try:
            await asyncio.sleep(0)  # ให้ task เริ่มก่อน — classify ที่เสร็จทันทีไม่ต้องเล่นความเงียบเลย
            if ack:
                try:
                    await self.play(ack)
                except Exception as e:
                    log.warning("[%s] สร้างเสียงคำรับ %r ไม่ได้ ข้ามไป: %s", self.id, ack, e)
            silence = tts.make_silence()
            while not task.done():
                elapsed = loop.time() - t0
                if elapsed >= config.LLM_TIMEOUT_SEC:
                    raise asyncio.TimeoutError(f"AI ไม่ตอบภายใน {config.LLM_TIMEOUT_SEC:g} วินาที")
                if not held and elapsed >= config.HOLD_AFTER_SEC:
                    held = True
                    await self.play(HOLD)
                else:
                    await self.agi.stream_file(silence)
            return task.result()
        finally:
            if not task.done():
                task.cancel()
            log.info("[%s] %s: AI คิด %.1f วิ%s", self.id, stage, loop.time() - t0, " (พูดขอเวลา)" if held else "")

    async def _ack(self) -> str:
        """ข้อความคำรับ เล่นแบบสตรีมระหว่างที่ LLM คิด สร้างเสียงไม่ได้ให้ข้ามใน think"""
        return config.ACK_TEXT or ""

    async def hear(self, stage: str, question: str, only: list[str] | None = None) -> brain.Heard | None:
        """ฟังลูกค้าหนึ่งรอบ → ผลจาก LLM หรือ None ถ้าไม่ได้ยินเสียงพูด"""
        self._turn += 1
        wav = await self.listen(self._turn)
        speech = has_speech(wav)
        log.info("[%s] %s (รอบ %d): มีเสียงพูด=%s", self.id, stage, self._turn, speech)
        if not speech:
            self.publish("caller", text="", silent=True)
            return None
        self.publish("thinking")
        h = await self.think(wav, stage, question, ack=await self._ack(), only=only)
        log.info("[%s] %s: %r → %s declined=%s", self.id, stage, h.transcript, h.answer, h.declined)
        if not h.transcript:
            self.publish("caller", text="", silent=True)
            return None
        self.publish("caller", text=h.transcript)
        return h

    async def ask(self, stage: str, question: str, spoken: str = "") -> str:
        """พูดคำถาม → ฟัง → คืนตัวเลือกที่ลูกค้าตอบ
        spoken = สิ่งที่พูดครั้งแรกถ้าต่างจากตัวคำถาม (เช่น ประโยคเปิดสาย + คำถาม รวมเป็นเสียงเดียว) — LLM ตัดสินคำตอบจาก question เสมอ
        ไม่ได้ยินเสียง/ตอบนอกตัวเลือก: พูดซ้ำเฉพาะคำถามได้ QUESTION_RETRIES ครั้ง แล้ว GiveUp · ลูกค้าบอกไม่สนใจ: Declined"""
        await self.say(spoken or question)
        for attempt in range(1 + config.QUESTION_RETRIES):
            h = await self.hear(stage, question)
            if h is None:
                reason, again = "not_heard", f"{NOT_HEARD} {question}"
            elif h.declined:
                raise Declined()
            elif h.answer != brain.UNCLEAR:
                self.last_heard = h
                return h.answer
            else:
                reason, again = "unclear", f"{CLARIFY} {question}"
            if attempt < config.QUESTION_RETRIES:
                await self.say(again)
        raise GiveUp(reason)

    async def resolve_branch(self, branch: str, may_reask: bool = True) -> str:
        """เสียงสาขากำกวมระหว่างหลายสาขา (phonetic.alternatives) → ถามลูกค้าย้ำว่าหมายถึงสาขาไหน แล้วฟังเฉพาะตัวเลือกเหล่านั้น
        ถามย้ำครั้งเดียว ไม่วนซ้ำ · ลูกค้าเงียบ/ตอบไม่ชัดรอบถามย้ำ = ถามสาขาใหม่แบบเปิดหนึ่งครั้ง (ไม่ใช้สาขาแรกเงียบๆ) ·
        ถ้ารอบถามสาขาใหม่นั้นยังไม่ชัด/ตรวจไม่ผ่าน ใช้สาขาที่เข้าใจของรอบนั้น (ด่านยืนยันท้ายสายยังกันนัดผิดสาขาอยู่)
        AI ถูกบีบให้เลือกจากตัวเลือก แม้ลูกค้าพูดสาขาอื่น (สายจริง: พูด "พรอมานาด" ตัวเลือกไม่มีสาขานี้ AI เลือกพระราม 9) —
        ถ้าถอดเสียงล้วนของคำตอบไม่สนับสนุนสาขาที่เลือก ถามสาขาใหม่แบบเปิดหนึ่งครั้ง (may_reask=False = รอบที่ถามเปิดแล้ว ไม่ถามซ้ำ)"""
        if may_reask and self.last_heard is not None and self.last_heard.unsupported:
            log.info("[%s] ถามสาขาใหม่แบบเปิด: เสียงล้วน %r ไม่สนับสนุน %s", self.id, self.last_heard.plain, branch)
            return await self._reask_branch_openly()
        alts = self.last_heard.alternatives if self.last_heard else []
        if not alts:
            return branch
        candidates = [branch, *alts]
        question = phonetic.clarify_text(candidates, config.BRANCH_BY_ID)
        log.info("[%s] ถามย้ำสาขา: %s", self.id, ",".join(candidates))
        await self.say(question)
        h = await self.hear(brain.STAGE_BRANCH, question, only=candidates)
        if h is not None and not h.declined and h.answer in candidates:
            if not h.plain or phonetic.confirms(h.plain, h.answer, candidates, config.BRANCHES):
                return h.answer  # plain ว่าง = ไม่มีหลักฐานเสียงให้ตรวจ ใช้ตามเดิม
            if may_reask:
                log.info("[%s] ถามสาขาใหม่แบบเปิด: ได้ยิน %r เลือก %s ตรวจเสียงไม่ผ่าน", self.id, h.plain, h.answer)
                return await self._reask_branch_openly()
        elif may_reask and (h is None or (h.answer == brain.UNCLEAR and not h.declined)):
            log.info("[%s] ถามสาขาใหม่แบบเปิด: ตอบรอบถามย้ำไม่ได้/ไม่ชัด", self.id)
            return await self._reask_branch_openly()
        return branch

    async def _reask_branch_openly(self) -> str:
        """ถามสาขาใหม่แบบเปิดไม่จำกัดตัวเลือก (ครั้งเดียว: ผลรอบนี้ผ่าน resolve_branch(may_reask=False)) ·
        ล็อกของผู้เรียกต้องไม่ขึ้นต้น "ถามย้ำสาขา: " — branch_report ใช้จับบรรทัดนั้นนับสายที่ถามย้ำ (ใช้ "ถามสาขาใหม่แบบเปิด: ")"""
        return await self.resolve_branch(await self.ask(brain.STAGE_BRANCH, Q_BRANCH, spoken=BRANCH_REASK), may_reask=False)

    def prefetch_confirm(self, branch: str, day: str, now: datetime) -> None:
        """เริ่มสร้างเสียงประโยคยืนยันของทุกช่วงเวลาที่ยังเลือกได้ ระหว่างที่ลูกค้ากำลังตอบช่วงเวลา
        ประโยคนี้มีชื่อ/สาขา/วัน สร้างล่วงหน้าตอนเริ่มสายไม่ได้ และเคยต้องสร้างสดหลังรู้ช่วงเวลา (ลูกค้าเงียบรอนาน) —
        สร้างเสร็จแล้วอยู่ใน cache ตอนยืนยันเล่นได้ทันที · สร้างไม่สำเร็จ ไม่กระทบสาย (ตอนพูดจริงจะสร้างสดเหมือนเดิม)"""
        visit = booking.visit_date(day, now.date())
        for period in booking.PERIODS:
            if booking.period_passed(day, period, now):
                continue
            task = asyncio.ensure_future(tts.ensure_verified(booking.confirm_text(self.name, branch, day, visit, period)))
            task.add_done_callback(self._prefetch_done)
            self._prefetch.append(task)

    def _prefetch_done(self, task: asyncio.Future) -> None:
        if not task.cancelled() and task.exception() is not None:
            log.warning("[%s] สร้างเสียงประโยคยืนยันล่วงหน้าไม่สำเร็จ (จะสร้างสดตอนพูด): %s", self.id, task.exception())

    def said_late_evening(self) -> bool:
        """คำตอบล่าสุดของลูกค้ามีเวลาเกินที่รับนัด (เกิน EVENING_END_HOUR) ไหม"""
        return self.last_heard is not None and booking.mentions_late_evening(self.last_heard.transcript)

    async def reject_late_evening(self) -> None:
        """เตือนว่ารับนัดไม่เกิน EVENING_END_HOUR · ลูกค้ายังขอเกินหลังถูกเตือนครบ LATE_EVENING_RETRIES ครั้ง = จบสายให้โทรกลับ"""
        self.late_evening_warnings += 1
        if self.late_evening_warnings > config.LATE_EVENING_RETRIES:
            raise GiveUp("late_evening", LATE_GIVE_UP)
        await self.say(LATE_EVENING)

    async def ask_day_period(self) -> tuple[str, str, datetime]:
        """ถามวัน + ช่วงเวลา — ช่วงของวันนี้ที่ผ่านไปแล้ว (เช่น วันนี้ช่วงเช้าตอนบ่าย) แจ้งแล้วถามใหม่ได้ DAY_ATTEMPTS ครั้ง"""
        for _ in range(config.DAY_ATTEMPTS):
            day = await self.ask(brain.STAGE_DAY, Q_DAY)
            if self.said_late_evening():
                await self.reject_late_evening()
                continue
            self.prefetch_confirm(self.answers["branch"], day, datetime.now(config.TZ))
            period = await self.ask(brain.STAGE_PERIOD, Q_PERIOD)
            if self.said_late_evening():
                await self.reject_late_evening()
                continue
            now = datetime.now(config.TZ)
            if not booking.period_passed(day, period, now):
                return day, period, now
            await self.say(PERIOD_PASSED[period])
        raise GiveUp("period_passed")

    async def flow(self) -> None:
        if self.retry_line:
            await self.say(self.retry_line)
        if self.start != START_BRANCH:
            if await self.ask(brain.STAGE_INTEREST, offer_text(self.name), spoken=opening_text(self.name)) == "no":
                raise Declined("not_interested")
            self.answers["interest"] = await self.ask(brain.STAGE_FOCUS, Q_FOCUS)
            await self.say(invite_text(self.name))
        for round_ in range(config.CONFIRM_ROUNDS):
            for key in ("branch", "visit_date", "period"):
                self.answers.pop(key, None)  # รอบใหม่ไม่ปนค่าจากรอบที่ลูกค้าไม่ยืนยัน
            branch = await self.resolve_branch(await self.ask(brain.STAGE_BRANCH, Q_BRANCH))
            self.answers["branch"] = branch
            if self.said_late_evening():  # พูดเวลาเกินมาพร้อมชื่อสาขา → เตือนแล้วถามวัน/ช่วงเวลาต่อ
                await self.reject_late_evening()
            while True:
                day, period, now = await self.ask_day_period()
                visit = booking.visit_date(day, now.date())
                self.answers["visit_date"], self.answers["period"] = visit.isoformat(), period
                answer = await self.ask(brain.STAGE_CONFIRM, booking.confirm_text(self.name, branch, day, visit, period))
                if not self.said_late_evening():
                    break
                await self.reject_late_evening()  # "ได้ แต่ขอสี่ทุ่ม" ไม่นับเป็นยืนยัน เลือกวัน/ช่วงเวลาใหม่
            if answer == "yes":
                self.save(leads.RESULT_CONFIRMED)
                await self.say_final(THANKS)
                self.publish("end", reason="confirmed")
                return
            if round_ + 1 < config.CONFIRM_ROUNDS:
                await self.say(ASK_AGAIN)
        raise GiveUp("not_confirmed")

    async def run(self) -> None:
        self.publish("start", known_lead=self.lead is not None)
        try:
            self.start_task = asyncio.get_running_loop().create_task(qcrm_client.push_outbound_started(self))
        except RuntimeError:
            log.warning("[%s] ไม่มี event loop เปิดตั๋วเริ่มสายไม่ได้", self.id)
        try:
            await self.flow()
        except Declined as e:
            self.save(leads.RESULT_DECLINED, e.reason)
            await self.say_final(BYE_DECLINED)
            self.publish("end", reason=e.reason)
        except GiveUp as e:
            self.save(leads.RESULT_CALLBACK, e.reason)
            await self.say_final(e.farewell or GIVE_UP)
            self.publish("end", reason=e.reason)
        except Hangup:
            # ลูกค้าวางสายก่อนจบ → เก็บเท่าที่ตอบแล้วให้เจ้าหน้าที่โทรกลับ (ถ้าบันทึกผลไปแล้วไม่ทำซ้ำ)
            self.save(leads.RESULT_CALLBACK, "hangup")
            raise
        except Exception as e:
            log.exception("[%s] flow error: %s", self.id, e)
            self.publish("error", message=str(e))
            self.save(leads.RESULT_CALLBACK, "system_error")
            await self.say_final(SYSTEM_ERROR)
        finally:
            for task in self._prefetch:
                task.cancel()  # สายจบก่อนใช้ ไม่ต้องสร้างเสียงต่อ


async def handle_booking(agi: AGI) -> None:
    # เบอร์ที่โทรออกไป: dialplan ตั้ง AI_CALLEE ไว้ ถ้าไม่มีใช้ callerid ของช่อง
    callee = await agi.get_variable("AI_CALLEE") or agi.env.get("agi_callerid", "")
    call_id = agi.env.get("agi_uniqueid", "?")
    try:
        lead = leads.find_lead(callee)
    except sqlite3.Error as e:
        log.error("[%s] ค้นรายชื่อลูกค้าไม่ได้ → ทักด้วย %r แทน: %s", call_id, DEFAULT_NAME, e)
        lead = None
    known_name = leads.clean_caller_name(await agi.get_variable("AI_NAME"))
    full_name = leads.clean_caller_name(await agi.get_variable("AI_FULL_NAME"))
    if lead is None and not known_name:
        log.warning("[%s] ไม่พบเบอร์นี้ในรายชื่อลูกค้า → ทักด้วย %r", call_id, DEFAULT_NAME)
    start = await agi.get_variable("AI_START")
    try:
        retry = outbound_queue.retry_line(callee)
    except (sqlite3.Error, OSError) as e:
        log.error("[%s] อ่านประโยคโทรซ้ำไม่ได้: %s", call_id, e)
        retry = ""
    await Call(agi, callee, lead, start=start if start == START_BRANCH else "", retry_line=retry,
               known_name=known_name, full_name=full_name).run()


async def handle_ended(agi: AGI) -> None:
    """dialplan เรียกจาก h extension ตอนสายวางสาย"""
    events.publish(agi.env.get("agi_uniqueid", "?"), "hangup", callee=await agi.get_variable("AI_CALLEE"))


async def handle_inbound_uuid(agi: AGI) -> None:
    """ตู้ Asterisk 18.26 ไม่มีฟังก์ชัน dialplan UUID() และไม่มี uuidgen
    สร้างที่นี่แล้วให้ AudioSocket ใช้ค่าเดียวกัน"""
    await agi.set_variable("AS_UUID", str(uuid.uuid4()))


def _upcoming_visit(phone: str, today) -> "inbound_store.Visit | None":
    with leads._tx() as conn:
        inbound_store.ensure_schema(conn)
        return inbound_store.upcoming_visit(conn, phone, today)


def _save_visit(visit) -> None:
    with leads._tx() as conn:
        inbound_store.ensure_schema(conn)
        inbound_store.save_visit(conn, visit)


async def handle_inbound_begin(agi: AGI) -> None:
    uuid = agi.env.get("agi_arg_1", "").strip()
    if not uuid:
        log.warning("inbound-begin: ไม่มี UUID ใน agi_arg_1")
        return
    raw_phone = agi.env.get("agi_callerid", "")
    call = inbound_live.begin_call(uuid, raw_phone)
    if not call.phone:
        log.info("inbound-begin [%s]: ไม่มีเบอร์ จึงไม่ดึงนัดของสายอื่น", uuid)
        return
    try:
        known = await asyncio.to_thread(leads.find_lead, call.phone)  # ฐานข้อมูลไม่รันบน event loop (ไม่งั้นเสียงสายอื่นกระตุก)
    except (sqlite3.Error, OSError) as e:
        log.error("inbound-begin [%s]: ค้นชื่อลูกค้าไม่ได้: %s", uuid, e)
        known = None
    if known is not None and known.name != inbound_live.DEFAULT_NAME:
        call.name = known.name
    today = datetime.now(config.TZ).date()
    confirmed = await qcrm_client.load_confirmed(call.phone)
    if confirmed is not None:
        visit = inbound_store.Visit(
            call.phone, "",
            qcrm_client.branch_id_for_label(confirmed.get("branch_label", "")),
            "", confirmed["visit_date"], confirmed["visit_time"], "",
        )
        # QCRM กรองนัดเก่าด้วยนาฬิกาของ PHP ซึ่งอาจเป็น UTC ตรวจซ้ำด้วยเวลาไทย
        if inbound_store.is_upcoming(visit, today):
            call.visit = visit
            log.info(
                "inbound-begin [%s]: นัดจาก QCRM %s %s เบอร์ %s",
                uuid, confirmed["visit_date"], confirmed["visit_time"], call.phone or "(ว่าง)",
            )
            return
    try:
        prev = await asyncio.to_thread(_upcoming_visit, call.phone, today)
        if prev is not None:
            call.visit = prev
            log.info("inbound-begin [%s]: พบนัด %s %s เบอร์ %s", uuid, prev.visit_date, prev.visit_time, call.phone or "(ว่าง)")
        else:
            log.info("inbound-begin [%s]: ไม่มีนัดที่ยังไม่ถึงวัน เบอร์ %s", uuid, call.phone or "(ว่าง)")
    except (sqlite3.Error, OSError) as e:
        log.error("inbound-begin [%s]: โหลดนัดล่าสุดไม่ได้: %s", uuid, e)


async def handle_inbound_after(agi: AGI) -> None:
    uuid = agi.env.get("agi_arg_1", "").strip()
    if not uuid:
        log.warning("inbound-after: ไม่มี UUID ใน agi_arg_1 — ไม่โอนสาย")
        return
    call = inbound_live.CALLS.get(uuid)
    if call is None:
        log.warning("inbound-after [%s]: ไม่พบสายในหน่วยความจำ", uuid)
        return
    inbound_live.finish_summary(call)
    await asyncio.to_thread(inbound_live.save_handoff_ticket, call)  # ฐานข้อมูลไม่รันบน event loop
    await asyncio.to_thread(inbound_live.save_lead, call)
    if inbound_live.booked_this_call(call):
        try:
            await asyncio.to_thread(_save_visit, call.visit)
        except (sqlite3.Error, OSError) as e:
            log.error("inbound-after [%s]: บันทึกนัดไม่ได้: %s", uuid, e)
    if not call.handoff:
        return
    target = inbound_live.transfer_target(config.INBOUND_AGENT_DIAL)
    if target:
        # ผู้โทรได้ยินเพลงรอระหว่างยิงตั๋ว ไม่ใช่ความเงียบ
        await agi.set_music(True)
    # ซ็อกเก็ตปิดโพสต์ตั๋วไปแล้วครั้งหนึ่ง ยิงซ้ำก่อนโอน เพราะ QCRM upsert ตาม call_id
    try:
        await inbound_live.publish_qcrm(call)
    except Exception as e:
        log.error("inbound-after [%s]: ส่งตั๋ว QCRM ซ้ำไม่ได้: %s", uuid, e)
    if not target:
        log.warning("ยังไม่ตั้ง INBOUND_AGENT_DIAL")
        return
    await agi.set_music(False)
    log.info("inbound-after [%s]: โอนสายไป %s", uuid, target)
    await agi.exec_app("Dial", inbound_live.transfer_dial_args(target, config.INBOUND_AGENT_DIAL_OPTS))
    status = await agi.get_variable("DIALSTATUS")
    log.info("inbound-after [%s]: ผลโอนสาย DIALSTATUS=%s", uuid, status or "(ว่าง)")
    if status == "ANSWER":
        return
    await _say_on_channel(agi, script_data.text("inbound_agent_busy"))


async def _say_on_channel(agi: AGI, text: str) -> None:
    """พูดบนช่องผู้โทรผ่าน AGI (หลังขา AudioSocket ปิดแล้ว) แล้วเว้นท้ายกันคำสุดท้ายขาด"""
    try:
        path = await tts.synthesize(text)
    except Exception as e:
        log.error("สร้างเสียง %r ไม่ได้: %s", text, e)
        return
    await agi.stream_file(path)
    silence = tts.make_silence()
    for _ in range(math.ceil(config.CLOSING_TAIL_SEC / tts.SILENCE_SEC)):
        await agi.stream_file(silence)


HANDLERS = {
    "booking": handle_booking,
    "ended": handle_ended,
    "inbound-uuid": handle_inbound_uuid,
    "inbound-begin": handle_inbound_begin,
    "inbound-after": handle_inbound_after,
}


async def on_agi(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    agi = AGI(reader, writer)
    try:
        await agi.read_env()
        handler = HANDLERS.get(agi.script)
        if handler is None:
            log.warning("ไม่รู้จัก AGI script %r", agi.script)
            return
        await handler(agi)
    except Hangup:
        call_id = agi.env.get("agi_uniqueid", "?")
        log.info("[%s] ผู้โทรวางสาย", call_id)
        events.publish(call_id, "hangup")
    except Exception:
        log.exception("AGI handler error")
    finally:
        await agi.close()


async def prewarm() -> None:
    """สร้างไฟล์เสียงประโยคตายตัวไว้ก่อน ผู้โทรจะได้ไม่ต้องรอ TTS (ประโยคที่มีชื่อลูกค้า/สาขา/วันที่ สร้างสดแล้ว cache)"""
    questions = [Q_FOCUS, Q_BRANCH, Q_DAY, Q_PERIOD]
    phrases = [THANKS, BYE_DECLINED, NOT_HEARD, ASK_AGAIN, GIVE_UP, SYSTEM_ERROR, HOLD, BRANCH_REASK, *([config.ACK_TEXT] if config.ACK_TEXT else []),
               script_data.text("inbound_handoff"), script_data.text("inbound_agent_busy"),
               topics.say("ask_slot"), topics.say("ask_visit_time"), topics.say("ask_visit_date"), topics.say("recall_end"),
               topics.say("ask_name"), topics.say("ask_name_retry"),
               *PERIOD_PASSED.values(), LATE_EVENING, LATE_GIVE_UP, *questions, *(f"{p} {q}" for p in (CLARIFY, NOT_HEARD) for q in questions)]
    for p in phrases:
        # ประโยคตายตัวได้ยินทุกสาย → พยายามให้เป็นเสียงหลักล้วนก่อน ค่อยยอมให้มีเสียงสำรองปน
        for attempt in range(6):
            try:
                await tts.synthesize(p, clean=attempt < 5)
                await tts.ensure_verified(p)  # ประโยคตายตัวได้ยินทุกสาย — ฟังทวนว่าอ่านตรง
                break
            except tts.MixedVoice:
                await asyncio.sleep(2 + attempt * 2)
            except Exception as e:
                log.warning("prewarm TTS ล้มเหลว (รอบ %d): %s", attempt + 1, e)
                await asyncio.sleep(2 + attempt * 2)


async def main() -> None:
    config.TTS_DIR.mkdir(parents=True, exist_ok=True)
    config.REC_DIR.mkdir(parents=True, exist_ok=True)
    # บนเครื่องจริง Asterisk รันเป็น user asterisk ต้องเขียนไฟล์อัดเสียงลง rec/ ได้
    for d in (config.AUDIO_DIR, config.TTS_DIR, config.REC_DIR):
        d.chmod(0o777)
    tts.make_beep()
    tts.make_silence()
    lead_count = len(leads.list_leads())  # เปิด/สร้างฐานข้อมูลตอนเริ่ม — เขียนไม่ได้ให้ล้มทันที ดีกว่าโทรไปแล้วผลหาย
    if config.BRAIN_MODE == "local":
        if not config.LOCAL_AI_URL:
            log.error("BRAIN_MODE=local แต่ยังไม่ได้ตั้ง LOCAL_AI_URL — ถอดเสียงไม่ได้ทั้งสายเข้าและสายออก")
        log.warning("BRAIN_MODE=local: สายเข้า/สายออกใช้บริการเสียงภายใน %s ล้วน (จับคำแทนโมเดลภาษา ไม่เรียก OpenRouter)", config.LOCAL_AI_URL)
    elif not config.OPENROUTER_API_KEY:
        log.error("ยังไม่ได้ตั้ง OPENROUTER_API_KEY — AI จะตอบไม่ได้ (ทุกสายจะถูกบันทึกเป็นรอโทรกลับ)")
    if not config.AGENT_NAME:
        log.warning("ยังไม่ได้ตั้ง AGENT_NAME — AI จะไม่พูดชื่อตัวเองตอนแนะนำตัว")

    agi_server = await asyncio.start_server(on_agi, config.AGI_HOST, config.AGI_PORT)
    audio_server = await asyncio.start_server(
        inbound_live.on_audiosocket, config.AUDIOSOCKET_HOST, config.AUDIOSOCKET_PORT,
    )
    runner = web.AppRunner(events.make_app())
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", config.HTTP_PORT).start()
    log.info(
        "FastAGI :%d  AudioSocket %s:%d  HTTP :%d  model=%s  tts=%s  สาขา %d แห่ง  ลูกค้าในรายชื่อ %d คน",
        config.AGI_PORT, config.AUDIOSOCKET_HOST, config.AUDIOSOCKET_PORT,
        config.HTTP_PORT, config.LLM_MODEL, events.tts_name(), len(config.BRANCHES), lead_count,
    )

    log.info("backends: stt=%(stt)s llm=%(llm)s tts=%(tts)s", config.backend_names())  # inbound-llm patch
    background = [asyncio.create_task(prewarm())]  # เก็บ reference ไว้ ไม่ให้ task ถูกเก็บกวาดกลางทาง
    if config.RETENTION_DAYS > 0:
        background.append(asyncio.create_task(retention.cleanup_loop()))
    else:
        log.warning("RETENTION_DAYS=0 — ไม่ลบเสียงลูกค้าที่อัดไว้และ cache เสียง AI อัตโนมัติ (ข้อมูลส่วนบุคคลจะสะสมเรื่อยๆ)")
    async with agi_server, audio_server:
        await asyncio.gather(agi_server.serve_forever(), audio_server.serve_forever())


if __name__ == "__main__":
    asyncio.run(main())
