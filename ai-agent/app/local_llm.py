"""โมเดลภาษาภายในองค์กร (รันในวงเดียวกัน ไม่ผ่าน OpenRouter) — เปิดใช้ด้วย LOCAL_LLM_URL ใน env · รูปแบบ API เลือกด้วย LOCAL_LLM_API

  ollama (ค่าเริ่มต้น):
    POST {URL}/api/chat  JSON {"model", "messages", "stream": false, "think": false, "format": <JSON schema>}
                         → {"message": {"content": "<json>"}}
  openai (vLLM, llama.cpp server ฯลฯ):
    POST {URL}/v1/chat/completions  JSON {"model", "messages", "stream": false,
                                          "response_format": {"type": "json_schema", ...}, "chat_template_kwargs": {"enable_thinking": false}}
                         → {"choices": [{"message": {"content": "<json>"}}]}

ข้อความ error บอกแค่ว่าติดต่อไม่ได้/สถานะอะไร ไม่ใส่ token"""
import json
import re

import aiohttp

import config

# Qwen3 อาจพ่นส่วนคิดมาก่อนคำตอบแม้สั่งปิด — ตัดทิ้งก่อน parse
_THINK = re.compile(r"<think>.*?</think>", re.DOTALL)
_SCHEMA_NAME = "answer"  # ชื่อ schema ที่ส่งให้ response_format (บังคับต้องมีชื่อ)


def _base() -> str:
    base = config.LOCAL_LLM_URL.rstrip("/")
    if not base:
        raise RuntimeError("ยังไม่ได้ตั้ง LOCAL_LLM_URL (โมเดลภาษาภายใน)")
    return base


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {config.LOCAL_LLM_TOKEN}"} if config.LOCAL_LLM_TOKEN else {}


def _request(prompt: str, schema: dict) -> tuple[str, dict]:
    """(URL เต็ม, เนื้อคำขอ) ตามรูปแบบ API ที่ตั้งไว้"""
    base = _base()
    messages = [{"role": "user", "content": prompt}]
    if config.LOCAL_LLM_API == "ollama":
        return f"{base}/api/chat", {
            "model": config.LOCAL_LLM_MODEL, "messages": messages, "stream": False, "think": False, "format": schema,
        }
    if config.LOCAL_LLM_API == "openai":
        root = base[:-3] if base.endswith("/v1") else base  # ใส่ URL มี /v1 มาแล้วก็ไม่ซ้ำ
        return f"{root}/v1/chat/completions", {
            "model": config.LOCAL_LLM_MODEL, "messages": messages, "stream": False,
            "response_format": {"type": "json_schema", "json_schema": {"name": _SCHEMA_NAME, "schema": schema, "strict": True}},
            "chat_template_kwargs": {"enable_thinking": False},
        }
    raise RuntimeError(f"LOCAL_LLM_API ไม่รู้จัก ({config.LOCAL_LLM_API!r}) — ใช้ ollama หรือ openai")


def _content(payload) -> str:
    """ข้อความตอบจากผลของ API ตามรูปแบบที่ตั้งไว้ · ไม่มี = ยก RuntimeError บอกว่าขาดช่องไหน"""
    if config.LOCAL_LLM_API == "openai":
        choices = payload.get("choices") if isinstance(payload, dict) else None
        message = choices[0].get("message") if isinstance(choices, list) and choices and isinstance(choices[0], dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise RuntimeError(
                "โมเดลภาษาภายในตอบรูปแบบที่ไม่รู้จัก (ไม่มี choices[0].message.content — "
                "ถ้าเปิด reasoning parser ของ vLLM คำตอบอาจไปอยู่ในส่วนคิดทั้งหมด ลองปิดโหมดคิดของโมเดล)")
        return content
    message = payload.get("message") if isinstance(payload, dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str):
        raise RuntimeError("โมเดลภาษาภายในตอบรูปแบบที่ไม่รู้จัก (ไม่มี message.content)")
    return content


async def chat_json(prompt: str, schema: dict) -> dict:
    """ส่งพรอมต์หนึ่งข้อความ ขอคำตอบเป็น JSON ตาม schema · ล้มทุกกรณี (ต่อไม่ได้/เกินเวลา/HTTP ไม่ 200/ไม่ใช่ JSON object) ยก RuntimeError"""
    url, body = _request(prompt, schema)
    timeout = aiohttp.ClientTimeout(total=config.LOCAL_LLM_TIMEOUT_SEC)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(url, json=body, headers=_headers()) as r:
                raw = await r.read()
                if r.status != 200:
                    raise RuntimeError(f"HTTP {r.status}: {raw[:200].decode(errors='replace')}")
                payload = json.loads(raw)
    except (aiohttp.ClientError, TimeoutError) as e:
        raise RuntimeError(f"ติดต่อโมเดลภาษาภายในไม่ได้ ({type(e).__name__}) — ตรวจ LOCAL_LLM_URL และว่าเครื่องนั้นเปิดอยู่") from e
    except json.JSONDecodeError as e:
        raise RuntimeError("โมเดลภาษาภายในตอบรูปแบบที่ไม่รู้จัก (ไม่ใช่ JSON)") from e
    try:
        answer = json.loads(_THINK.sub("", _content(payload)).strip())
    except json.JSONDecodeError as e:
        raise RuntimeError("คำตอบของโมเดลภาษาภายในไม่ใช่ JSON") from e
    if not isinstance(answer, dict):
        raise RuntimeError("คำตอบของโมเดลภาษาภายในไม่ใช่ JSON object")
    return answer
