"""LLM (ผ่าน OpenRouter): ฟังเสียงลูกค้า (ไม่ต้อง STT แยก) แล้วจัดคำตอบเข้าตัวเลือกของคำถามที่เพิ่งถามไป"""
import asyncio
import base64
import contextvars
import json
import logging
import re
from dataclasses import dataclass, field

import aiohttp

import booking
import config
import emotion
import inbound_dialog
import local_ai
import local_inbound
import local_llm
import local_rules
import topics
import phonetic
import script_data

log = logging.getLogger("brain")

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
UNCLEAR = "unclear"

STAGE_INTEREST = "interest"
STAGE_FOCUS = "focus"
STAGE_BRANCH = "branch"
STAGE_DAY = "day"
STAGE_PERIOD = "period"
STAGE_CONFIRM = "confirm"

# คำแนะนำเพิ่มเติมเฉพาะขั้น (กันโมเดลเดาเกินที่ลูกค้าพูด) — hint ใน stages.json
_EXTRA = {stage_id: hint for stage_id in (STAGE_INTEREST, STAGE_FOCUS, STAGE_BRANCH, STAGE_DAY, STAGE_PERIOD, STAGE_CONFIRM)
          if (hint := script_data.stage(stage_id).get("hint"))}


@dataclass
class Heard:
    transcript: str
    answer: str  # ค่าหนึ่งในตัวเลือกของขั้นนั้น หรือ UNCLEAR
    declined: bool  # ลูกค้าบอกไม่สนใจแล้ว/ไม่สะดวกคุย/ขอวางสาย (ไม่ใช้ในขั้น interest — ตอบ "no" แทน)
    alternatives: list[str] = field(default_factory=list)  # ขั้นสาขา: สาขาอื่นที่เสียงใกล้เคียงพอๆ กับคำตอบ (ดู phonetic.alternatives)
    plain: str = ""  # ขั้นสาขา: ถอดเสียงล้วนของคำตอบนี้ (ไม่มีรายชื่อชี้นำ) — ว่าง = ถอดไม่ได้/ปิดฟีเจอร์ · ผู้เรียกใช้ตรวจว่าเสียงสนับสนุนคำตอบจริงไหม
    unsupported: bool = False  # ขั้นสาขา: AI เลือกสาขาที่เสียงถอดล้วนไม่รองรับเลย และไม่มีสาขาใกล้เคียงให้ถามย้ำ (phonetic.supports) — ผู้เรียกควรถามสาขาใหม่


def options(stage: str, only: list[str] | None = None) -> dict[str, str]:
    """ตัวเลือกคำตอบของขั้นนั้น: ค่าที่เก็บ → คำอธิบายให้ LLM · only = จำกัดเหลือเฉพาะค่าเหล่านี้ (ถามย้ำสาขา)"""
    opts = _all_options(stage)
    return opts if only is None else {k: v for k, v in opts.items() if k in only}


def _all_options(stage: str) -> dict[str, str]:
    if stage not in script_data.STAGE_IDS:
        raise ValueError(f"ไม่รู้จักขั้น {stage!r}")
    data = script_data.stage(stage)
    if stage == STAGE_BRANCH:
        return {b["id"]: data["item_desc"].format(name=b["name"], aliases=", ".join(b["aliases"])) for b in config.BRANCHES}
    return {value: spec["desc"] for value, spec in data["options"].items()}


def _all_values() -> list[str]:
    values: list[str] = []
    for stage in (STAGE_INTEREST, STAGE_FOCUS, STAGE_BRANCH, STAGE_DAY, STAGE_PERIOD, STAGE_CONFIRM):
        values += [v for v in options(stage) if v not in values]
    return values + [UNCLEAR]


def _system_prompt(stage: str, question: str, only: list[str] | None = None) -> str:
    choices = "\n".join(f'  - "{value}" = {desc}' for value, desc in options(stage, only).items())
    declined = script_data.text("declined_never" if stage == STAGE_INTEREST else "declined_default")
    extra = _EXTRA.get(stage)
    return script_data.text("classify_prompt", brand=config.BRAND_NAME, question=question, choices=choices, unclear=UNCLEAR,
                            declined=declined, extra=f"\n- {extra}" if extra else "")


def _schema() -> dict:
    return {
        "type": "object",
        "properties": {
            "transcript": {"type": "string"},
            "answer": {"type": "string", "enum": _all_values()},
            "declined": {"type": "boolean"},
        },
        "required": ["transcript", "answer", "declined"],
        "additionalProperties": False,
    }


_STREAM_READY: contextvars.ContextVar = contextvars.ContextVar("qcrm_stream_ready", default=None)


def closed_fields(partial: str) -> dict:
    """ค่าในออบเจกต์ JSON ที่ปิดครบแล้ว ค่าที่ยังเขียนไม่จบไม่ถูกนับ"""
    start = partial.find("{")
    if start < 0:
        return {}
    index = start + 1
    length = len(partial)
    found: dict = {}

    def skip(pos: int) -> int:
        while pos < length and partial[pos] in " \t\r\n":
            pos += 1
        return pos

    def parse_string(pos: int):
        if pos >= length or partial[pos] != '"':
            return None
        pos += 1
        chars: list[str] = []
        while pos < length:
            char = partial[pos]
            if char == "\\":
                if pos + 1 >= length:
                    return None
                nxt = partial[pos + 1]
                mapped = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}
                if nxt in mapped:
                    chars.append(mapped[nxt])
                    pos += 2
                    continue
                if nxt == "u" and pos + 6 <= length:
                    hexpart = partial[pos + 2:pos + 6]
                    try:
                        chars.append(chr(int(hexpart, 16)))
                    except ValueError:
                        return None
                    pos += 6
                    continue
                return None
            if char == '"':
                return "".join(chars), pos + 1
            chars.append(char)
            pos += 1
        return None

    def parse_value(pos: int):
        pos = skip(pos)
        if pos >= length:
            return None
        if partial[pos] == '"':
            return parse_string(pos)
        for word, value in (("true", True), ("false", False), ("null", None)):
            if partial.startswith(word, pos):
                return value, pos + len(word)
        end = pos
        if partial[end] == "-":
            end += 1
        while end < length and partial[end] in "0123456789.eE+-":
            end += 1
        if end == pos:
            return None
        try:
            number = json.loads(partial[pos:end])
        except json.JSONDecodeError:
            return None
        return number, end

    index = skip(index)
    while index < length and partial[index] != "}":
        key = parse_string(index)
        if key is None:
            break
        name, index = key
        index = skip(index)
        if index >= length or partial[index] != ":":
            break
        parsed = parse_value(index + 1)
        if parsed is None:
            break
        value, index = parsed
        found[name] = value
        index = skip(index)
        if index < length and partial[index] == ",":
            index = skip(index + 1)
            continue
        break
    return found


def inbound_ready(fields: dict) -> bool:
    """สายเข้าเริ่มพูดประโยคจากสคริปต์ได้เมื่อรู้ tool และช่องที่ประโยคนั้นต้องใช้"""
    tool = fields.get("tool")
    if not isinstance(tool, str):
        return False
    if tool in ("handoff", "recall", "none"):
        return True
    if tool == "quote":
        return isinstance(fields.get("branch_id"), str)
    if tool == "book":
        return all(isinstance(fields.get(key), str) for key in ("branch_id", "visit_date", "visit_time"))
    return False


def classify_ready(fields: dict) -> bool:
    return (
        isinstance(fields.get("transcript"), str)
        and isinstance(fields.get("answer"), str)
        and isinstance(fields.get("declined"), bool)
    )


def content_from_sse_line(line: str) -> str | None:
    """เนื้อที่เพิ่มขึ้นในหนึ่งบรรทัด SSE หรือ None ถ้าไม่ใช่เนื้อ"""
    text = line.strip()
    if not text.startswith("data:"):
        return None
    data = text[5:].strip()
    if not data or data == "[DONE]":
        return None
    payload = json.loads(data)
    if isinstance(payload, dict) and payload.get("error") and not payload.get("choices"):
        raise RuntimeError(f"OpenRouter error: {payload.get('error')}")
    choices = payload.get("choices") or []
    if not choices:
        return None
    content = (choices[0].get("delta") or {}).get("content")
    return content or None


def _parse_json(text: str) -> dict:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        # บางโมเดลห่อ JSON ด้วย ```json ... ``` มา
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            raise
        return json.loads(m.group(0))


_session: aiohttp.ClientSession | None = None


def _http() -> aiohttp.ClientSession:
    global _session
    if _session is None or _session.closed:
        _session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30))
    return _session


async def _completion_from_stream(response) -> dict:
    """อ่าน SSE จนฟิลด์ที่ต้องใช้ปิดครบ หรือจนสตรีมจบ"""
    ready = _STREAM_READY.get()
    buf = ""
    model = None
    pending = b""

    async def take(line: str) -> dict | None:
        nonlocal buf, model
        text = line.strip()
        if not text or text.startswith(":"):
            return None
        if text.startswith("data:") and text[5:].strip() == "[DONE]":
            return {"choices": [{"message": {"content": buf}}], "model": model}
        if text.startswith("data:"):
            try:
                payload = json.loads(text[5:].strip())
            except json.JSONDecodeError:
                payload = None
            if isinstance(payload, dict) and payload.get("model"):
                model = payload["model"]
        delta = content_from_sse_line(text)
        if not delta:
            return None
        buf += delta
        if ready is not None and ready(closed_fields(buf)):
            return {"choices": [{"message": {"content": json.dumps(closed_fields(buf), ensure_ascii=False)}}], "model": model}
        return None

    async for chunk in response.content.iter_any():
        pending += chunk
        while b"\n" in pending:
            raw, pending = pending.split(b"\n", 1)
            done = await take(raw.decode(errors="replace"))
            if done is not None:
                return done
    return {"choices": [{"message": {"content": buf}}], "model": model}


async def _complete(body: dict, ready) -> dict:
    """เรียกแบบสตรีม เมื่อผู้ให้บริการไม่รับสตรีม _post จะถอยไปคำตอบทั้งก้อนในครั้งถัดไป"""
    token = _STREAM_READY.set(ready)
    try:
        return await _post({**body, "stream": True})
    finally:
        _STREAM_READY.reset(token)


async def _post(body: dict) -> dict:
    """เรียก OpenRouter — ล้มชั่วคราว (429 / 5xx / timeout) ลองซ้ำสูงสุด 3 ครั้ง
    body["models"] มีโมเดลสำรอง — ครั้งแรกล้มจะส่งตรงไปโมเดลสำรอง ไม่รอให้ OpenRouter สลับให้เอง
    body["stream"] อ่าน SSE และคืนรูปแบบ choices เดียวกับคำตอบทั้งก้อน ครั้งถัดไปถอด stream ออก"""
    headers = {"Authorization": f"Bearer {config.OPENROUTER_API_KEY}", "X-Title": config.APP_TITLE}
    last: Exception | None = None
    send = body
    for attempt in range(3):
        if attempt and len(send.get("models", [])) > 1:
            send = {**send, "models": send["models"][1:]}
        if attempt and send.get("stream"):
            send = {key: value for key, value in send.items() if key != "stream"}
        try:
            async with _http().post(OPENROUTER_URL, json=send, headers=headers) as r:
                if send.get("stream") and r.status == 200:
                    payload = await _completion_from_stream(r)
                else:
                    payload = await r.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError, RuntimeError) as e:
            last = e
        else:
            err = payload.get("error")
            if not err and payload.get("choices"):
                return payload
            code = err.get("code") if isinstance(err, dict) else None
            last = RuntimeError(f"OpenRouter error: {err or payload}")
            if code not in (408, 429, 500, 502, 503, 504):
                raise last  # ผิดแบบถาวร (key ผิด เครดิตหมด ถูกบล็อก) ลองซ้ำก็ไม่หาย
        if attempt < 2:
            log.warning("OpenRouter ล้มชั่วคราว (ครั้งที่ %d) ลองใหม่: %s", attempt + 1, str(last)[:160])
            await asyncio.sleep(0.4 * (attempt + 1))
    raise last


def _models(primary: str, fallback: str = "") -> list[str]:
    return [primary] + ([fallback] if fallback and fallback != primary else [])


def _candidate_models(stage: str) -> list[str]:
    """โมเดลที่ลองตามลำดับของขั้นนี้: ขั้นสาขาลอง LLM_MODEL_BRANCH ก่อน (ถ้าตั้ง) แล้วถอยไป LLM_MODEL"""
    models = [config.LLM_MODEL_BRANCH] if stage == STAGE_BRANCH and config.LLM_MODEL_BRANCH else []
    return [*models, config.LLM_MODEL]


async def _with_models(stage: str, call):
    """เรียก call(model) ด้วยโมเดลตามลำดับ — โมเดลเฉพาะขั้นที่ใช้ไม่ได้ให้ log แล้วลองตัวถัดไป โมเดลหลักล้มให้ raise ตามเดิม"""
    candidates = _candidate_models(stage)
    for i, model in enumerate(candidates):
        try:
            return await call(model)
        except Exception as e:  # noqa: BLE001
            if i == len(candidates) - 1:
                raise
            log.warning("โมเดล %s ใช้ไม่ได้ในขั้น %s ถอยไปใช้ %s: %s", model, stage, candidates[i + 1], str(e)[:160])


# อารมณ์ของประโยคล่าสุดที่ถอดเสียง (ตั้งใน transcribe_thai อ่านต่อด้วย last_emotion() ในงานเดียวกัน ไม่เปลี่ยนชนิดที่คืนของ transcribe_thai)
_last_emotion: contextvars.ContextVar = contextvars.ContextVar("qcrm_last_emotion", default=None)


def last_emotion() -> "emotion.Reading | None":
    return _last_emotion.get()


def clear_emotion() -> None:
    _last_emotion.set(None)


async def transcribe_thai(wav: bytes, phase: str = "") -> str:
    """ถอดเสียงสายเข้า — พรอมต์มีคำที่คาดว่าจะพูดในขั้นนี้ ต่างจาก _plain_transcript ที่ใช้เทียบ phonetic
    INBOUND_EMOTION: ให้ตัวถอดเสียงต่อท้ายป้ายอารมณ์จากน้ำเสียง แยกออกก่อนคืนข้อความ (ข้อความที่คืนไม่มีป้าย)"""
    _last_emotion.set(None)
    try:
        if config.BRAIN_MODE == "local":
            return await local_ai.transcribe(wav)  # บริการเสียงภายใน (ไม่รับพรอมต์คำใบ้ของขั้น)
        model = config.INBOUND_STT_MODEL or config.LLM_MODEL
        hint = _inbound_stt_hint(phase)
        if not config.INBOUND_EMOTION:
            return await _plain_transcript_with_model(wav, model, hint=hint)
        answer = await _plain_transcript_with_model(wav, model, hint=hint + emotion.PROMPT_SUFFIX)
        text, reading = emotion.parse_tag(answer)
        _last_emotion.set(reading)
        return text
    except Exception as e:  # noqa: BLE001 — ถอดไม่ได้ให้ตัดสินใจต่อด้วยข้อความว่าง
        log.warning("ถอดเสียงสายเข้าไม่ได้: %s", e)
        return ""


_INBOUND_SCHEMA = {
    "type": "object",
    "properties": {
        "tool": {"type": "string", "enum": ["quote", "book", "handoff", "recall", "none"]},
        "say": {"type": "string"},
        "branch_id": {"type": "string"},
        "package_id": {"type": "string"},
        "customer_name": {"type": "string"},
        "visit_date": {"type": "string"},
        "visit_time": {"type": "string"},
    },
    "required": ["tool", "say", "branch_id", "package_id", "customer_name", "visit_date", "visit_time"],
    "additionalProperties": False,
}
# โมเดลภาษาภายในตอบเฉพาะช่องที่บอทอ่านจริง: ประโยคที่พูดมาจากสคริปต์เสมอ (inbound_dialog ไม่อ่านฟิลด์ say) ถ้าให้เขียน say ด้วย
# จะเสียเวลาสร้างโทเคนเปล่า 60-80 โทเคนต่อเทิร์น (วัดบนเครื่องเช่า ~30 ms ต่อโทเคน = ~2 วินาทีต่อเทิร์น)
_LOCAL_INBOUND_SCHEMA = {
    **_INBOUND_SCHEMA,
    "properties": {key: value for key, value in _INBOUND_SCHEMA["properties"].items() if key != "say"},
    "required": [key for key in _INBOUND_SCHEMA["required"] if key != "say"],
}


_local_llm_stats ={"calls": 0, "fallbacks": 0, "last_error": ""}


def local_llm_stats() -> dict:
    """สถิติโมเดลภาษาภายในตั้งแต่เริ่มโปรเซส: จำนวนครั้งที่เรียก/ถอยไปจับคำ/สาเหตุล่าสุด (ใช้ดูตอนวัดสเปก)"""
    return dict(_local_llm_stats)


def reset_local_llm_stats() -> None:
    _local_llm_stats.update(calls=0, fallbacks=0, last_error="")


async def _local_llm_tool_json(transcript: str, has_visit: bool, today, offers: dict, phase: str) -> str:
    """ให้โมเดลภาษาภายในตัดสินเทิร์น (พรอมต์/schema เดียวกับโหมด llm) — ล้มหรือตอบใช้ไม่ได้ ถอยไปจับคำและนับไว้ ไม่ให้สายพัง"""
    _local_llm_stats["calls"] += 1
    prompt = inbound_dialog.intent_prompt(transcript, has_visit, today, offers, phase)
    try:
        fields = await local_llm.chat_json(prompt, _LOCAL_INBOUND_SCHEMA)
        if not inbound_ready(fields):
            raise RuntimeError("คำตอบของโมเดลภาษาภายในไม่ครบหรือ tool ไม่รู้จัก")
        if fields.get("tool") in ("quote", "book") and fields.get("branch_id") not in config.BRANCH_BY_ID:  # inbound-llm patch
            raise RuntimeError("local LLM returned unknown branch_id %r" % (fields.get("branch_id"),))
        log.info("local llm ok: tool=%s branch=%s", fields.get("tool"), fields.get("branch_id"))
        return json.dumps(fields, ensure_ascii=False)
    except RuntimeError as e:
        _local_llm_stats["fallbacks"] += 1
        _local_llm_stats["last_error"] = str(e)
        log.warning("โมเดลภาษาภายในใช้ไม่ได้ ถอยไปจับคำ: %s", e)
        return local_inbound.tool_json(transcript, has_visit, today, offers, phase)


async def inbound_tool_json(transcript: str, has_visit: bool, today, offers: dict, phase: str = "open") -> str:
    """ขอ JSON เครื่องมือหนึ่งเทิร์นสายเข้า — ใช้ intent_prompt และ _post เดิม · BRAIN_MODE=local: จับคำแทนโมเดล (local_inbound)"""
    log.info("backend: stt=%(stt)s llm=%(llm)s tts=%(tts)s", config.backend_names())  # inbound-llm patch
    if config.BRAIN_MODE != "local" and config.INBOUND_LLM == "local":
        return await _local_llm_tool_json(transcript, has_visit, today, offers, phase)
    if config.BRAIN_MODE == "local":
        if config.LOCAL_BRAIN == "llm":
            return await _local_llm_tool_json(transcript, has_visit, today, offers, phase)
        return local_inbound.tool_json(transcript, has_visit, today, offers, phase)
    if not config.OPENROUTER_API_KEY:
        raise RuntimeError("ยังไม่ได้ตั้ง OPENROUTER_API_KEY ในไฟล์ .env")
    body = {
        "models": _models(config.LLM_MODEL, config.LLM_FALLBACK_MODEL),
        "temperature": 0,
        "messages": [{"role": "user", "content": inbound_dialog.intent_prompt(transcript, has_visit, today, offers, phase)}],
        "response_format": {"type": "json_schema", "json_schema": {
            "name": "inbound_turn", "strict": True, "schema": _INBOUND_SCHEMA,
        }},
    }
    if config.LLM_PROVIDER_SORT:
        body["provider"] = {"sort": config.LLM_PROVIDER_SORT}
    payload = await _complete(body, inbound_ready)
    return (payload["choices"][0]["message"]["content"] or "").strip()


_CASE_SUMMARY_SCHEMA = {
    "type": "object",
    "properties": {
        "item": {"type": "string"},
        "detail": {"type": "string"},
        "overview": {"type": "string"},
    },
    "required": ["item", "detail", "overview"],
    "additionalProperties": False,
}


def _case_summary_ready(fields: dict) -> bool:
    return all(isinstance(fields.get(key), str) for key in ("item", "detail", "overview"))


async def case_summary_json(transcript: str, topic_id: str) -> dict:
    """สรุปเคสจากบทสนทนาทั้งสาย ใช้พรอมต์ของเรื่อง (topics/<เรื่อง>/prompt.txt) แต่ให้ตอบเป็น JSON
    เพื่อให้เจ้าหน้าที่เห็นโครงตั๋วเดิมเสมอ ผู้เรียกต้องตรวจผลและถอยไปใช้เทมเพลตเมื่อใช้ไม่ได้"""
    if config.BRAIN_MODE == "local":
        raise RuntimeError("โหมด local ไม่มีโมเดลสรุปเคส (ใช้เทมเพลตจากคำตอบที่เก็บไว้)")
    if not config.OPENROUTER_API_KEY:
        raise RuntimeError("ยังไม่ได้ตั้ง OPENROUTER_API_KEY ในไฟล์ .env")
    import topics
    prompt = chr(10).join([
        topics.catalog.get(topic_id).prompt,
        "",
        "ข้อความด้านล่างคือบทสนทนาที่ถอดจากเสียงโทรศัพท์ อาจมีคำเพี้ยน คำทักทาย และคำเติมปนอยู่",
        "ตอบเป็น JSON เท่านั้น มี 3 ช่อง",
        "- item: ชื่อสิ่งของที่หายสั้นๆ",
        "- detail: รายละเอียดเพิ่มเติมที่ลูกค้าบอกจริง เช่น สี ยี่ห้อ จุดที่วาง ช่วงเวลา เขียนให้อ่านรู้เรื่อง ตัดคำทักทาย ขอบคุณ และคำเติม ไม่ต้องทวนชื่อสิ่งของหรือสาขาซ้ำ เพราะมีช่องของตัวเองแล้ว",
        "- overview: สรุป 1-2 ประโยคเป็นภาษาทางการ",
        "ห้ามคาดเดาหรือเติมข้อมูลที่ไม่มีในบทสนทนา ช่องไหนไม่มีข้อมูลให้ใส่ ไม่ระบุในไฟล์เสียง",
        "",
        "บทสนทนา:",
        transcript,
    ])
    body = {
        "models": _models(config.LLM_MODEL, config.LLM_FALLBACK_MODEL),
        "temperature": 0,
        "messages": [{"role": "user", "content": prompt}],
        "response_format": {"type": "json_schema", "json_schema": {
            "name": "case_summary", "strict": True, "schema": _CASE_SUMMARY_SCHEMA,
        }},
    }
    if config.LLM_PROVIDER_SORT:
        body["provider"] = {"sort": config.LLM_PROVIDER_SORT}
    payload = await _complete(body, _case_summary_ready)
    return _parse_json((payload["choices"][0]["message"]["content"] or "").strip())


async def _plain_transcript(wav: bytes) -> str:
    """ถอดเสียงล้วน ไม่มีรายชื่อตัวเลือกมาชี้นำ — ใช้เทียบเสียงกับชื่อสาขา (phonetic.py) ล้มเหลวคืนค่าว่าง ไม่ทำให้สายล้ม"""
    try:
        return await _with_models(STAGE_BRANCH, lambda model: _plain_transcript_with_model(wav, model))
    except Exception as e:  # noqa: BLE001 — ขั้นเสริม ล้มแล้วใช้คำตอบของ AI ตามเดิม
        log.warning("ถอดเสียงล้วนไม่ได้ ใช้คำตอบของ AI ตามเดิม: %s", e)
        return ""


def _inbound_stt_hint(phase: str = "") -> str:
    """phase = ขั้นของสายที่กำลังรอคำตอบ ให้เฉพาะคำของขั้นนั้น เพราะรายการคำที่ไม่เกี่ยวทำให้โมเดลเติมคำเอง
    ("โอนสาย", "สมัคร" แทรกในคำตอบ) · ไม่ระบุขั้น = รายการเต็ม"""
    names = " ".join(
        str(branch.get("name") or branch.get("id") or "")
        for branch in config.BRANCHES[:40]
        if isinstance(branch, dict)
    )
    base = "นี่คือเสียงผู้โทรเข้าศูนย์บริการลูกค้า ถอดเฉพาะคำที่ผู้โทรพูด ห้ามใส่คำทักทายหรือคำต้อนรับที่ไม่ได้ยิน "
    tail = (
        "ถอดเป็นตัวอักษรไทยตามเสียงที่ได้ยินจริง ถ้าฟังได้ไม่ครบให้ถอดเท่าที่ได้ยิน ห้ามเดาคำที่ไม่ได้ยิน "
        "ถ้าไม่มีเสียงพูดเลยให้ตอบว่าง"
    )
    open_words = " ".join(topics.catalog.stt_open_hints)
    if not phase:
        return (
            f"{base}ผู้โทรมักพูดคำว่า {open_words} และชื่อสาขาเช่น {names}. "
            f"ถ้าลูกค้าแจ้งของหาย สิ่งของที่พบบ่อยคือ {' '.join(topics.catalog.stt_hints())}. {tail}"
        )
    if phase == "open":
        return f"{base}ผู้โทรมักพูดเรื่อง {open_words}. {tail}"
    if phase in ("branch", inbound_dialog.MEMBER_BRANCH_PHASE):  # ขั้นถามสาขาของสายสมัครสมาชิกก็รอชื่อสาขาเหมือนกัน
        return f"{base}ชื่อสาขาเช่น {names}. {tail}"
    if phase == "ask_name":
        return (
            f"{base}ผู้โทรกำลังบอกชื่อของตัวเอง (ชื่อคนไทย อาจมีนามสกุล) ถอดเป็นตัวอักษรไทยตามเสียงที่ได้ยิน "
            f"ถ้าได้ยินว่า ไม่ต้อง หรือ ไม่บอก ให้ถอดไว้ตามนั้น. {tail}"
        )
    if phase == "done":
        # ขั้นรอคำตอบว่าที่ทวนถูกไหม: คำปฏิเสธต้องไม่หาย (สายจริง "ไม่ถูก" ถูกถอดเป็น "ถูก" แล้วบอทบันทึกสาขาผิด)
        return (
            f"{base}ผู้โทรกำลังตอบคำถามว่าที่ทวนถูกต้องไหม มักตอบสั้นๆ เช่น ใช่ ถูกต้อง ไม่ใช่ ไม่ถูก ไม่ถูกต้อง ผิด "
            f"ถ้าได้ยินคำปฏิเสธ (ไม่ ไม่ใช่ ไม่ถูก) ต้องถอดคำว่า ไม่ ไว้ทุกครั้ง ห้ามตัดทิ้ง. {tail}"
        )
    words = " ".join(topics.catalog.stt_hints(phase))
    if words:
        return f"{base}คำที่อาจได้ยิน: {words}. {tail}"
    return f"{base}{tail}"


async def _plain_transcript_with_model(wav: bytes, model: str, hint: str = "") -> str:
    prompt = hint or (
        "ถอดเสียงพูดนี้เป็นตัวอักษรไทยตามเสียงที่ได้ยินจริง ถ้าเป็นชื่อสถานที่ให้เขียนทับศัพท์ตามเสียงที่ได้ยินจริง "
        "อย่าเดาให้เป็นคำที่คุ้นเคย ตอบเฉพาะข้อความที่ถอด"
    )
    body = {
        "models": _models(model, config.LLM_FALLBACK_MODEL),
        "temperature": 0,
        "messages": [{"role": "user", "content": [
            {"type": "input_audio", "input_audio": {"data": base64.b64encode(wav).decode(), "format": "wav"}},
            {"type": "text", "text": prompt},
        ]}],
    }
    if config.LLM_PROVIDER_SORT:
        body["provider"] = {"sort": config.LLM_PROVIDER_SORT}
    payload = await _complete(body, lambda _fields: False)
    return (payload["choices"][0]["message"]["content"] or "").strip()


async def classify(wav: bytes, stage: str, question: str, only: list[str] | None = None) -> Heard:
    """ฟังคำตอบของลูกค้าต่อคำถาม `question` ของขั้น `stage` → จัดเข้าตัวเลือกของขั้นนั้น (ไม่ตรงทุกตัวเลือก = UNCLEAR)
    only = จำกัดตัวเลือก (ถามย้ำสาขากำกวม เหลือ 2–3 สาขา) — AI ถูกบีบให้เลือกจากตัวเลือกแม้ลูกค้าพูดสาขาอื่น จึงถอดเสียงล้วนพร้อมกันแล้วเก็บไว้ใน
    heard.plain ให้ผู้เรียกตรวจ (phonetic.confirms) · เส้นทางนี้ไม่แก้คำตอบและไม่ตั้ง alternatives
    ขั้นถามสาขา: ถอดเสียงล้วนพร้อมกันอีกรอบ แล้วให้ phonetic.py แก้ถ้าเสียงที่ได้ยินใกล้สาขาอื่นชัดเจนกว่าที่ AI เลือก
    และบอก alternatives ถ้าเสียงกำกวมระหว่างหลายสาขา
    BRAIN_MODE=local: ถอดเสียงด้วยบริการเสียงภายในแล้วจับคำ ไม่เรียกโมเดลภาษา (ดู _classify_local)"""
    if config.BRAIN_MODE == "local":
        return await _classify_local(wav, stage, only)
    if only is not None:
        if stage == STAGE_BRANCH and config.BRANCH_PHONETIC:
            heard, plain = await asyncio.gather(_classify(wav, stage, question, only), _plain_transcript(wav))
            heard.plain = plain
            return heard
        return await _classify(wav, stage, question, only)
    if stage == STAGE_BRANCH and config.BRANCH_PHONETIC:
        heard, plain = await asyncio.gather(_classify(wav, stage, question), _plain_transcript(wav))
        picked = phonetic.pick_branch(plain, heard.answer, config.BRANCHES)
        if plain:
            log.info("สาขา: ถอดเสียงล้วนได้ %r — AI เลือก %s%s", plain, heard.answer,
                     f" → แก้เป็น {picked} (เสียงใกล้กว่า)" if picked != heard.answer else "")
        original, heard.answer, heard.plain = heard.answer, picked, plain
        if picked != original:
            # ถอดเสียงล้วนกับ AI ที่เห็นรายชื่อได้คนละสาขา — ไม่รู้ว่าฝั่งไหนถูก (สายจริง: "พระราม 9" ถูกถอดเป็น "39" กับ "รามอินทรา") ถามย้ำแทนเปลี่ยนเงียบๆ
            heard.alternatives = [original]
        else:
            alternatives = phonetic.ambiguous_alternatives(plain or heard.transcript, picked, config.BRANCH_AMBIGUOUS, config.BRANCH_BY_ID)
            if alternatives is None:
                # ไม่ได้ยินคำร่วมของกลุ่มชื่อซ้ำเลย (ถอดเพี้ยน) แต่สาขาที่เลือกอยู่ในกลุ่ม = ยังไม่รู้ว่าสาขาไหน ถามย้ำ
                alternatives = (phonetic.alternatives(plain, picked, config.BRANCHES)
                                or phonetic.unverified_group_alternatives(plain, picked, config.BRANCH_AMBIGUOUS, config.BRANCH_BY_ID))
            heard.alternatives = alternatives
        heard.unsupported = not heard.alternatives and picked != UNCLEAR and not phonetic.supports(plain, picked, config.BRANCHES)
        return heard
    return await _classify(wav, stage, question)


async def _classify_local(wav: bytes, stage: str, only: list[str] | None = None) -> Heard:
    """โหมด local: ถอดเสียงด้วยบริการเสียงภายใน → จัดเข้าตัวเลือกด้วยคำสำคัญ (local_rules) / ขั้นสาขาด้วยเสียงใกล้เคียง (phonetic)
    ถอดเสียงล้มเหลวให้ error ออกไป (สายจะบันทึกให้โทรกลับ) ไม่เดาคำตอบ"""
    text = await local_ai.transcribe(wav)
    if stage != STAGE_BRANCH:
        answer, declined = local_rules.understand(stage, text)
        return Heard(transcript=text, answer=answer, declined=declined)
    picked, alternatives = phonetic.pick_any_branch(text, config.BRANCHES, config.BRANCH_AMBIGUOUS, choices=only or ())
    if not picked and alternatives:  # กำกวมระหว่างหลายสาขา: เอาตัวแรกเป็นคำตอบ ที่เหลือให้สายถามย้ำ
        picked, alternatives = alternatives[0], alternatives[1:]
    if only is not None and picked not in only:
        picked, alternatives = "", []  # ถามย้ำจำกัดตัวเลือก ได้สาขานอกตัวเลือก = ไม่ชัด
    return Heard(transcript=text, answer=picked or UNCLEAR, declined=local_rules.is_declined(text),
                 alternatives=alternatives, plain=text)


async def _classify(wav: bytes, stage: str, question: str, only: list[str] | None = None) -> Heard:
    if not config.OPENROUTER_API_KEY:
        raise RuntimeError("ยังไม่ได้ตั้ง OPENROUTER_API_KEY ในไฟล์ .env")
    return await _with_models(stage, lambda model: _classify_with_model(wav, stage, question, only, model))


async def _classify_with_model(wav: bytes, stage: str, question: str, only: list[str] | None, model: str) -> Heard:
    allowed = options(stage, only)
    body = {
        "models": _models(model, config.LLM_FALLBACK_MODEL),
        "temperature": 0,
        "messages": [
            {"role": "system", "content": _system_prompt(stage, question, only)},
            {"role": "user", "content": [
                {"type": "input_audio", "input_audio": {"data": base64.b64encode(wav).decode(), "format": "wav"}},
                {"type": "text", "text": "ถอดเสียงตามที่กำหนด"},
            ]},
        ],
        "response_format": {"type": "json_schema", "json_schema": {"name": "heard", "strict": True, "schema": _schema()}},
    }
    if config.LLM_REASONING:
        body["reasoning"] = {"effort": config.LLM_REASONING}
    if config.LLM_PROVIDER_SORT:
        body["provider"] = {"sort": config.LLM_PROVIDER_SORT}
    payload = await _complete(body, classify_ready)
    log.info("OpenRouter model=%s provider=%s", payload.get("model"), payload.get("provider"))
    data = _parse_json(payload["choices"][0]["message"]["content"] or "{}")
    answer = data.get("answer") or UNCLEAR
    return Heard(
        transcript=(data.get("transcript") or "").strip(),
        answer=answer if answer in allowed else UNCLEAR,  # LLM ตอบค่าของขั้นอื่นมา = ไม่ตรงตัวเลือกของขั้นนี้
        declined=bool(data.get("declined")) and stage != STAGE_INTEREST,
    )


# inbound-llm patch: timing - wrap STT and LLM entry points so each call logs its own duration
import functools as _functools
import time as _time


def _timed(stage, fn):
    @_functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        started = _time.monotonic()
        try:
            return await fn(*args, **kwargs)
        finally:
            names = config.backend_names()
            backend = names["stt"] if stage == "stt" else names["llm"]
            log.info("timing: %s=%.2fs backend=%s", stage, _time.monotonic() - started, backend)
    return wrapper


inbound_tool_json = _timed("llm", inbound_tool_json)
