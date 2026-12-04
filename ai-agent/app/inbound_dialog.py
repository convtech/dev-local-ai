"""ตัดสินใจหนึ่งเทิร์นสายเข้า — ราคามาจาก membership.quote เท่านั้น ไม่ใช้ประโยคราคาจากโมเดล"""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime

import booking
import config
import membership
import phonetic
import script_data
import topics
from inbound_store import Visit

# ถามนัดเดิม — แคบพอไม่ให้ "ขอนัดพรุ่งนี้บ่ายสอง" (จองใหม่) ถูกนับเป็นถามนัดเก่า · เทียบหลังตัดช่องว่าง
_RECALL_HINTS = (
    "นัดวันไหน", "นัดกี่โมง", "นัดไว้", "เมื่อกี้นัด", "นัดเมื่อไหร่", "นัดเมื่อไร", "นัดของ",
    "นัดที่เคย", "มีนัด", "ที่นัด",
)
# ขั้นที่บอทถามสาขาในสายสมัครสมาชิกแล้วและรอคำตอบ (ชื่อต้องไม่ซ้ำกับขั้นของเรื่องอื่น เช่น "branch" ของของหาย)
MEMBER_BRANCH_PHASE = "member_branch"
_VALID_TOOLS = frozenset({"quote", "book", "handoff", "recall", "none"})
# ตัวถอดเสียงเว้นวรรคกลางคำ ("เจ้า หน้า ที่") จึงเทียบหลังตัดช่องว่าง
_HUMAN_HINTS = (
    "เจ้าหน้าที่", "พนักงาน", "คนจริง", "คุยกับคน", "ขอคน", "โอนสาย", "ต่อสาย",
    "แอดมิน", "โอเปอเรเตอร์", "operator", "agent", "ฝ่ายขาย", "เซลส์",
)
# ไม่เข้าใจติดกันครบจำนวนนี้ (config.INBOUND_MAX_MISSES) โอนเจ้าหน้าที่ หรือแจ้งว่าจะโทรกลับถ้าไม่ได้ตั้งปลายทางโอน
HANDOFF_AFTER_MISSES = config.INBOUND_MAX_MISSES
_SLOT_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SLOT_TIME = re.compile(r"^(\d{2}):(\d{2})$")


@dataclass(frozen=True)
class Turn:
    say: str
    tool: str
    branch_id: str
    package_id: str
    customer_name: str
    visit_date: str
    visit_time: str
    handoff: bool
    topic: str = ""
    guided: bool = False
    slots: tuple[tuple[str, str], ...] = ()
    next_phase: str = ""
    # miss = เทิร์นนี้ไม่เข้าใจ (นับขั้นบันได) · end = พูดจบแล้ววางสาย · callback = ต้องให้เจ้าหน้าที่โทรกลับ
    miss: bool = False
    end: bool = False
    callback: bool = False
    # วัน/เวลาที่ลูกค้าบอกครบแค่ครึ่ง (ส่วนที่บอกแล้ว) — สายจำไว้ข้ามรอบ แล้วถามเฉพาะส่วนที่ขาด
    partial_date: str = ""
    partial_time: str = ""


def _str(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _customer_name(value: object) -> str:
    if not isinstance(value, str):
        return ""
    name = value.strip()
    return name if name else ""


def _valid_slot(visit_date: str, visit_time: str, today: date, now: datetime | None = None) -> bool:
    """now ใช้กันเวลาที่ผ่านไปแล้วของวันนี้ โมเดลชอบเติมเวลาเช้าให้สายที่โทรตอนบ่าย"""
    if not _SLOT_DATE.fullmatch(visit_date):
        return False
    try:
        parsed = date.fromisoformat(visit_date)
    except ValueError:
        return False
    if now is not None:
        today = now.date()
    if parsed < today:
        return False
    m = _SLOT_TIME.fullmatch(visit_time)
    if not m:
        return False
    hour, minute = int(m.group(1)), int(m.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return False
    if now is not None and parsed == today and (hour, minute) <= (now.hour, now.minute):
        return False
    # นัดต้องอยู่ในเวลาเปิดสาขา (เวลาที่ถอดเพี้ยนเป็น 23:00 เคยถูกจองจริง)
    return config.OPEN_HOUR <= hour < config.CLOSE_HOUR


def _resolve_branch_id(branch_id: str, heard: str, offers: dict) -> str:
    if branch_id in offers:
        return branch_id
    if not heard.strip():
        return branch_id
    branch_ids = {b["id"] for b in config.BRANCHES}
    llm = branch_id or "unclear"
    if llm not in branch_ids:
        llm = config.BRANCHES[0]["id"]
    picked = phonetic.pick_branch(heard, llm, config.BRANCHES)
    if picked in offers:
        return picked
    return branch_id


def _quote_say(offers: dict, branch_id: str) -> str:
    say = membership.quote(offers, branch_id)
    offer = offers.get(branch_id)
    if offer is None or offer.spoken_name not in say:
        return script_data.text("inbound_unknown_price")
    return say


_WEEKDAYS = ("วันจันทร์", "วันอังคาร", "วันพุธ", "วันพฤหัสบดี", "วันศุกร์", "วันเสาร์", "วันอาทิตย์")
_MONTHS = (
    "", "มกราคม", "กุมภาพันธ์", "มีนาคม", "เมษายน", "พฤษภาคม", "มิถุนายน",
    "กรกฎาคม", "สิงหาคม", "กันยายน", "ตุลาคม", "พฤศจิกายน", "ธันวาคม",
)


def spoken_when(iso_date: str) -> str:
    """วันที่ในฐานข้อมูลเป็น YYYY-MM-DD ที่พูดให้ลูกค้าเป็นวันในสัปดาห์ วันที่ เดือน และปี พ.ศ."""
    parsed = date.fromisoformat(iso_date)
    return (
        f"{_WEEKDAYS[parsed.weekday()]} ที่ {parsed.day} "
        f"เดือน {_MONTHS[parsed.month]} {parsed.year + 543}"
    )


def spoken_when_voice(iso_date: str) -> str:
    """วันที่สำหรับพูดกับลูกค้า (ส่งให้ TTS): คำไทยแบบเดียวกับสายออก "วันพุธ ที่ ยี่สิบห้า พฤศจิกายน" ไม่มีเลขอารบิก คำว่า "เดือน" และปี
    สายจริง: "ที่ 25 เดือน พฤศจิกายน" ถูกอ่านเร็วผิดปกติ · ตั๋วของเจ้าหน้าที่ใช้ spoken_when (ตัวเลขเต็ม) ต่อไป"""
    parsed = date.fromisoformat(iso_date)
    return f"{_WEEKDAYS[parsed.weekday()]} ที่ {booking.thai_number(parsed.day)} {_MONTHS[parsed.month]}"


def _package_detail(offers: dict, branch_id: str, package_id: str) -> str:
    offer = offers.get(branch_id) if offers else None
    if offer is None:
        return "เข้าชมคลับ"
    chosen = next((package.spoken for package in offer.packages if package.id == package_id), "")
    if not chosen and offer.packages:
        chosen = offer.packages[0].spoken
    return f"เข้าชม {chosen}" if chosen else "เข้าชมคลับ"


def _appointment_say(iso_date: str, visit_time: str, branch: str, detail: str) -> str:
    return script_data.text(
        "inbound_recall",
        date=spoken_when_voice(iso_date),
        time=booking.spoken_clock(visit_time),  # สิบโมง ไม่ใช่ 10:00 น. (TTS อ่านเลขกับ น. ผิดจังหวะ)
        branch=branch,
        detail=detail,
    )


def _compact(text: str) -> str:
    return "".join(text.split()).casefold()


def _asks_about_the_visit(heard: str) -> bool:
    compact = _compact(heard)
    return bool(compact) and any(hint in compact for hint in _RECALL_HINTS)


def _asks_for_human(heard: str) -> bool:
    compact = _compact(heard)
    if not compact:
        return False
    return any(_compact(hint) in compact for hint in _HUMAN_HINTS)


# ตัวถอดเสียงถูกสั่งให้ตอบ "ว่าง" เมื่อฟังไม่ชัด คำนี้ไม่ใช่คำพูดของผู้โทร
_BLANK_STT = frozenset({"ว่าง"})


_STT_TAGS = re.compile(r"<[^>]*>|\[[^\]]*\]|\([^)]*\)|\*[^*]*\*")


def strip_stt_tags(heard: str) -> str:
    """ป้ายที่ตัวถอดเสียงใส่แทนเสียงที่ไม่ใช่คำพูด เช่น <noise> ไม่ใช่สิ่งที่ผู้โทรพูด"""
    return re.sub(r"\s+", " ", _STT_TAGS.sub(" ", heard or "")).strip()


def _only_ghosts(compact: str) -> bool:
    """ข้อความที่ประกอบจากวลีที่ตัวถอดเสียงแต่งเอง (ยินดีต้อนรับสู่ฟิตเนสเฟิสต์ ฯลฯ) กับคำเติมล้วน ต้องมีวลีแต่งอย่างน้อยหนึ่งวลี
    ผู้โทรที่พูดคำจริงปนอยู่ด้วยไม่ถือเป็นผี"""
    ghosts = sorted((_compact(w) for w in topics.catalog.stt_ghosts), key=len, reverse=True)
    rest = compact
    for ghost in ghosts:
        rest = rest.replace(ghost, "")
    for filler in sorted((_compact(w) for w in topics.catalog.fillers), key=len, reverse=True):
        rest = rest.replace(filler, "")
    return rest == "" and any(ghost and ghost in compact for ghost in ghosts)


def is_blank_stt(heard: str) -> bool:
    heard = strip_stt_tags(heard)
    cleaned = "".join(ch for ch in heard if ch.isalnum() or "฀" <= ch <= "๿")
    return cleaned == "" or cleaned in _BLANK_STT or _only_ghosts(_compact(cleaned))


def _wants_signup(heard: str) -> bool:
    compact = _compact(heard)
    if not compact:
        return False
    markers = topics.catalog.fallback_topic().markers_signup
    return any(_compact(marker) in compact for marker in markers)


def _reprompt(
    phase: str, branch_id: str = "", package_id: str = "", customer_name: str = "", heard: str = "",
) -> Turn:
    if phase in ("open", MEMBER_BRANCH_PHASE):
        # พูดเรื่องสมัคร/ราคาแล้วขาดแต่สาขา = ถามสาขา และจำว่าถามแล้ว (ไม่นับเป็นไม่เข้าใจ)
        # สายจริง: ถามสาขาแล้วแต่ขั้นยังเป็น open ผู้โทรตอบชื่อสาขา บอทกลับพูดเมนูแล้วโอนสาย
        if _wants_signup(heard):
            return Turn(
                say=topics.say("ask_branch"), tool="none", branch_id=branch_id, package_id=package_id,
                customer_name=customer_name, visit_date="", visit_time="", handoff=False,
                next_phase=MEMBER_BRANCH_PHASE,
            )
        say = topics.say("ask_branch") if phase == MEMBER_BRANCH_PHASE else topics.say("ask_need")
        return Turn(
            say=say, tool="none", branch_id=branch_id, package_id=package_id,
            customer_name=customer_name, visit_date="", visit_time="", handoff=False,
            miss=True, next_phase=phase,
        )
    elif phase == "quoted":
        say = topics.say("ask_slot")
    else:
        say = script_data.text("inbound_need_slot")
    return Turn(
        say=say, tool="none", branch_id=branch_id, package_id=package_id,
        customer_name=customer_name, visit_date="", visit_time="", handoff=False, miss=True,
    )


def _branch_quote_turn(
    branch_id: str, offers: dict, package_id: str, customer_name: str, visit_date: str, visit_time: str,
) -> Turn:
    """รู้สาขาแล้ว: มีราคาในไฟล์ก็บอกราคา ไม่มีก็บอกตรงๆ แล้วชวนนัดเข้าชมต่อ (ไม่วนถามสาขา ไม่แต่งราคา)"""
    say = f"{_quote_say(offers, branch_id)} {topics.say('ask_slot')}"  # บอกราคาแล้วชวนนัดต่อ ไม่ปล่อยให้ลูกค้าเงียบรอ
    return Turn(
        say=say, tool="quote", branch_id=branch_id, package_id=package_id,
        customer_name=customer_name, visit_date=visit_date, visit_time=visit_time, handoff=False,
    )


def _max_misses() -> int:
    return max(1, config.INBOUND_MAX_MISSES)


def _escalate(turn: Turn) -> Turn:
    """ไม่เข้าใจครบจำนวน หรือผู้โทรบอกว่าที่ทวนผิด: โอนเจ้าหน้าที่ ถ้าไม่ได้ตั้งปลายทางโอนแจ้งว่าจะโทรกลับแล้ววางสาย
    ไม่ต้องรอให้โมเดลเลือก handoff (ถอดเสียงว่างโมเดลไม่ได้ถูกเรียกเลย)"""
    if config.INBOUND_AGENT_DIAL.strip():
        return replace(turn, say=topics.say("handoff"), tool="handoff", handoff=True, miss=False, end=False)
    return replace(turn, say=topics.say("callback_end"), tool="none", handoff=False, miss=False,
                   end=True, callback=True)


def _ladder(turn: Turn, misses: int, phase: str = "open") -> Turn:
    """ขั้นบันไดเมื่อไม่เข้าใจ: ครั้งแรกถามซ้ำตามขั้น ครั้งที่สองบอกตัวเลือก (ขั้นของหายถามคำถามเดิม) ครบจำนวนแล้วส่งต่อ
    เมนู "สมัครสมาชิกหรือเรื่องของหาย" ใช้เฉพาะขั้นต้นสาย (open/ถามสาขา) — ขั้นที่ผู้โทรกำลังบอกวันเวลานัด (quoted/slot/booked)
    ให้ถามวันเวลาซ้ำ ไม่เด้งกลับไปถามเรื่องที่ติดต่อ (สายจริง: บอกวันที่แล้วบอทพูดเมนู)"""
    if not turn.miss:
        return turn
    count = misses + 1
    if count >= _max_misses():
        return _escalate(turn)
    if count >= 2 and not turn.guided and phase in ("open", MEMBER_BRANCH_PHASE):
        return replace(turn, say=topics.say("menu"))
    if count >= 2 and turn.guided:
        return _retry_wording(turn)
    return turn


def _retry_wording(turn: Turn) -> Turn:
    """ถามขั้นเดิมครั้งที่สองด้วยประโยคที่ต่างออกไป เฉพาะตอนที่กำลังพูดคำถามของขั้นนั้นจริง
    (ประโยคถามย้ำระหว่างสองสาขา ซึ่งผู้โทรต้องฟังตัวเลือก ไม่ถูกแทนที่)"""
    topic = topics.catalog.get(turn.topic) if turn.topic else None
    if topic is None:
        return turn
    key = topic.retry_asks.get(turn.next_phase)
    step = next((s for s in topic.steps if s.get("phase") == turn.next_phase), None)
    if not key or step is None or turn.say != topic.say(step["ask"]):
        return turn
    return replace(turn, say=topic.say(key))


def _recall_turn(
    visit: Visit | None,
    branch_name: Callable[[str], str],
    branch_id: str,
    package_id: str,
    customer_name: str,
    offers: dict,
) -> Turn:
    if visit is None:
        say = script_data.text("inbound_no_visit")
    else:
        say = _appointment_say(
            visit.visit_date, visit.visit_time, branch_name(visit.branch_id),
            _package_detail(offers, visit.branch_id, visit.package_id),
        )
    # ลูกค้าถามนัดเดิม: บอกว่ามี (อ่านนัด) หรือไม่มี แล้วขอบคุณและวางสายเลย
    return Turn(
        say=f"{say} {topics.say('recall_end')}",
        tool="recall", branch_id=branch_id, package_id=package_id,
        customer_name=customer_name, visit_date="", visit_time="", handoff=False,
        end=True,
    )


_TIME_CUES = ("เช้า", "เที่ยง", "บ่าย", "เย็น", "โมง", "ทุ่ม", "นาฬิกา", "น.", ":")
_DATE_CUES = ("วัน", "พรุ่งนี้", "มะรืน", "เดือน", "จันทร์", "อังคาร", "พุธ", "พฤหัส", "ศุกร์", "เสาร์", "อาทิตย์", "สัปดาห์")
_CLOCK = re.compile(r"\d\s*[:.]\s*\d\d")


def _mentions_time(heard: str) -> bool:
    compact = _compact(heard)
    return any(cue in compact for cue in _TIME_CUES) or bool(_CLOCK.search(heard))


def _mentions_date(heard: str) -> bool:
    compact = _compact(heard)
    return any(cue in compact for cue in _DATE_CUES)


def _mentions_slot(heard: str) -> bool:
    return _mentions_time(heard) or _mentions_date(heard) or any(ch.isdigit() for ch in heard)


def _keep_unmentioned_parts(heard: str, visit: Visit | None, visit_date: str, visit_time: str) -> tuple[str, str]:
    """แก้นัดทีละอย่าง: ลูกค้าไม่ได้พูดถึงวัน (หรือเวลา) ก็คงค่าเดิมของนัดที่เพิ่งจอง ไม่เชื่อค่าที่โมเดลเติมเอง"""
    if visit is None or not visit.visit_date or not visit.visit_time or not _mentions_slot(heard):
        return visit_date, visit_time  # ไม่ได้พูดถึงวันเวลาเลย ("ขอบคุณครับ") ไม่ใช่การแก้นัด
    if not _mentions_date(heard):
        visit_date = visit.visit_date
    if not _mentions_time(heard):
        visit_time = visit.visit_time
    return visit_date, visit_time


def _thanks_and_end(branch_id: str, package_id: str, customer_name: str) -> Turn:
    return Turn(
        say=script_data.text("thanks"), tool="none", branch_id=branch_id, package_id=package_id,
        customer_name=customer_name, visit_date="", visit_time="", handoff=False, end=True,
    )


def _empty_turn(say: str) -> Turn:
    return Turn(say=say, tool="none", branch_id="", package_id="",
                customer_name="", visit_date="", visit_time="", handoff=False)


def in_guided_topic(heard: str, phase: str) -> bool:
    """เรื่องที่คอนฟิกจับได้จะอ่านสคริปของเรื่องนั้น ไม่เดินสคริปสมัครสมาชิก"""
    return topics.catalog.match(heard, phase) is not None


def _guided_turn(step: topics.StepResult) -> Turn:
    say = step.say
    if step.choices:
        say = phonetic.clarify_text(list(step.choices), config.BRANCH_BY_ID)
    turn = Turn(
        say=say, tool="handoff" if step.handoff else "topic",
        branch_id=step.branch_id, package_id="", customer_name="",
        visit_date="", visit_time="", handoff=step.handoff,
        topic=step.topic, guided=True, slots=step.slots, next_phase=step.phase,
        miss=step.miss, end=step.outcome == "end",
    )
    if step.outcome == "reject":
        return _escalate(turn)
    return turn


def _branch_phases(topic: topics.Topic) -> set[str]:
    """ขั้นที่ถามสาขาตรงๆ — ขั้นอื่นรับเฉพาะชื่อสาขาที่อยู่ในประโยคเป๊ะ (กันคำอย่าง "บัตร" ถูกนับเป็นสาขา)"""
    slots = {rule.get("slot") for rule in topic.capture if rule.get("from") == "branch"}
    return {step["phase"] for step in topic.steps if step.get("slot") in slots}


def _branch_resolver(topic: topics.Topic, phase: str, slots: dict):
    choices = tuple(c for c in str(slots.get(topics.CHOICES_SLOT) or "").split(",") if c)
    strict = phase not in _branch_phases(topic)
    return lambda text: phonetic.pick_any_branch(
        text, config.BRANCHES, config.BRANCH_AMBIGUOUS, strict=strict, choices=choices,
        extra_aliases=config.INBOUND_BRANCH_ALIASES,
    )


def decide(
    raw_json: str,
    offers: dict,
    visit: Visit | None,
    today: date,
    branch_name: Callable[[str], str],
    heard: str = "",
    phase: str = "open",
    known_branch: str = "",
    now: datetime | None = None,
    misses: int = 0,
    slots: dict | None = None,
    partial_date: str = "",
    partial_time: str = "",
) -> Turn:
    guided = topics.catalog.match(heard, phase)
    if guided is not None:
        step = guided.advance(
            heard, phase, slots or {}, known_branch,
            _branch_resolver(guided, phase, slots or {}),
            branch_name, _asks_for_human(heard),
        )
        return _ladder(_guided_turn(step), misses, phase)
    return _ladder(
        _decide_open(raw_json, offers, visit, today, branch_name, heard, phase, known_branch, now, misses,
                     partial_date, partial_time),
        misses, phase,
    )


def _decide_open(
    raw_json: str,
    offers: dict,
    visit: Visit | None,
    today: date,
    branch_name: Callable[[str], str],
    heard: str,
    phase: str,
    known_branch: str,
    now: datetime | None,
    misses: int,
    partial_date: str = "",
    partial_time: str = "",
) -> Turn:
    """สายสมัครสมาชิก (เรื่องหลัก): โมเดลเลือกเครื่องมือ ราคามาจากไฟล์เท่านั้น"""
    try:
        import brain
        body = brain._parse_json(raw_json)
    except (json.JSONDecodeError, TypeError):
        if visit is not None and _asks_about_the_visit(heard):
            return _recall_turn(visit, branch_name, "", "", "", offers)
        return _reprompt(phase, heard=heard)

    if not isinstance(body, dict):
        return _reprompt(phase, heard=heard)

    tool = _str(body.get("tool", "none")) or "none"
    branch_id = _resolve_branch_id(_str(body.get("branch_id", "")), heard, offers) or known_branch
    package_id = _str(body.get("package_id", ""))
    customer_name = _customer_name(body.get("customer_name", ""))
    visit_date = _str(body.get("visit_date", ""))
    visit_time = _str(body.get("visit_time", ""))

    if tool == "recall" and phase in ("quoted", "slot") and not _asks_about_the_visit(heard):
        # กำลังรอวันเวลานัดจากลูกค้า: "นัดพรุ่งนี้ 10:00" คือการจอง ไม่ใช่ถามนัดเดิม (สายจริง: โมเดลเลือก recall แล้วบอทวางสาย)
        tool = "book" if _mentions_slot(heard) else "none"
        if tool == "book":
            import local_inbound
            heard_date, heard_time = local_inbound.parse_slot(heard, today)
            visit_date, visit_time = visit_date or heard_date, visit_time or heard_time
    if tool == "book" and phase == "booked":
        visit_date, visit_time = _keep_unmentioned_parts(heard, visit, visit_date, visit_time)
    said_date, said_time = visit_date, visit_time  # ที่ลูกค้าพูดในประโยคนี้จริง (ก่อนเติมจากที่จำไว้)
    if tool == "book" and phase in ("quoted", "slot"):
        visit_date, visit_time = visit_date or partial_date, visit_time or partial_time  # รวมกับครึ่งที่บอกไว้รอบก่อน
    books_now = tool == "book" and _valid_slot(visit_date, visit_time, today, now)
    if visit is not None and not books_now and _asks_about_the_visit(heard):
        return _recall_turn(visit, branch_name, branch_id, package_id, customer_name, offers)

    if _asks_for_human(heard):
        return Turn(
            say=topics.catalog.fallback_topic().say("handoff"), tool="handoff",
            branch_id=branch_id, package_id=package_id, customer_name=customer_name,
            visit_date=visit_date, visit_time=visit_time, handoff=True,
        )

    if phase in ("open", MEMBER_BRANCH_PHASE) and tool in ("none", "handoff", "quote"):
        # ชื่อสาขาที่ได้ยินชัดชนะคำตัดสินของโมเดล (โมเดลตอบ none ทั้งที่ผู้โทรบอกสาขาแล้ว)
        heard_id, choices = phonetic.pick_any_branch(
            heard, config.BRANCHES, config.BRANCH_AMBIGUOUS, strict=phase != MEMBER_BRANCH_PHASE,
            extra_aliases=config.INBOUND_BRANCH_ALIASES,
        )
        if heard_id:
            return _branch_quote_turn(heard_id, offers, package_id, customer_name, visit_date, visit_time)
        if choices and phase == MEMBER_BRANCH_PHASE:
            return Turn(
                say=topics.say("ask_branch"), tool="none", branch_id="", package_id=package_id,
                customer_name=customer_name, visit_date="", visit_time="", handoff=False,
                next_phase=MEMBER_BRANCH_PHASE,
            )

    if tool not in _VALID_TOOLS:
        return _reprompt(phase, branch_id, package_id, customer_name, heard)

    if tool == "handoff":
        # โมเดลชอบโอนเมื่อถอดเสียงมั่ว โอนจริงเมื่อลูกค้าขอคนชัด หรือถามซ้ำครบจำนวน
        if misses + 1 >= _max_misses():
            return Turn(
                say=topics.catalog.fallback_topic().say("handoff"), tool="handoff",
                branch_id=branch_id, package_id=package_id, customer_name=customer_name,
                visit_date=visit_date, visit_time=visit_time, handoff=True,
            )
        return _reprompt(phase, branch_id, package_id, customer_name, heard)

    if tool == "quote":
        if phase == "booked":
            return Turn(
                say=script_data.text("thanks"), tool="none", branch_id=branch_id, package_id=package_id,
                customer_name=customer_name, visit_date="", visit_time="", handoff=False,
            )
        if phase in ("quoted", "slot"):
            return _reprompt(phase, branch_id, package_id, customer_name, heard)
        if branch_id in {b["id"] for b in config.BRANCHES}:
            return _branch_quote_turn(branch_id, offers, package_id, customer_name, visit_date, visit_time)
        return _reprompt("open", "", package_id, customer_name, heard or "ราคา")

    if tool == "book":
        if not books_now and phase == "booked" and not _mentions_slot(heard):
            # จองเสร็จแล้ว "โอเคครับ" ไม่ใช่คำขอจองใหม่ โมเดลชอบเลือก book ซ้ำ จึงขอบคุณแล้วจบสาย ไม่ถามวันเวลาซ้ำ
            return _thanks_and_end(branch_id, package_id, customer_name)
        if not books_now:
            half = _half_slot(phase, visit_date, visit_time, said_date, said_time, partial_date, partial_time)
            if half is not None:
                return Turn(
                    say=topics.say("ask_visit_time" if visit_date else "ask_visit_date"), tool="none",
                    branch_id=branch_id, package_id=package_id, customer_name=customer_name,
                    visit_date="", visit_time="", handoff=False,
                    miss=half == "repeat", partial_date=visit_date, partial_time=visit_time,
                )
            return Turn(
                say=script_data.text("inbound_need_slot"),
                tool="none",
                branch_id=branch_id,
                package_id=package_id,
                customer_name=customer_name,
                visit_date="",
                visit_time="",
                handoff=False,
                miss=True,
            )
        return Turn(
            say=_appointment_say(
                visit_date, visit_time, branch_name(branch_id),
                _package_detail(offers, branch_id, package_id),
            ),
            tool=tool, branch_id=branch_id, package_id=package_id,
            customer_name=customer_name, visit_date=visit_date, visit_time=visit_time,
            handoff=False,
        )

    if tool == "recall":
        return _recall_turn(visit, branch_name, branch_id or (visit.branch_id if visit else ""),
                            package_id or (visit.package_id if visit else ""), customer_name, offers)

    if phase == "booked" and tool == "none":
        if _mentions_slot(heard):
            # พูดถึงวันเวลาแต่โมเดลจับไม่ได้ อย่าตัดสายทั้งที่ผู้โทรกำลังแก้นัด ขอวันเวลาใหม่
            return Turn(
                say=script_data.text("inbound_need_slot"), tool="none", branch_id=branch_id,
                package_id=package_id, customer_name=customer_name, visit_date="", visit_time="",
                handoff=False, miss=True,
            )
        return _thanks_and_end(branch_id, package_id, customer_name)

    if phase in ("quoted", "slot") and tool == "none":
        return _reprompt(phase, branch_id, package_id, customer_name, heard)

    return _reprompt(phase, branch_id, package_id, customer_name, heard)


def _half_slot(phase: str, visit_date: str, visit_time: str, said_date: str, said_time: str,
               partial_date: str, partial_time: str) -> str | None:
    """มีวันหรือเวลาอย่างใดอย่างหนึ่ง (รวมที่จำไว้แล้ว) ครบแค่ครึ่ง → ถามเฉพาะส่วนที่ขาด
    คืน "new" = ได้ข้อมูลใหม่ (ไม่นับเป็นไม่เข้าใจ) · "repeat" = ไม่ได้อะไรใหม่ (นับเป็นไม่เข้าใจ ให้บันไดทำงาน) · None = ไม่ใช่กรณีนี้
    ใช้เฉพาะขั้นถามนัด (quoted/slot) และเมื่ออีกฝั่งว่างจริง — วัน/เวลาที่ครบสองฝั่งแต่ใช้ไม่ได้ (เช่น วันที่ผ่านไปแล้ว) ให้ถามใหม่ทั้งคู่"""
    if phase not in ("quoted", "slot") or bool(visit_date) == bool(visit_time):
        return None
    new = (said_date and said_date != partial_date) or (said_time and said_time != partial_time)
    return "new" if new else "repeat"


def apply_book(turn: Turn) -> bool:
    return turn.tool == "book" and bool(turn.visit_date) and bool(turn.visit_time)


def intent_prompt(transcript: str, has_visit: bool, today: date, offers: dict, phase: str = "open") -> str:
    visit_hint = (
        "ลูกค้าอาจกำลังถามนัดเดิม — ถ้าเป็นเช่นนั้นให้ tool เป็น recall"
        if has_visit
        else ""
    )
    catalog = "\n".join(
        f"- {offer.branch_id} ชื่อ {offer.spoken_name} กลุ่ม {offer.tier_spoken} "
        f"แพ็กเกจ {', '.join(package.id for package in offer.packages)}"
        for offer in offers.values()
    )
    return (
        "คุณคือพนักงานรับสายเข้าของฟิตเนสเฟิสต์ ตอบเป็น JSON เท่านั้น ห้ามใส่ราคาในฟิลด์ say\n"
        "เดินตามลำดับนี้ เลือกข้อแรกที่ตรง อย่าข้ามไปข้อท้าย\n"
        "1. quote — ลูกค้าถามราคา แพ็กเกจ สมาชิก หรือบอกชื่อสาขาที่สนใจ\n"
        "2. book — ลูกค้าบอกวันและเวลาที่อยากเข้าชมหรือทดลอง\n"
        "3. recall — ลูกค้าถามนัดที่เคยไว้\n"
        "4. handoff — ลูกค้าบอกชัดว่าอยากคุยกับเจ้าหน้าที่\n"
        "5. none — ยังไม่เข้าข้อด้านบน อย่าเดาเป็น handoff\n"
        f"ขั้นของสายตอนนี้: {phase}\n"
        "ถ้าขั้นเป็น quoted หรือ slot อย่าเลือก quote ซ้ำ ให้ book เมื่อลูกค้าตกลงหรืออยากเข้าชม "
        "และ handoff เมื่อขอเจ้าหน้าที่\n"
        f"วันนี้คือ {today.isoformat()} ถ้าลูกค้าบอกวันเป็นคำพูด ให้ใส่ visit_date เป็น YYYY-MM-DD "
        "ที่ไม่ก่อนวันนี้ และ visit_time เป็น HH:MM แบบ 24 ชั่วโมง "
        "ใส่เฉพาะส่วนที่ลูกค้าพูดถึงในประโยคนี้ ถ้าไม่ได้พูดถึงให้เป็นค่าว่าง ห้ามเดาหรือเติมเอง "
        "วันที่ที่บอกเป็นเลขเดียว (เช่น วันที่ 23) หมายถึงวันนั้นของเดือนที่ใกล้ที่สุดที่ยังไม่ผ่าน\n"
        "branch_id กับ package_id ใช้รหัสจากรายการนี้เท่านั้น ถ้าไม่ได้ระบุให้เป็นค่าว่าง\n"
        f"{catalog}\n"
        f"{visit_hint}\n"
        f"ข้อความลูกค้า: {transcript}\n"
        "ฟิลด์ JSON: tool, say, branch_id, package_id, customer_name, visit_date, visit_time"
    )