"""สายเข้า Scenario 1 — สถานะสายในหน่วยความจำและตัวช่วยสรุปก่อนโอนเจ้าหน้าที่"""
from __future__ import annotations

import asyncio
import contextlib
import io
import logging
import re
import sqlite3
import time
import uuid
import wave
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

import audiosocket
import brain
import config
import emotion
import inbound_dialog
import inbound_store
import leads
import membership
import name_capture
import qcrm_client
import script_data
import stt_corrections
import topics
import tts
import turn_timing
from inbound_store import Visit

log = logging.getLogger("inbound_live")

PACKAGES = Path(__file__).resolve().parent / "flows" / "fitness_first" / "packages.json"
_OFFERS = membership.load_offers(PACKAGES)

CALLS: dict[str, LiveCall] = {}
DEFAULT_NAME = "คุณลูกค้า"
NAME_PHASE = "ask_name"  # ขั้นถามชื่อก่อนจบสาย (เบอร์ที่ยังไม่มีชื่อในระบบ)
# เฟรมเสียงที่ส่งห่างจากเฟรมก่อนหน้าเกินนี้ (ปกติห่าง 0.02 วินาที) นับเป็นเสียงสะดุด
LATE_FRAME_GAP_SEC = 0.06
# ความเงียบต่อท้ายประโยคโอนสาย กันคำท้าย (นะคะ) หายตอนปิดซ็อกเก็ต
_HANDOFF_TAIL_FRAMES = 15


@dataclass
class LiveCall:
    uuid: str
    phone: str
    name: str = ""
    lines: list[str] = field(default_factory=list)
    summary: str | None = None
    handoff: bool = False
    visit: Visit | None = None
    phase: str = "open"
    branch_id: str = ""
    package_id: str = ""
    misses: int = 0
    topic: str = ""
    slots: dict[str, str] = field(default_factory=dict)
    callback: bool = False
    partial_date: str = ""  # วัน/เวลาที่ลูกค้าบอกครบแค่ครึ่ง จำไว้ข้ามรอบจนจองได้
    partial_time: str = ""
    opening: str = ""  # คำทักทายที่ผู้โทรได้ยิน ใส่หัวบทสนทนาในตั๋ว (ไม่นับเป็นบรรทัดในสาย)
    mood: emotion.CallEmotion = field(default_factory=emotion.CallEmotion)  # อารมณ์ผู้โทรจากน้ำเสียงทุกประโยค (ใส่ในตั๋ว)
    # ถามชื่อ: ประโยคลา/ยืนยันที่ถูกเก็บไว้พูดหลังได้ชื่อ · ถามครั้งเดียวต่อสาย ถามซ้ำได้อีกครั้งเดียวถ้าฟังไม่ได้ชื่อ
    name_asked: bool = False
    name_tries: int = 0
    pending_end: inbound_dialog.Turn | None = None
    name_return_phase: str = ""


def call_key_from_uuid_payload(payload: bytes) -> str:
    """เฟรม UUID ของ Asterisk เป็น 16 ไบต์ตาม libuuid ไม่ใช่ข้อความ
    เทสต์และไคลเอนต์ที่ส่งข้อความมาในเฟรมยังใช้ข้อความนั้นเป็นคีย์ได้"""
    text = payload.decode("utf-8", "replace").strip().strip("\x00")
    if text in CALLS:
        return text
    if len(payload) == 16:
        return str(uuid.UUID(bytes=payload))
    return text


_STAMP = re.compile(r"^\d{2}:\d{2}:\d{2}\s*-\s*\d{2}:\d{2}:\d{2}$")


def _clean_transcript(text: str) -> str:
    """ตัดบรรทัดที่เป็นช่วงเวลาจากตัวถอดเสียง ทิ้งไว้จะถูกนำไปเลือกเครื่องมือ"""
    lines = [line.strip() for line in text.splitlines()]
    kept = [line for line in lines if line and not _STAMP.match(line)]
    return " ".join(kept)


def begin_call(uuid: str, raw_phone: str) -> LiveCall:
    phone = leads.normalize_phone(raw_phone)
    call = LiveCall(uuid=uuid, phone=phone)
    CALLS[uuid] = call
    return call


def note_turn(call: LiveCall, heard: str, turn: inbound_dialog.Turn) -> None:
    call.lines.append(f"ลูกค้า: {heard}")
    call.lines.append(f"ระบบ: {turn.say}")
    if turn.customer_name:
        call.name = turn.customer_name
    if turn.callback:
        call.callback = True
    # ไม่เข้าใจนับต่อเนื่อง เทิร์นที่ได้ข้อมูลใหม่เริ่มนับใหม่ (ทั้งสายสมัครสมาชิกและขั้นของหาย)
    call.misses = call.misses + 1 if turn.miss else 0
    if turn.guided:
        call.topic = turn.topic
        # ช่องของเรื่องที่ส่งกลับมาครบทุกช่อง (รวมช่องที่ล้างแล้ว เช่น ตัวเลือกสาขาที่ตอบแล้ว)
        call.slots = {key: value for key, value in turn.slots if value}
        if turn.branch_id:
            call.branch_id = turn.branch_id
        if turn.next_phase:
            call.phase = turn.next_phase
        if turn.handoff:
            call.handoff = True
        return
    if turn.handoff:
        call.handoff = True
    if turn.branch_id:
        call.branch_id = turn.branch_id
    if turn.package_id:
        call.package_id = turn.package_id
    call.partial_date = turn.partial_date or call.partial_date
    call.partial_time = turn.partial_time or call.partial_time
    if turn.next_phase:
        # ถามสาขาแล้ว: ขั้นถัดไปคือรอชื่อสาขา (ไม่ใช่ open ที่ต้องเดาเรื่องใหม่)
        call.phase = turn.next_phase
        return
    if turn.tool == "quote":
        call.phase = "quoted"
    elif inbound_dialog.apply_book(turn):
        call.phase = "booked"
        call.partial_date = call.partial_time = ""  # จองแล้ว ล้างครึ่งที่จำไว้
        call.visit = Visit(
            call.phone, call.uuid, turn.branch_id or call.branch_id, turn.package_id or call.package_id,
            turn.visit_date, turn.visit_time, "",
        )
    elif turn.tool == "recall":
        if call.visit is not None:
            call.branch_id = call.branch_id or call.visit.branch_id
            call.package_id = call.package_id or call.visit.package_id
    elif turn.tool == "none":
        if call.phase == "quoted":
            call.phase = "slot"
    elif call.phase == "quoted":
        call.phase = "slot"


def persist_call(call: LiveCall) -> None:
    """วางสายจาก Zoiper มักข้าม inbound-after เพราะ Asterisk กระโดดไป h
    บันทึกนัดและตั๋วตรงนี้ตอนซ็อกเก็ตปิด จึงเกิดก่อนขั้นตอนโอนสาย"""
    if call.handoff or _topic_keeps_case(call):
        save_handoff_ticket(call)
    save_lead(call)
    if not booked_this_call(call):
        return
    finish_summary(call)
    call.visit = Visit(
        call.visit.phone, call.visit.call_id, call.visit.branch_id, call.visit.package_id,
        call.visit.visit_date, call.visit.visit_time, call.summary or "",
    )
    try:
        with leads._tx() as conn:
            inbound_store.ensure_schema(conn)
            inbound_store.save_visit(conn, call.visit)
        log.info(
            "inbound [%s]: บันทึกนัด %s %s เบอร์ %s",
            call.uuid, call.visit.visit_date, call.visit.visit_time, call.phone or "(ว่าง)",
        )
    except (sqlite3.Error, OSError) as e:
        log.error("inbound [%s]: บันทึกนัดตอนวางสายไม่ได้: %s", call.uuid, e)


async def persist_call_async(call: LiveCall) -> None:
    """บันทึกสายลงฐานข้อมูลในเธรดแยก — sqlite commit/fsync บนดิสก์ช้าใช้เวลาหลายสิบ-ร้อยมิลลิวินาที
    ถ้ารันบน event loop เสียงของสายอื่นที่กำลังพูดอยู่ทุกสายจะหยุดชั่วขณะ (ได้ยินเป็นเสียงกระตุก)"""
    await asyncio.to_thread(persist_call, call)


def booked_this_call(call: LiveCall) -> bool:
    """นัดที่โหลดมาจากสายก่อน (sqlite หรือ QCRM) ใช้อ่านทวนเท่านั้น บันทึกซ้ำจะทับสรุปของสายเดิม"""
    return call.visit is not None and call.visit.call_id == call.uuid


def save_lead(call: LiveCall) -> None:
    """ผู้โทรเป็น lead ทุกสายที่มีเบอร์ ไม่เอาชื่อกลางไปทับชื่อจริงที่มีอยู่แล้ว"""
    if not call.phone:
        return
    try:
        existing = leads.find_lead(call.phone)
        if existing is not None and (not call.name or call.name == existing.name):
            return
        leads.upsert_lead(call.phone, call.name or DEFAULT_NAME)
    except (sqlite3.Error, OSError, ValueError) as e:
        log.error("inbound [%s]: บันทึก lead ไม่ได้: %s", call.uuid, e)


async def publish_qcrm(call: LiveCall) -> None:
    """ส่งสำเนาสายเข้าไปหน้าตั๋ว QCRM ทุกสาย แม้ไม่ได้โอน บอทไม่ยืนยันนัด"""
    await qcrm_client.flush_outbox()
    ai = None
    if _topic_keeps_case(call):
        ai = await _ai_case_fields(call, topics.catalog.get(call.topic))
    ticket = ticket_from_call(call, ai)
    # ข้อ 3 เป็นเคสของหาย ไม่แนบนัดเข้าชมไปกับตั๋ว ข้อ 1 ใส่นัดที่มีอยู่ให้เจ้าหน้าที่เห็น
    proposed = None if _topic_keeps_case(call) else _proposed_visit(call)
    await qcrm_client.post(qcrm_client.TICKET_PATH, {
        "call_id": call.uuid,
        "direction": "in",
        "phone": call.phone,
        "name": call.name,
        "transcript": ticket.transcript,
        "summary": ticket.summary,
        "branch_label": ticket.branch_label,
        "branch_key": call.branch_id,
        "package_spoken": ticket.package_label,
        "need": ticket.need,
        "call_result": _call_result(call),
        "lead_status": _lead_status(call),
        "proposed_appointment": proposed,
    })


def _lead_status(call: LiveCall) -> str:
    return "contacted" if call.lines or call.handoff else "lead"


def _transcript(call: LiveCall) -> str:
    """บทสนทนาในตั๋ว เริ่มจากคำทักทายที่ผู้โทรได้ยิน เจ้าหน้าที่จะเห็นว่าบอทพูดอะไรก่อน"""
    lines = [f"ระบบ: {call.opening}", *call.lines] if call.opening else list(call.lines)
    return "\n".join(lines)


def finish_summary(call: LiveCall) -> None:
    call.summary = " / ".join(
        line.removeprefix("ลูกค้า: ") for line in call.lines if line.startswith("ลูกค้า:")
    )


def _branch_label(branch_id: str) -> str:
    """ค่าว่างเมื่อยังไม่รู้สาขา — ข้อความ 'ยังไม่ระบุ' เป็นหน้าที่ของหน้าเว็บ ไม่ใส่ลงฐานข้อมูล"""
    if not branch_id:
        return ""
    named = config.BRANCH_BY_ID.get(branch_id, {}).get("name", "")
    if named:
        return named
    offer = _OFFERS.get(branch_id)
    return offer.spoken_name if offer is not None else branch_id


def _package_label(call: LiveCall, branch_id: str | None = None, package_id: str | None = None) -> str:
    branch_id = call.branch_id if branch_id is None else branch_id
    package_id = call.package_id if package_id is None else package_id
    offer = _OFFERS.get(branch_id)
    if offer is None:
        return ""
    if package_id:
        chosen = next((package.spoken for package in offer.packages if package.id == package_id), "")
        if chosen:
            return chosen
    if call.phase in ("quoted", "slot", "booked") or booked_this_call(call):
        return " และ ".join(package.spoken for package in offer.packages)
    return ""


def _known_visit(call: LiveCall):
    """นัดของสายนี้ รวมนัดที่โหลดจากสายก่อน ใช้แสดงในตั๋ว ไม่ใช้ตัดสินว่าจะบันทึกทับ"""
    visit = call.visit
    if visit is None or not visit.visit_date or not visit.visit_time:
        return None
    return visit


def _appointment_text(call: LiveCall) -> str:
    topic = topics.catalog.fallback_topic()
    visit = _known_visit(call)
    if visit is None:
        return topic.say("appointment_none")
    try:
        when = inbound_dialog.spoken_when(visit.visit_date)
    except ValueError:
        when = visit.visit_date
    return topic.say(
        "appointment_known",
        when=when,
        time=visit.visit_time,
        branch=_branch_label(visit.branch_id),
    )


def _proposed_visit(call: LiveCall):
    """ใส่นัดที่มีอยู่ลงตั๋วที่ส่ง ไม่ยิงยืนยันนัด และไม่ทับแถวของสายเดิม"""
    visit = _known_visit(call)
    if visit is None:
        return None
    return qcrm_client.proposal(
        _branch_name(visit.branch_id), visit.visit_date, visit.visit_time,
    )


def _customer_need(call: LiveCall) -> str:
    parts: list[str] = []
    if call.package_id or call.phase in ("quoted", "slot", "booked"):
        parts.append("สอบถามราคาและแพ็กเกจ")
    if call.handoff:
        parts.append("ต้องการคุยกับเจ้าหน้าที่")
    if call.callback:
        parts.append(topics.say("need_callback"))
    return " และ ".join(parts) or "ยังไม่ระบุ"


def _topic_keeps_case(call: LiveCall) -> bool:
    return topics.keeps_case(call.topic)


def _call_result(call: LiveCall) -> str:
    """เคสของหายคงผล lost_found แม้ต้องโทรกลับ (เคสอยู่ในคิวเจ้าหน้าที่อยู่แล้ว) สายอื่นที่ต้องโทรกลับใช้ callback ที่ QCRM รู้จัก"""
    result = topics.result_name(call.topic, call.handoff)
    if result == "completed" and call.callback:
        return "callback"
    return result


_SUMMARY_LIMITS = {"item": 80, "detail": 400, "overview": 400}


def _usable_summary(fields: object) -> dict[str, str] | None:
    """ผลจากโมเดลต้องเป็นข้อความทั้งสามช่อง ช่องของไม่ว่าง และไม่ยาวผิดปกติ ไม่งั้นไม่ใช้"""
    if not isinstance(fields, dict):
        return None
    clean: dict[str, str] = {}
    for key, limit in _SUMMARY_LIMITS.items():
        value = fields.get(key)
        if not isinstance(value, str) or len(value.strip()) > limit:
            return None
        clean[key] = value.strip()
    return clean if clean["item"] else None


async def _ai_case_fields(call: LiveCall, topic: topics.Topic) -> dict[str, str] | None:
    """สรุปเคสด้วยโมเดล ล้มเหลวหรือช้าเกินเวลาคืน None ให้ใช้เทมเพลตจากคำตอบที่เก็บไว้"""
    if not config.INBOUND_AI_SUMMARY or not call.lines or config.BRAIN_MODE == "local":
        return None  # โหมด local ไม่มีโมเดลสรุป ใช้เทมเพลตจากคำตอบที่เก็บไว้
    try:
        raw = await asyncio.wait_for(
            brain.case_summary_json(_transcript(call), topic.id), timeout=config.INBOUND_SUMMARY_TIMEOUT_SEC,
        )
    except asyncio.TimeoutError:
        log.warning("inbound [%s]: สรุปเคสด้วยโมเดลเกิน %s วินาที ใช้เทมเพลต", call.uuid, config.INBOUND_SUMMARY_TIMEOUT_SEC)
        return None
    except Exception as e:  # noqa: BLE001 — สรุปไม่ได้ต้องไม่ทำให้ตั๋วหาย
        log.warning("inbound [%s]: สรุปเคสด้วยโมเดลไม่ได้ ใช้เทมเพลต: %s", call.uuid, e)
        return None
    fields = _usable_summary(raw)
    if fields is None:
        log.warning("inbound [%s]: ผลสรุปจากโมเดลใช้ไม่ได้ ใช้เทมเพลต", call.uuid)
    return fields


def _case_ticket(call: LiveCall, topic: topics.Topic, ai: dict[str, str] | None = None) -> inbound_store.Ticket:
    """ข้อ 3: ของ สาขา รายละเอียด ไม่ดึงแพ็กเกจหรือนัดเข้าชมของสายสมัครสมาชิกมาปน
    ai = ผลสรุปจากโมเดล (มีเมื่อสรุปสำเร็จ) ไม่งั้นใช้คำตอบที่เก็บไว้ทีละขั้น"""
    branch = _branch_label(call.branch_id)
    item = ai["item"] if ai else call.slots.get("item", "")
    detail = ai["detail"] if ai else call.slots.get("detail", "")
    need = topic.say("need_line", item=item, branch=branch, detail=detail)
    summary = topic.render({
        "branch": branch, "item": item, "detail": detail, "notes": detail,
        "name": call.name, "phone": call.phone, "overview": ai["overview"] if ai else "",
    })
    return inbound_store.Ticket(
        0, call.uuid, call.phone, call.name, branch, item, need, summary, _transcript(call),
    )


def _membership_ticket(call: LiveCall, topic: topics.Topic) -> inbound_store.Ticket:
    """ข้อ 1: สาขา แพ็กเกจ ความต้องการ และนัดที่มีอยู่แล้ว"""
    # สาขาและแพ็กเกจจากนัดเดิมเอามาแสดงได้ แต่ไม่แก้สถานะของสาย ไม่งั้นความต้องการจะอ้างว่าถามราคาทั้งที่สายนี้ไม่ได้ถาม
    # และสร้างตั๋วซ้ำแล้วได้ผลไม่เหมือนเดิม
    branch_id = call.branch_id or (call.visit.branch_id if call.visit is not None else "")
    package_id = call.package_id or (call.visit.package_id if call.visit is not None else "")
    branch = _branch_label(branch_id)
    package = _package_label(call, branch_id, package_id)
    need = _customer_need(call)
    offer = _OFFERS.get(branch_id)
    tier_name = offer.tier_spoken if offer is not None and (branch or package) else ""
    summary = topic.render({
        "branch": branch, "package": package, "asset": package, "need": need,
        "tier": tier_name, "name": call.name, "phone": call.phone, "notes": "",
        "appointment": _appointment_text(call),
    })
    return inbound_store.Ticket(
        0, call.uuid, call.phone, call.name, branch, package, need, summary, _transcript(call),
    )


def ticket_from_call(call: LiveCall, ai: dict[str, str] | None = None) -> inbound_store.Ticket:
    topic = topics.catalog.get(call.topic or topics.catalog.fallback)
    ticket = _case_ticket(call, topic, ai) if topic.case else _membership_ticket(call, topic)
    line = call.mood.summary_line()
    if line:
        # อารมณ์ผู้โทรจากน้ำเสียง: บรรทัดท้ายสรุป หน้าตั๋วใน QCRM อ่านป้ายจากบรรทัดนี้ (แจ้งเตือนอย่างเดียว)
        ticket = replace(ticket, summary=f"{ticket.summary}\n{line}".strip())
    return ticket


def save_handoff_ticket(call: LiveCall) -> None:
    """ตั๋วบนเว็บให้เจ้าหน้าที่อ่านก่อนรับสาย หนึ่งสายหนึ่งใบ อัปเดตได้"""
    if not call.handoff and not _topic_keeps_case(call):
        return
    try:
        with leads._tx() as conn:
            inbound_store.ensure_schema(conn)
            ticket_id = inbound_store.save_ticket(conn, ticket_from_call(call))
        log.info("inbound [%s]: เปิดตั๋ว #%s ที่ /inbound/ticket?id=%s", call.uuid, ticket_id, ticket_id)
    except (sqlite3.Error, OSError) as e:
        log.error("inbound [%s]: เปิดตั๋วไม่ได้: %s", call.uuid, e)


def transfer_target(dial: str) -> str:
    return dial.strip()


def transfer_dial_args(target: str, opts: str) -> str:
    """อาร์กิวเมนต์ของ Dial: ปลายทาง,เวลารอ,ตัวเลือก — opts ว่างได้"""
    opts = opts.strip().strip(",")
    return f"{target},{opts}" if opts else target


def _pcm_to_wav(pcm: bytes) -> bytes:
    rate = config.INBOUND_STT_RATE
    samples = pcm
    if config.INBOUND_STT_NORMALIZE:
        samples = audiosocket.normalize(samples)
    if rate == 16000:
        samples = audiosocket.upsample_2x(samples)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(samples)
    return buf.getvalue()


def _maybe_save_wav(call: LiveCall, wav: bytes) -> None:
    folder = (config.INBOUND_SAVE_WAV_DIR or "").strip()
    if not folder:
        return
    path = Path(folder)
    try:
        path.mkdir(parents=True, exist_ok=True)
        (path / f"{call.uuid}-{int(time.time() * 1000)}.wav").write_bytes(wav)
    except OSError as e:
        log.warning("inbound [%s]: เก็บ wav ไม่ได้: %s", call.uuid, e)


def _branch_name(branch_id: str) -> str:
    return config.BRANCH_BY_ID.get(branch_id, {}).get("name", branch_id)


def _wav_pcm(path_no_ext: str) -> bytes:
    with wave.open(path_no_ext + ".wav", "rb") as w:
        return w.readframes(w.getnframes())


def _ear() -> audiosocket.Utterance:
    frames = max(1, round(config.INBOUND_SILENCE_SEC / audiosocket.FRAME_SEC))
    preroll = max(0, round(config.INBOUND_PREROLL_MS / 1000 / audiosocket.FRAME_SEC))
    min_speech = max(1, round(config.INBOUND_MIN_SPEECH_MS / 1000 / audiosocket.FRAME_SEC))
    max_frames = max(0, round(config.INBOUND_MAX_SPEECH_SEC / audiosocket.FRAME_SEC))
    barge_frames = max(1, round(config.INBOUND_BARGE_MS / 1000 / audiosocket.FRAME_SEC))
    return audiosocket.Utterance(
        barge_rms=config.INBOUND_BARGE_RMS,
        barge_frames=barge_frames,
        silence_frames=frames,
        codec=config.AUDIOSOCKET_INBOUND_CODEC,
        speech_rms=config.INBOUND_SPEECH_RMS,
        preroll_frames=preroll,
        min_speech_frames=min_speech,
        max_frames=max_frames,
    )


_SILENT_FRAME = audiosocket.encode(audiosocket.KIND_AUDIO, bytes(audiosocket.FRAME_BYTES))


async def _read_while_busy(reader: asyncio.StreamReader, buffer: bytearray, writer: asyncio.StreamWriter | None = None) -> None:
    """อ่านซ็อกเก็ตต่อระหว่างถอดเสียงและรอโมเดล · มี writer = ตอบทุกเฟรมเสียงที่ได้รับด้วยเฟรมเงียบ (INBOUND_KEEPALIVE_SILENCE)
    ช่อง Dial(AudioSocket) ส่งเสียงเข้ากับรับเสียงออกในเธรดเดียวกัน ถ้าไม่รับช่วงนี้
    Asterisk จะค้างตอนส่ง แล้วไม่เอาคำตอบไปให้ผู้โทร"""
    pos = 0
    while True:
        data = await reader.read(4096)
        if not data:
            return
        buffer.extend(data)
        wrote = False
        while (parsed := audiosocket.read_frame(bytes(buffer), pos)) is not None:
            kind, _payload, pos = parsed
            if writer is not None and kind == audiosocket.KIND_AUDIO and config.INBOUND_KEEPALIVE_SILENCE:
                writer.write(_SILENT_FRAME)
                wrote = True
        if wrote:
            await writer.drain()


async def _discard_audio_already_waiting(reader: asyncio.StreamReader, buffer: bytearray) -> None:
    """เสียงที่เข้ามาระหว่างรอถอดเสียงและรอโมเดลอยู่ในบัฟเฟอร์แล้ว ไม่ใช่การพูดแทรก
    ถ้าเอาไปนับจะตัดคำตอบทิ้งก่อนผู้โทรได้ยิน"""
    queued = getattr(reader, "_buffer", None)
    if queued:
        buffer.extend(bytes(queued))
        del queued[:]
    offset = 0
    while True:
        parsed = audiosocket.read_frame(bytes(buffer), offset)
        if parsed is None:
            break
        kind, _payload, offset = parsed
        if kind == audiosocket.KIND_HANGUP:
            raise asyncio.CancelledError("hangup")
    if offset:
        del buffer[:offset]


async def _play_tts(
    writer: asyncio.StreamWriter,
    utterance: audiosocket.Utterance,
    reader: asyncio.StreamReader,
    buffer: bytearray,
    text: str,
    allow_barge: bool = True,
    tail_frames: int = 0,
    clock: turn_timing.TurnClock | None = None,
) -> None:
    """ส่งเสียง TTS ทีละเฟรมทันทีที่ PCM มาถึง หยุดเมื่อผู้โทรพูดแทรก ถ้า allow_barge เป็นเท็จจะอ่านเสียงทิ้งเพื่อไม่ให้ซ็อกเก็ตค้าง"""
    await _discard_audio_already_waiting(reader, buffer)
    utterance.playing = True
    if clock is not None:
        clock.play_started()
    deadline = time.monotonic()
    pending = b""
    sent = 0
    finished = False
    last_emit: float | None = None
    max_gap = 0.0
    late_frames = 0
    max_tts_wait = 0.0  # รอเสียงท่อนถัดไปจาก TTS นานสุดหลังเริ่มพูดแล้ว

    async def emit(frame: bytes) -> bool:
        nonlocal deadline, sent, last_emit, max_gap, late_frames
        try:
            writer.write(audiosocket.encode(audiosocket.KIND_AUDIO, frame))
            await writer.drain()
        except (ConnectionResetError, BrokenPipeError):
            log.info("inbound: ปลายสายปิดระหว่างส่งเสียง")
            return False
        sent += 1
        now = time.monotonic()
        if last_emit is not None:
            gap = now - last_emit
            max_gap = max(max_gap, gap)
            if gap > LATE_FRAME_GAP_SEC:
                late_frames += 1
        last_emit = now
        if clock is not None:
            clock.first_audio()
        # TTS สดอาจสะดุดกลางประโยค ถ้า deadline ตกหลังนาฬิกาจะไม่มีการหน่วง แล้วเฟรมถูกอัดออกเป็นชุดจนผู้โทรได้ยินเสียงเร็ว
        # จึงดึง deadline กลับมาที่เวลาปัจจุบันก่อนบวก 1 เฟรมเสมอ
        deadline = max(deadline, time.monotonic()) + audiosocket.FRAME_SEC
        remaining = deadline - time.monotonic()
        extra = b""
        if type(reader) is not asyncio.StreamReader and not allow_barge:
            if remaining > 0:
                await asyncio.sleep(remaining)
        elif remaining > 0:
            try:
                extra = await asyncio.wait_for(reader.read(4096), timeout=remaining)
            except asyncio.TimeoutError:
                extra = b""
            if not extra and reader.at_eof():
                # ปลายสายปิดซ็อกเก็ตเอง (ผู้โทรวางสายหรือ Asterisk ตัดขา) ไม่ใช่บอทตัด บันทึกไว้แยกจากกรณีอื่นที่ทำให้เสียงถูกตัด
                log.info("inbound: ปลายสายปิดซ็อกเก็ตระหว่างบอทพูด (ผู้โทรวางสาย) หลังส่งไป %s เฟรม", sent)
                raise asyncio.CancelledError("hangup")
        if extra:
            buffer.extend(extra)
            if not allow_barge:
                await _drop_parsed_frames(buffer)
            else:
                await _drain_barge(buffer, utterance)
                if not utterance.playing:
                    log.info("inbound: หยุดพูดเพราะผู้โทรพูดแทรก (ระดับเสียง %s)", utterance.level)
                    return False
        return True

    # บอกว่าเสียงเล่นจบครบหรือถูกตัดตอนไหน ไว้ไล่เคสประโยคขาดกลางคำ
    try:
        waiting_since = time.monotonic()
        async with contextlib.aclosing(tts.iter_pcm(text)) as stream:
            async for piece in stream:
                if sent:  # ก่อนเฟรมแรกคือเวลารอ TTS ก่อนเริ่มพูด (นับในเวลาเทิร์น) ไม่ใช่เสียงสะดุด
                    max_tts_wait = max(max_tts_wait, time.monotonic() - waiting_since)
                if not utterance.playing:
                    return
                pending += piece
                while len(pending) >= audiosocket.FRAME_BYTES and utterance.playing:
                    frame = pending[:audiosocket.FRAME_BYTES]
                    pending = pending[audiosocket.FRAME_BYTES:]
                    if not await emit(frame):
                        return
                waiting_since = time.monotonic()
        if utterance.playing and pending:
            if not await emit(pending.ljust(audiosocket.FRAME_BYTES, b"\x00")):
                return
        for _ in range(tail_frames):
            if not utterance.playing or not await emit(bytes(audiosocket.FRAME_BYTES)):
                return
        finished = True
        utterance.playing = False
    finally:
        seconds = sent * audiosocket.FRAME_SEC
        if finished:
            log.info("inbound: เล่นเสียงจบครบ %s เฟรม (%.1f วินาที)", sent, seconds)
        else:
            log.info("inbound: เล่นเสียงถูกตัด หลังส่งไป %s เฟรม (%.1f วินาที)", sent, seconds)
        if late_frames:  # ช่องว่างสูงสุด vs รอ TTS สูงสุด: ใกล้กัน = ต้นเหตุคือ TTS ช้ากลางประโยค · ช่องว่างสูงแต่รอ TTS ต่ำ = ตัวบอท/เครื่องถูกแย่งทรัพยากร
            log.info("inbound: เสียงสะดุด ช่องว่างสูงสุด=%.0fms รอ TTS สูงสุด=%.0fms เฟรมมาช้า=%d จาก %d เฟรม",
                     max_gap * 1000, max_tts_wait * 1000, late_frames, sent)


async def _drop_parsed_frames(buffer: bytearray) -> None:
    offset = 0
    while True:
        parsed = audiosocket.read_frame(bytes(buffer), offset)
        if parsed is None:
            break
        kind, _payload, offset = parsed
        if kind == audiosocket.KIND_HANGUP:
            raise asyncio.CancelledError("hangup")
    if offset:
        del buffer[:offset]


async def _drain_barge(buffer: bytearray, utterance: audiosocket.Utterance) -> None:
    offset = 0
    while True:
        parsed = audiosocket.read_frame(bytes(buffer), offset)
        if parsed is None:
            break
        kind, payload, offset = parsed
        if kind == audiosocket.KIND_AUDIO:
            state = utterance.feed(payload)
            if state == "collecting" and utterance.playing:
                utterance.playing = False
                return
        elif kind == audiosocket.KIND_HANGUP:
            raise asyncio.CancelledError("hangup")
    if offset:
        del buffer[:offset]


async def _handle_endpoint(
    writer: asyncio.StreamWriter,
    utterance: audiosocket.Utterance,
    reader: asyncio.StreamReader,
    buffer: bytearray,
    call: LiveCall,
) -> bool:
    """ถอดเสียง → ตัดสิน → พูด — คืน True ถ้าควรปิดซ็อกเก็ต (handoff)"""
    clock = turn_timing.TurnClock()
    wav = _pcm_to_wav(utterance.pcm)
    _maybe_save_wav(call, wav)
    reader_task = asyncio.create_task(_read_while_busy(reader, buffer, writer))
    try:
        brain.clear_emotion()
        with clock.stage("stt"):
            heard = await brain.transcribe_thai(wav, phase=call.phase)
        transcript = _clean_transcript(heard.strip())
        transcript = inbound_dialog.strip_stt_tags(transcript)
        if inbound_dialog.is_blank_stt(transcript):
            transcript = ""
        reading = brain.last_emotion() if transcript else None
        if reading is not None:
            call.mood.note(reading)
            log.info("inbound [%s]: อารมณ์จากน้ำเสียง %s ระดับ %s", call.uuid, reading.label, reading.level)
        corrected = stt_corrections.apply(transcript)
        if corrected != transcript:
            log.info("inbound [%s]: แก้คำถอดเสียง %r → %r", call.uuid, transcript, corrected)
            transcript = corrected
        now = datetime.now(config.TZ)
        today = now.date()
        if call.phase == NAME_PHASE or not transcript or inbound_dialog.in_guided_topic(transcript, call.phase):
            if not transcript:
                log.info("inbound [%s]: ถอดเสียงว่าง — ถามใหม่", call.uuid)
            raw_json = "{}"
        else:
            with clock.stage("decide"):
                raw_json = await brain.inbound_tool_json(
                    transcript, call.visit is not None, today, _OFFERS, call.phase,
                )
    finally:
        reader_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await reader_task
    asking_name = False
    if call.phase == NAME_PHASE:
        turn = _name_answer_turn(call, transcript)
    else:
        turn = inbound_dialog.decide(
            raw_json, _OFFERS, call.visit, today, _branch_name, heard=transcript,
            phase=call.phase, known_branch=call.branch_id, now=now, misses=call.misses,
            slots=call.slots, partial_date=call.partial_date, partial_time=call.partial_time,
        )
        if _should_ask_name(call, turn):
            turn = _ask_name_turn(call, turn)
            asking_name = True
    note_turn(call, transcript, turn)
    if asking_name:
        call.name_return_phase = call.phase
        call.phase = NAME_PHASE
    elif call.phase == NAME_PHASE and call.pending_end is None:
        call.phase = call.name_return_phase or "done"  # ได้ชื่อ/เลิกถามแล้ว กลับขั้นเดิมก่อนพูดประโยคลา
    log.info(
        "inbound [%s]: ได้ยิน %r → phase=%s tool=%s พูด %r",
        call.uuid, transcript, call.phase, turn.tool, turn.say,
    )
    if turn.handoff or turn.end:
        # ประโยคโอนสาย/ประโยคลาต้องจบครบก่อนปิดขา AudioSocket ผู้โทรพูดแทรกก็ไม่หยุด
        # ไม่โอน: dialplan ไป inbound-after ซึ่งคืนทันทีเมื่อไม่ใช่ handoff แล้ว Hangup
        await _play_tts(
            writer, utterance, reader, buffer, turn.say,
            allow_barge=False, tail_frames=_HANDOFF_TAIL_FRAMES, clock=clock,
        )
        log.info("inbound [%s]: %s", call.uuid, clock.line())
        log.info(
            "inbound [%s]: พูดประโยค%sจบ ปิดขา AudioSocket", call.uuid, "โอนสาย" if turn.handoff else "ลา",
        )
        return True
    await _play_tts(writer, utterance, reader, buffer, turn.say, clock=clock)
    log.info("inbound [%s]: %s", call.uuid, clock.line())
    return False


def _should_ask_name(call: LiveCall, turn: inbound_dialog.Turn) -> bool:
    """สายที่กำลังจะจบตามปกติ (จองนัดแล้ว/บันทึกเรื่องของหายแล้ว) แต่เบอร์นี้ยังไม่มีชื่อในระบบ → ถามชื่อก่อนวางสาย
    ไม่ถามตอนโอนสาย/ให้โทรกลับ/ไม่เข้าใจ และไม่ถามตอนอ่านนัดเดิมให้ฟัง (ลูกค้าต้องการข้อมูลก่อน) · ถามครั้งเดียวต่อสาย"""
    return bool(
        config.INBOUND_ASK_NAME and call.phone and not call.name_asked
        and (not call.name or call.name == DEFAULT_NAME)
        and turn.end and not turn.handoff and not turn.callback and not turn.miss and turn.tool != "recall"
    )


def _ask_name_turn(call: LiveCall, turn: inbound_dialog.Turn) -> inbound_dialog.Turn:
    call.pending_end = turn  # ประโยคลาเดิมเก็บไว้พูดหลังได้ชื่อ
    call.name_asked = True
    return inbound_dialog.Turn(
        say=topics.say("ask_name"), tool="none", branch_id=turn.branch_id, package_id=turn.package_id,
        customer_name="", visit_date="", visit_time="", handoff=False,
    )


def _name_answer_turn(call: LiveCall, transcript: str) -> inbound_dialog.Turn:
    """คำตอบของ "ขออนุญาตทราบชื่อ": ได้ชื่อ/ปฏิเสธ/ฟังไม่ได้อีกรอบ → พูดประโยคลาเดิมแล้ววางสาย · ฟังไม่ได้ครั้งแรก → ถามซ้ำหนึ่งครั้ง"""
    pending = call.pending_end
    if pending is None:  # ไม่ควรเกิด: ไม่มีประโยคลาค้างอยู่ ปิดสายแบบสุภาพ
        return inbound_dialog.Turn(
            say=topics.say("recall_end"), tool="none", branch_id=call.branch_id, package_id=call.package_id,
            customer_name="", visit_date="", visit_time="", handoff=False, end=True,
        )
    name = name_capture.extract_name(transcript)
    if not name and not name_capture.declined(transcript) and call.name_tries < 1:
        call.name_tries += 1
        return inbound_dialog.Turn(
            say=topics.say("ask_name_retry"), tool="none", branch_id=pending.branch_id, package_id=pending.package_id,
            customer_name="", visit_date="", visit_time="", handoff=False,
        )
    call.pending_end = None
    return replace(pending, customer_name=name or pending.customer_name)


_AUDIO_STATS: dict[str, dict] = {}


def _note_audio(call: LiveCall, payload: bytes, state: str) -> None:
    """สรุปเสียงขาเข้าทุก 5 วินาที ใช้ไล่ว่าเสียงผู้โทรมาถึงบอทและดังพอให้จับว่าพูดไหม"""
    stats = _AUDIO_STATS.setdefault(call.uuid, {"frames": 0, "sizes": set(), "peak": 0, "loud": 0, "states": set()})
    stats["frames"] += 1
    stats["sizes"].add(len(payload))
    payload = audiosocket.to_slin(payload)
    level = audiosocket.audioop.rms(payload[:audiosocket.FRAME_BYTES], 2) if len(payload) >= 2 else 0
    stats["peak"] = max(stats["peak"], level)
    if level >= 500:
        stats["loud"] += 1
    stats["states"].add(state)
    if stats["frames"] % 250 == 0:
        log.info(
            "inbound [%s]: เสียงเข้า %s เฟรม ขนาด %s ดังสุด %s เฟรมดัง %s สถานะ %s",
            call.uuid, stats["frames"], sorted(stats["sizes"]), stats["peak"], stats["loud"], sorted(stats["states"]),
        )
        stats.update(sizes=set(), peak=0, loud=0, states=set())


async def on_audiosocket(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    buffer = bytearray()
    call: LiveCall | None = None
    utterance = _ear()
    try:
        while True:
            data = await reader.read(4096)
            if not data:
                break
            buffer.extend(data)
            frame_offset = 0
            while True:
                parsed = audiosocket.read_frame(bytes(buffer), frame_offset)
                if parsed is None:
                    break
                kind, payload, frame_offset = parsed
                if kind == audiosocket.KIND_UUID and call is None:
                    uuid = call_key_from_uuid_payload(payload)
                    call = CALLS.get(uuid)
                    if call is None:
                        log.warning("AudioSocket: ไม่พบสาย uuid=%s", uuid)
                        continue
                    log.info("inbound [%s]: ทักทาย", call.uuid)
                    # ตัวช่วยเล่นเสียงอ่านต่อจาก buffer เดียวกัน ตัดเฟรมที่อ่านแล้วออกก่อน ไม่งั้นเฟรมเหลื่อม
                    del buffer[:frame_offset]
                    frame_offset = 0
                    call.opening = topics.catalog.fallback_topic().say("greeting")
                    await _play_tts(writer, utterance, reader, buffer, call.opening, allow_barge=False)
                    continue
                if call is None:
                    continue
                if kind == audiosocket.KIND_HANGUP:
                    return
                if kind == audiosocket.KIND_AUDIO:
                    state = utterance.feed(payload)
                    _note_audio(call, payload, state)
                    if config.INBOUND_KEEPALIVE_SILENCE:
                        writer.write(_SILENT_FRAME)  # บอทไม่ได้พูดอยู่ — ส่งเสียงเงียบออกต่อเนื่อง ไม่ให้ตู้ต้นทางนับว่าเสียงขาดแล้วตัดสาย
                    if state == "noise":
                        log.info("inbound [%s]: เสียงสั้นเกิน — ไม่ถอดเสียง", call.uuid)
                        utterance = _ear()
                        continue
                    if state == "endpoint":
                        del buffer[:frame_offset]
                        frame_offset = 0
                        if await _handle_endpoint(writer, utterance, reader, buffer, call):
                            return
                        utterance = _ear()
            if frame_offset:
                del buffer[:frame_offset]
    except asyncio.CancelledError:
        pass
    except (ConnectionResetError, BrokenPipeError):
        log.info("inbound: ปลายสายปิด")
    except Exception:
        log.exception("AudioSocket error")
    finally:
        if call is not None:
            stats = _AUDIO_STATS.pop(call.uuid, None)
            log.info("inbound [%s]: ปิดซ็อกเก็ต เสียงเข้าทั้งหมด %s เฟรม", call.uuid, stats["frames"] if stats else 0)
            await persist_call_async(call)
        # ปิดขา AudioSocket ก่อนยิง QCRM ผู้โทรจะได้ไปต่อ inbound-after ทันที ซึ่งยิงตั๋วซ้ำก่อน Dial อยู่แล้ว
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass
        if call is not None:
            try:
                await publish_qcrm(call)
            except Exception:
                log.exception("inbound [%s]: ส่งตั๋วไป QCRM ไม่ได้", call.uuid)