"""LLM (ผ่าน OpenRouter): ฟังเสียงลูกค้า (ไม่ต้อง STT แยก) แล้วจัดคำตอบเข้าตัวเลือกของคำถามที่เพิ่งถามไป"""
import asyncio
import base64
import json
import logging
import re
from dataclasses import dataclass, field

import aiohttp

import booking
import config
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


async def _post(body: dict) -> dict:
    """เรียก OpenRouter — ล้มชั่วคราว (429 / 5xx / timeout) ลองซ้ำสูงสุด 3 ครั้ง
    body["models"] มีโมเดลสำรอง — ครั้งแรกล้มจะส่งตรงไปโมเดลสำรอง ไม่รอให้ OpenRouter สลับให้เอง"""
    headers = {"Authorization": f"Bearer {config.OPENROUTER_API_KEY}", "X-Title": config.APP_TITLE}
    last: Exception | None = None
    for attempt in range(3):
        if attempt and len(body.get("models", [])) > 1:
            body = {**body, "models": body["models"][1:]}
        try:
            async with _http().post(OPENROUTER_URL, json=body, headers=headers) as r:
                payload = await r.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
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


async def _plain_transcript(wav: bytes) -> str:
    """ถอดเสียงล้วน ไม่มีรายชื่อตัวเลือกมาชี้นำ — ใช้เทียบเสียงกับชื่อสาขา (phonetic.py) ล้มเหลวคืนค่าว่าง ไม่ทำให้สายล้ม"""
    try:
        return await _with_models(STAGE_BRANCH, lambda model: _plain_transcript_with_model(wav, model))
    except Exception as e:  # noqa: BLE001 — ขั้นเสริม ล้มแล้วใช้คำตอบของ AI ตามเดิม
        log.warning("ถอดเสียงล้วนไม่ได้ ใช้คำตอบของ AI ตามเดิม: %s", e)
        return ""


async def _plain_transcript_with_model(wav: bytes, model: str) -> str:
    body = {
        "models": _models(model, config.LLM_FALLBACK_MODEL),
        "temperature": 0,
        "messages": [{"role": "user", "content": [
            {"type": "input_audio", "input_audio": {"data": base64.b64encode(wav).decode(), "format": "wav"}},
            {"type": "text", "text": "ถอดเสียงพูดนี้เป็นตัวอักษรไทยตามเสียงที่ได้ยินจริง ถ้าเป็นชื่อสถานที่ให้เขียนทับศัพท์ตามเสียงที่ได้ยินจริง "
                                     "อย่าเดาให้เป็นคำที่คุ้นเคย ตอบเฉพาะข้อความที่ถอด"},
        ]}],
    }
    if config.LLM_PROVIDER_SORT:
        body["provider"] = {"sort": config.LLM_PROVIDER_SORT}
    payload = await _post(body)
    return (payload["choices"][0]["message"]["content"] or "").strip()


async def classify(wav: bytes, stage: str, question: str, only: list[str] | None = None) -> Heard:
    """ฟังคำตอบของลูกค้าต่อคำถาม `question` ของขั้น `stage` → จัดเข้าตัวเลือกของขั้นนั้น (ไม่ตรงทุกตัวเลือก = UNCLEAR)
    only = จำกัดตัวเลือก (ถามย้ำสาขากำกวม เหลือ 2–3 สาขา) — AI ถูกบีบให้เลือกจากตัวเลือกแม้ลูกค้าพูดสาขาอื่น จึงถอดเสียงล้วนพร้อมกันแล้วเก็บไว้ใน
    heard.plain ให้ผู้เรียกตรวจ (phonetic.confirms) · เส้นทางนี้ไม่แก้คำตอบและไม่ตั้ง alternatives
    ขั้นถามสาขา: ถอดเสียงล้วนพร้อมกันอีกรอบ แล้วให้ phonetic.py แก้ถ้าเสียงที่ได้ยินใกล้สาขาอื่นชัดเจนกว่าที่ AI เลือก
    และบอก alternatives ถ้าเสียงกำกวมระหว่างหลายสาขา"""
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
    payload = await _post(body)
    log.info("OpenRouter model=%s provider=%s", payload.get("model"), payload.get("provider"))
    data = _parse_json(payload["choices"][0]["message"]["content"] or "{}")
    answer = data.get("answer") or UNCLEAR
    return Heard(
        transcript=(data.get("transcript") or "").strip(),
        answer=answer if answer in allowed else UNCLEAR,  # LLM ตอบค่าของขั้นอื่นมา = ไม่ตรงตัวเลือกของขั้นนี้
        declined=bool(data.get("declined")) and stage != STAGE_INTEREST,
    )
