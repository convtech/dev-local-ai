"""บริการเสียงภายในองค์กร (STT/TTS ที่รันในวงเดียวกัน ไม่ผ่าน OpenRouter) — เปิดใช้ด้วย LOCAL_AI_URL ใน env

  POST {URL}/v1/audio/speech         JSON {"input": "..."}            → ไฟล์ wav (ความถี่ตามเครื่อง เช่น 48 kHz)
  POST {URL}/v1/audio/transcriptions multipart file + language=thai    → JSON {"text": "..."}
  (ถอดเสียงอยู่คนละพอร์ตได้: ตั้ง LOCAL_STT_URL ไม่ตั้ง = ใช้ LOCAL_AI_URL)

ข้อความ error บอกแค่ว่าติดต่อไม่ได้/สถานะอะไร ไม่ใส่ token"""
import asyncio

import aiohttp

import config

_gates: dict[asyncio.AbstractEventLoop, asyncio.Semaphore] = {}


def _base() -> str:
    base = config.LOCAL_AI_URL.rstrip("/")
    if not base:
        raise RuntimeError("ยังไม่ได้ตั้ง LOCAL_AI_URL (บริการเสียงภายใน)")
    return base


def _stt_base() -> str:
    """ที่อยู่บริการถอดเสียง: LOCAL_STT_URL ถ้าตั้งไว้ (แยกจากสร้างเสียง) ไม่งั้นใช้ที่เดียวกับ LOCAL_AI_URL"""
    return config.LOCAL_STT_URL.rstrip("/") or _base()


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {config.LOCAL_AI_TOKEN}"} if config.LOCAL_AI_TOKEN else {}


def _gate() -> asyncio.Semaphore:
    """จำกัดจำนวนคำขอสร้างเสียงที่ค้างอยู่พร้อมกัน (ต่อ event loop) — เครื่องปลายทางล่มเมื่อมีคำขอซ้อนกัน"""
    loop = asyncio.get_running_loop()
    gate = _gates.get(loop)
    if gate is None:
        gate = _gates[loop] = asyncio.Semaphore(config.LOCAL_TTS_CONCURRENCY)
    return gate


class _ClientError(RuntimeError):
    """คำขอผิด (4xx) ลองซ้ำก็ไม่ผ่าน"""


async def _post_speech(text: str) -> bytes:
    body = {"input": text}
    if config.LOCAL_TTS_VOICE:
        body["voice"] = config.LOCAL_TTS_VOICE
    timeout = aiohttp.ClientTimeout(total=config.LOCAL_TTS_TIMEOUT_SEC)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(f"{_base()}/v1/audio/speech", json=body, headers=_headers()) as r:
            data = await r.read()
            if r.status != 200:
                error = _ClientError if 400 <= r.status < 500 else RuntimeError
                raise error(f"HTTP {r.status}: {data[:200].decode(errors='replace')}")
            return data


async def speech(text: str) -> bytes:
    """ข้อความ → ไฟล์ wav ของบริการภายใน · ส่งทีละคำขอ และลองซ้ำเมื่อเจอ 5xx/ต่อไม่ได้ (4xx ไม่ลองซ้ำ)"""
    last: Exception | None = None
    async with _gate():
        for attempt in range(1 + config.LOCAL_TTS_RETRIES):
            if attempt:
                await asyncio.sleep(config.LOCAL_TTS_RETRY_DELAY_SEC * attempt)
            try:
                data = await _post_speech(text)
            except _ClientError:
                raise
            except (aiohttp.ClientError, TimeoutError) as e:
                last = RuntimeError(
                    f"ติดต่อบริการเสียงภายในไม่ได้ ({type(e).__name__}) — ตรวจ LOCAL_AI_URL และว่าเครื่องนั้นเปิดอยู่")
                last.__cause__ = e
                continue
            except RuntimeError as e:
                last = e
                continue
            if not data:
                last = RuntimeError("บริการเสียงภายในไม่ได้ส่งเสียงกลับมา")
                continue
            return data
    assert last is not None
    raise last


async def transcribe(wav: bytes) -> str:
    """ไฟล์ wav → ข้อความไทย"""
    form = aiohttp.FormData()
    form.add_field("file", wav, filename="speech.wav", content_type="audio/wav")
    form.add_field("language", "thai")
    timeout = aiohttp.ClientTimeout(total=config.LOCAL_STT_TIMEOUT_SEC)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(f"{_stt_base()}/v1/audio/transcriptions", data=form, headers=_headers()) as r:
                raw = await r.read()
                if r.status != 200:
                    raise RuntimeError(f"HTTP {r.status}: {raw[:200].decode(errors='replace')}")
                payload = await r.json(content_type=None)
    except (aiohttp.ClientError, TimeoutError) as e:
        raise RuntimeError(f"ติดต่อบริการเสียงภายในไม่ได้ ({type(e).__name__}) — ตรวจ LOCAL_STT_URL/LOCAL_AI_URL และว่าเครื่องนั้นเปิดอยู่") from e
    text = payload.get("text") if isinstance(payload, dict) else None
    if not isinstance(text, str):
        raise RuntimeError("บริการเสียงภายในตอบรูปแบบที่ไม่รู้จัก (ไม่มีฟิลด์ text)")
    return text.strip()
