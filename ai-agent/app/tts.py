"""แปลงข้อความเป็นไฟล์ wav 8kHz ที่ Asterisk 11 เล่นได้ (มี cache ตามข้อความ)
เสียงหลัก: Ara (x-ai/grok-voice-tts-1.0 ผ่าน OpenRouter) — ถ้าล้มใช้ edge-tts Premwadee แทน สายจะได้ไม่เงียบ"""
import asyncio
import contextlib
import hashlib
import io
import logging
import math
import os
import re
import struct
import uuid
import wave
from pathlib import Path

import aiohttp
import edge_tts

import config
import local_ai
import verify

log = logging.getLogger("tts")

_locks: dict[str, asyncio.Lock] = {}
OPENROUTER_SPEECH_URL = "https://openrouter.ai/api/v1/audio/speech"


async def _ffmpeg_to_pcm8k(data: bytes, input_args: list[str]) -> bytes:
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-hide_banner", "-loglevel", "error", *input_args, "-i", "pipe:0",
        "-f", "s16le", "-ar", "8000", "-ac", "1", "pipe:1",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    out, err = await proc.communicate(data)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {err.decode(errors='replace')}")
    return out


def _write_wav(path: Path, pcm: bytes) -> None:
    # เขียน header เองให้เป็น PCM 44 byte ธรรมดา (format_wav ของ Asterisk 11 อ่านได้แน่นอน)
    tmp = path.with_suffix(".tmp")
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(pcm)
    tmp.replace(path)


async def _edge_once(text: str, voice: str, tries: int = 2) -> bytes | None:
    for attempt in range(tries):
        try:
            mp3 = bytearray()
            async for chunk in edge_tts.Communicate(text, voice).stream():
                if chunk["type"] == "audio":
                    mp3 += chunk["data"]
            return await _ffmpeg_to_pcm8k(bytes(mp3), [])
        except edge_tts.exceptions.NoAudioReceived:
            if attempt + 1 < tries:
                await asyncio.sleep(0.3 + 0.3 * attempt)
    return None


class MixedVoice(Exception):
    """สังเคราะห์ด้วยเสียงหลักล้วนไม่สำเร็จ (ต้องใช้เสียงสำรองบางช่วง)"""


async def _edge_tts(text: str, allow_fallback: bool = True) -> bytes:
    # edge-tts (ฝั่ง Microsoft) ตอบ "No audio was received" แบบสุ่มบ่อยมากกับเสียงไทย ลองซ้ำมักผ่าน
    # → ลองทั้งประโยคหลายครั้ง ถ้ายังไม่ได้ค่อยแบ่งตามช่องว่าง และใช้เสียงสำรองเฉพาะช่วงที่ไม่ผ่านจริงๆ
    pcm = await _edge_once(text, config.EDGE_TTS_VOICE, tries=5)
    if pcm is not None:
        return pcm
    gap = b"\x00\x00" * int(8000 * 0.12)
    parts = []
    for piece in text.split():
        p = await _edge_once(piece, config.EDGE_TTS_VOICE, tries=3)
        if p is None:
            if not allow_fallback:
                raise MixedVoice(piece)
            log.warning("edge-tts %s พูดไม่ได้: %r → ใช้ %s แทนช่วงนี้", config.EDGE_TTS_VOICE, piece, config.EDGE_TTS_FALLBACK_VOICE)
            p = await _edge_once(piece, config.EDGE_TTS_FALLBACK_VOICE, tries=3)
        if p is None:
            raise RuntimeError(f"edge-tts สังเคราะห์ไม่ได้: {piece!r}")
        parts.append(p)
    return gap.join(parts)


async def _ara_tts(text: str) -> bytes:
    """POST /api/v1/audio/speech ได้ PCM 16-bit (Ara ตอบ 24kHz — อ่าน rate จาก Content-Type) แล้วแปลงเป็น 8kHz"""
    body = {"model": config.ARA_TTS_MODEL, "input": text, "voice": config.ARA_TTS_VOICE, "response_format": "pcm"}
    headers = {"Authorization": f"Bearer {config.OPENROUTER_API_KEY}", "X-Title": config.APP_TITLE}
    timeout = aiohttp.ClientTimeout(total=config.ARA_TTS_TIMEOUT_SEC)
    last = None
    for attempt in range(2):
        try:
            async with aiohttp.ClientSession(timeout=timeout) as s:
                async with s.post(OPENROUTER_SPEECH_URL, json=body, headers=headers) as r:
                    data = await r.read()
                    if r.status != 200:
                        raise RuntimeError(f"HTTP {r.status}: {data[:200].decode(errors='replace')}")
                    m = re.search(r"rate=(\d+)", r.headers.get("Content-Type", ""))
                    rate = m.group(1) if m else "24000"
            if len(data) < 320:
                raise RuntimeError("ไม่ได้รับเสียง")
            return await _ffmpeg_to_pcm8k(data, ["-f", "s16le", "-ar", rate, "-ac", "1"])
        except Exception as e:
            last = e
            if attempt == 0:
                await asyncio.sleep(0.5)
    raise RuntimeError(f"Ara TTS ล้มเหลว: {last}")


async def _local_tts(text: str) -> bytes:
    """เสียงจากบริการภายใน (wav ความถี่ตามเครื่อง) → PCM 8 kHz — header ของ wav บอก rate เอง ffmpeg อ่านเองได้"""
    return await _ffmpeg_to_pcm8k(await local_ai.speech(text), [])


def _local_on() -> bool:
    return config.TTS_PROVIDER == "local" and bool(config.LOCAL_AI_URL)


def _local_fallback_edge() -> bool:
    return config.LOCAL_TTS_FALLBACK == "edge"


async def _cached(key: str, text: str, make) -> str:
    path = config.TTS_DIR / f"{key}.wav"
    lock = _locks.setdefault(key, asyncio.Lock())
    async with lock:
        if path.exists():
            os.utime(path)  # แตะเวลาไฟล์ทุกครั้งที่ใช้ซ้ำ → retention.py ลบเฉพาะประโยคที่ไม่ได้ใช้นาน
        else:
            loop = asyncio.get_running_loop()
            t0 = loop.time()
            pcm = await make()
            _write_wav(path, pcm)
            log.info("TTS %.2fs %s", loop.time() - t0, text)
    return str(path.with_suffix(""))


def speakable(text: str) -> str:
    """แก้คำที่เสียง TTS อ่านผิด ตาม config.PRONUNCIATIONS (pronunciations.json) — ข้อความสคริปต์ที่บันทึก/แสดงยังเป็นคำเดิม
    แทนรอบเดียวโดยเลือกคำที่ยาวที่สุดก่อน ไม่ให้คำสั้นทับบางส่วนของคำยาว และไม่แทนผลที่แทนแล้วซ้ำเป็นทอดๆ"""
    rules = config.PRONUNCIATIONS
    if not rules or not text:
        return text
    pattern = "|".join(re.escape(word) for word in sorted(rules, key=len, reverse=True))
    return re.sub(pattern, lambda m: rules[m.group(0)], text)


def segments(text: str) -> list[str]:
    """แยกข้อความเป็นท่อนก่อนคำใน config.SPLIT_BEFORE (ที่ไม่ได้ขึ้นต้นข้อความอยู่แล้ว)
    เหตุผล: เสียง Ara อ่าน "สามารถ" เพี้ยนเป็น สา-มา-รส ~14% เมื่อต่อท้ายชื่อ แต่ขึ้นต้นประโยคอ่านถูกทุกครั้ง (วัด 64/64)
    แยกท่อนแล้วคำนั้นจึงขึ้นต้นประโยคของตัวเอง โดยไม่ต้องเปลี่ยนตัวสะกด"""
    words = config.SPLIT_BEFORE
    if not words or not text:
        return [text]
    pattern = "(?=" + "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True)) + ")"
    parts = [p.strip() for p in re.split(pattern, text)]
    return [p for p in parts if p] or [text]


SLICE_BYTES = 6400  # 0.4 วินาทีที่ 8 kHz 16-bit — สายออกสั่ง STREAM FILE ทีละชิ้นระหว่างที่เสียงที่เหลือยังถูกสร้าง


def _edge_key(text: str) -> str:
    return hashlib.sha1(f"edge||{config.EDGE_TTS_VOICE}|{text}".encode()).hexdigest()[:20]


def _cached_pcm(text: str) -> bytes | None:
    """ไฟล์ที่ synthesize เคยเขียนไว้ ใช้ซ้ำได้โดยไม่ยิง TTS"""
    keys = []
    if _local_on():
        keys.append(_local_key(text))
    if config.TTS_PROVIDER == "ara" and config.OPENROUTER_API_KEY:
        keys.append(_ara_key(text))
    if _edge_cache_allowed():
        keys.append(_edge_key(text))
    for key in keys:
        path = config.TTS_DIR / f"{key}.wav"
        if path.exists():
            os.utime(path)
            return _read_pcm(str(path.with_suffix("")))
    return None


def _edge_cache_allowed() -> bool:
    """เสียง edge ที่เคยแคชไว้ ใช้เล่นได้เมื่อ edge เป็นเสียงที่ยอมรับตามที่ตั้งไว้ · โหมด local ที่ปิดเสียงสำรอง (ค่าเริ่มต้น)
    ต้องไม่เล่นเสียง edge จากแคชเก่าแทนเสียงของบริการภายใน ไม่งั้นเสียงจะเปลี่ยนไปมาตามว่าประโยคไหนเคยถูกแคชเป็น edge"""
    return _local_fallback_edge() if _local_on() else True


class _VoiceUse:
    def __init__(self) -> None:
        self.edge = not (_local_on() or (config.TTS_PROVIDER == "ara" and config.OPENROUTER_API_KEY))


def _closing(chunks):
    """async for ไม่ปิด generator ข้างในเมื่อออกกลางคัน ต้องปิดเองให้ session/ffmpeg ถูกเก็บทันที"""
    return contextlib.aclosing(chunks) if hasattr(chunks, "aclose") else contextlib.nullcontext(chunks)


async def _ffmpeg_stdin(chunks, input_args: list[str]):
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-hide_banner", "-loglevel", "error", *input_args, "-i", "pipe:0",
        "-f", "s16le", "-ar", "8000", "-ac", "1", "pipe:1",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None

    async def feed() -> None:
        try:
            async with _closing(chunks) as source:
                async for chunk in source:
                    if chunk:
                        proc.stdin.write(chunk)
                        await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            proc.stdin.close()

    feeder = asyncio.create_task(feed())
    finished = False
    try:
        while True:
            data = await proc.stdout.read(3200)
            if not data:
                break
            yield data
        finished = True
    finally:
        if finished:
            await feeder
        else:
            # ผู้ฟังหยุดกลางคัน (พูดแทรก/วางสาย) ต้องเก็บ task และ ffmpeg เอง ไม่งั้นค้างจน GC ทิ้ง
            feeder.cancel()
            await asyncio.gather(feeder, return_exceptions=True)
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
        err = await proc.stderr.read()
        code = await proc.wait()
        if finished and code != 0:
            raise RuntimeError(f"ffmpeg failed: {err.decode(errors='replace')[:200]}")


async def _ara_live(text: str):
    body = {"model": config.ARA_TTS_MODEL, "input": text, "voice": config.ARA_TTS_VOICE, "response_format": "pcm"}
    headers = {"Authorization": f"Bearer {config.OPENROUTER_API_KEY}", "X-Title": config.APP_TITLE}
    timeout = aiohttp.ClientTimeout(total=config.ARA_TTS_TIMEOUT_SEC)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(OPENROUTER_SPEECH_URL, json=body, headers=headers) as response:
            if response.status != 200:
                data = await response.read()
                raise RuntimeError(f"HTTP {response.status}: {data[:200].decode(errors='replace')}")
            match = re.search(r"rate=(\d+)", response.headers.get("Content-Type", ""))
            rate = match.group(1) if match else "24000"
            pcm_args = ["-f", "s16le", "-ar", rate, "-ac", "1"]
            async with _closing(_ffmpeg_stdin(response.content.iter_chunked(8192), pcm_args)) as stream:
                async for pcm in stream:
                    yield pcm


async def _edge_live(text: str):
    async def mp3():
        async with _closing(edge_tts.Communicate(text, config.EDGE_TTS_VOICE).stream()) as stream:
            async for chunk in stream:
                if chunk["type"] == "audio":
                    yield chunk["data"]

    async with _closing(_ffmpeg_stdin(mp3(), ["-f", "mp3"])) as stream:
        async for pcm in stream:
            yield pcm


async def _live_pcm(text: str, clean: bool = False, how: _VoiceUse | None = None):
    """ส่ง PCM 8 kHz ทีละก้อนจากผู้ให้เสียง ก้อนแรกออกก่อนที่ทั้งประโยคจะเสร็จ"""
    if how is None:
        how = _VoiceUse()
    if _local_on():
        try:
            pcm = await _local_tts(text)
            if not pcm:
                raise RuntimeError("ไม่ได้รับเสียง")
            yield pcm
            return
        except Exception as e:
            if clean or not _local_fallback_edge():
                raise
            how.edge = True
            log.warning("%s → ใช้ %s แทน: %s", e, config.EDGE_TTS_VOICE, text)
    elif config.TTS_PROVIDER == "ara" and config.OPENROUTER_API_KEY:
        got = False
        try:
            async with _closing(_ara_live(text)) as stream:
                async for chunk in stream:
                    got = True
                    yield chunk
            if got:
                return
            raise RuntimeError("ไม่ได้รับเสียง")
        except Exception as e:
            if clean or got:
                raise
            how.edge = True
            log.warning("%s → ใช้ %s แทน: %s", e, config.EDGE_TTS_VOICE, text)
    how.edge = True
    got = False
    try:
        async with _closing(_edge_live(text)) as stream:
            async for chunk in stream:
                got = True
                yield chunk
        if not got:
            raise RuntimeError("ไม่ได้รับเสียง")
    except Exception:
        if got:
            raise
        pcm = await _edge_tts(text, allow_fallback=not clean)
        if pcm:
            yield pcm


async def _pcm_chunks(text: str, clean: bool = False):
    key = _primary_key(text)
    lock = _locks.setdefault(key, asyncio.Lock())
    async with lock:
        cached = _cached_pcm(text)
        if cached:
            yield cached
            return
        how = _VoiceUse()
        collected = bytearray()
        async with _closing(_live_pcm(text, clean, how)) as stream:
            async for chunk in stream:
                if not chunk:
                    continue
                collected.extend(chunk)
                yield chunk
        if len(collected) < 320:
            raise RuntimeError("ไม่ได้รับเสียง")
        cache_key = _edge_key(text) if how.edge else _primary_key(text)
        _write_wav(config.TTS_DIR / f"{cache_key}.wav", bytes(collected))


async def iter_pcm(text: str, clean: bool = False):
    """ส่ง PCM 8 kHz ของข้อความที่พูดได้ ท่อนแรกเริ่มออกก่อนท่อนถัดไปจะเสร็จ และทุกท่อนเริ่มสร้างพร้อมกัน"""
    parts = segments(speakable(text))
    gap = b"\x00\x00" * int(8 * config.SPLIT_GAP_MS) if len(parts) > 1 else b""
    queues: list[asyncio.Queue] = [asyncio.Queue() for _ in parts]

    async def feed(part: str, queue: asyncio.Queue) -> None:
        try:
            async with _closing(_pcm_chunks(part, clean)) as stream:
                async for chunk in stream:
                    if chunk:
                        await queue.put(chunk)
        except Exception as exc:
            await queue.put(exc)
        finally:
            await queue.put(None)

    tasks = [asyncio.create_task(feed(part, queue)) for part, queue in zip(parts, queues)]
    try:
        await asyncio.sleep(0)
        for index, queue in enumerate(queues):
            while True:
                item = await queue.get()
                if item is None:
                    break
                if isinstance(item, Exception):
                    raise item
                yield item
            if gap and index < len(queues) - 1:
                yield gap
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def write_slice(pcm: bytes) -> str:
    """ไฟล์ wav สั้นสำหรับ STREAM FILE ระหว่างที่เสียงที่เหลือยังมาไม่ครบ"""
    path = config.TTS_DIR / f"live-{uuid.uuid4().hex[:12]}.wav"
    _write_wav(path, pcm)
    return str(path.with_suffix(""))


async def synthesize(text: str, clean: bool = False) -> str:
    """คืน path (ไม่มีนามสกุล) สำหรับ STREAM FILE
    clean=True: ห้ามใช้เสียงสำรองปน (raise MixedVoice) — ใช้ตอน prewarm ประโยคตายตัว
    cache ผูกกับข้อความหลังแก้คำอ่าน → แก้ pronunciations.json แล้วได้เสียงใหม่ ไม่ใช้เสียงที่อ่านผิดเดิม
    ข้อความที่ต้องแยกท่อน (segments) สร้างเสียงทุกท่อนพร้อมกัน (cache แยกกัน) แล้วต่อเป็นไฟล์เดียว
    — สร้างพร้อมกันเพราะประโยคยืนยันสร้างสดกลางสาย ลูกค้ารอ TTS อยู่ ทีละท่อนจะรอนานเป็นทวีคูณ"""
    parts = segments(speakable(text))
    if len(parts) == 1:
        return await _synthesize_one(parts[0], clean)
    paths = await asyncio.gather(*(_synthesize_one(p, clean) for p in parts))
    return await join(paths, [config.SPLIT_GAP_MS] * (len(paths) - 1))


def _local_key(text: str) -> str:
    voice = config.LOCAL_TTS_VOICE
    return hashlib.sha1(f"local|{voice}|{text}".encode()).hexdigest()[:20]


def _primary_key(text: str) -> str:
    """key ของเสียงหลักที่ตั้งไว้ (ใช้ตั้งชื่อไฟล์ cache) — ไม่มีเสียงหลักใช้ key ของ edge"""
    if _local_on():
        return _local_key(text)
    if config.TTS_PROVIDER == "ara" and config.OPENROUTER_API_KEY:
        return _ara_key(text)
    return _edge_key(text)


def _ara_key(text: str) -> str:
    return hashlib.sha1(f"ara|{config.ARA_TTS_MODEL}|{config.ARA_TTS_VOICE}|{text}".encode()).hexdigest()[:20]


async def ensure_verified(text: str) -> str:
    """synthesize แล้วตรวจทานเสียงแต่ละท่อน (verify.py) — อ่านไม่ตรงข้อความให้สร้างใหม่แล้วแทนไฟล์เดิม คืน path เดียวกับ synthesize
    ไฟล์เสียงใช้ได้ตั้งแต่ synthesize เสร็จ การตรวจทานทำต่อจากนั้น จึงไม่ทำให้สายที่รอเสียงนี้อยู่ช้าลง — เรียกจากงานเบื้องหลังเท่านั้น
    ตรวจแล้วทำเครื่องหมายไว้ (<ไฟล์>.ok) ไม่ตรวจซ้ำทุกสาย · ตรวจไม่ได้ (LLM ล่ม) ใช้เสียงเดิม ไม่ raise"""
    path = await synthesize(text)
    if not (config.TTS_VERIFY and config.TTS_PROVIDER == "ara" and config.OPENROUTER_API_KEY):
        return path
    parts = segments(speakable(text))
    paths = [str(config.TTS_DIR / _ara_key(p)) for p in parts]
    replaced = False
    for part, part_path in zip(parts, paths):
        if Path(part_path + ".wav").exists():  # ไม่มี = ท่อนนี้ใช้เสียงสำรอง (edge) ไม่ตรวจ
            replaced = await _verify_part(part, part_path) or replaced
    if replaced and len(parts) > 1:
        await join(paths, [config.SPLIT_GAP_MS] * (len(paths) - 1), rebuild=True)
    return path


async def _verify_part(text: str, path_no_ext: str) -> bool:
    """ฟังทวนไฟล์เสียงหนึ่งท่อน → True ถ้าแทนไฟล์ด้วยเทคใหม่ที่อ่านตรงกว่า"""
    marker, wav_path = Path(path_no_ext + ".ok"), Path(path_no_ext + ".wav")
    async with _locks.setdefault("verify-" + path_no_ext, asyncio.Lock()):
        if marker.exists():
            return False
        best = None
        try:
            gap, missing = verify.problem(text, await verify.transcribe(wav_path.read_bytes()))
            for _ in range(config.TTS_VERIFY_RETRIES):
                if gap < config.TTS_VERIFY_MAX_GAP:
                    break
                log.info("TTS อ่านไม่ตรง (%s) สร้างใหม่: %s", missing, text)
                pcm = await _ara_tts(text)
                new_gap, new_missing = verify.problem(text, await verify.transcribe(_wav_bytes(pcm)))
                if new_gap < gap:
                    gap, missing, best = new_gap, new_missing, pcm
        except Exception as e:
            log.warning("ตรวจทานเสียงไม่ได้ ใช้เสียงที่มี (จะตรวจใหม่ครั้งหน้า): %s — %s", e, text)
            return False
        if best is not None:
            _write_wav(wav_path, best)
        if gap >= config.TTS_VERIFY_MAX_GAP:
            log.warning("TTS ยังอ่านไม่ตรงหลังสร้างใหม่ %d ครั้ง (%s) ใช้เทคที่ตรงที่สุด: %s",
                        config.TTS_VERIFY_RETRIES, missing, text)
        marker.touch()
        return best is not None


def _wav_bytes(pcm: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(pcm)
    return buf.getvalue()


def drop_orphan_markers() -> int:
    """ลบเครื่องหมายตรวจทาน (.ok) ที่ไฟล์เสียงถูกลบไปแล้ว (retention) — คืนจำนวนที่ลบ"""
    dropped = 0
    for marker in config.TTS_DIR.glob("*.ok"):
        if not marker.with_suffix(".wav").exists():
            marker.unlink(missing_ok=True)
            dropped += 1
    return dropped


async def _synthesize_one(text: str, clean: bool) -> str:
    if _local_on():
        try:
            return await _cached(_local_key(text), text, lambda: _local_tts(text))
        except Exception as e:
            if clean or not _local_fallback_edge():
                raise  # prewarm: ลองใหม่รอบหน้า ไม่เก็บเสียง edge ไว้แทนเสียงหลักของประโยคตายตัว
            log.warning("%s → ใช้ %s แทน: %s", e, config.EDGE_TTS_VOICE, text)
    elif config.TTS_PROVIDER == "ara" and config.OPENROUTER_API_KEY:
        key = _ara_key(text)
        try:
            return await _cached(key, text, lambda: _ara_tts(text))
        except Exception as e:
            if clean:
                raise  # prewarm: ลองใหม่รอบหน้า ไม่เก็บเสียง edge ไว้แทนเสียง Ara ของประโยคตายตัว
            # cache แยก key ของ edge — รอบหน้าจะลอง Ara ใหม่ ไม่ติดเสียง edge ถาวร
            log.warning("%s → ใช้ %s แทน: %s", e, config.EDGE_TTS_VOICE, text)
    key = hashlib.sha1(f"edge||{config.EDGE_TTS_VOICE}|{text}".encode()).hexdigest()[:20]
    return await _cached(key, text, lambda: _edge_tts(text, allow_fallback=not clean))


def _read_pcm(path_no_ext: str) -> bytes:
    with wave.open(path_no_ext + ".wav", "rb") as w:
        return w.readframes(w.getnframes())


def _trim(pcm: bytes, threshold: int = 300, keep_ms: int = 30) -> bytes:
    """ตัดเงียบหัว-ท้ายของคำที่สังเคราะห์ (เหลือ keep_ms) ให้ต่อคำแล้วไม่มีช่องว่างเกินจำเป็น"""
    samples = struct.unpack(f"<{len(pcm) // 2}h", pcm[: len(pcm) // 2 * 2])
    idx = [i for i, v in enumerate(samples) if abs(v) > threshold]
    if not idx:
        return pcm
    keep = 8 * keep_ms
    return pcm[max(0, idx[0] - keep) * 2:(min(len(samples), idx[-1] + keep)) * 2]


async def join(parts: list[str], gaps_ms: list[int], rebuild: bool = False) -> str:
    """ต่อไฟล์เสียงที่แคชไว้แล้ว (path ไม่มีนามสกุล) เป็นไฟล์เดียว คั่นด้วยเสียงเงียบ gaps_ms[i] ระหว่างท่อนที่ i กับ i+1
    ไฟล์ที่ต่อแล้วแคชตามรายการที่ต่อ และถูกแตะเวลาไฟล์ทุกครั้งที่ใช้ซ้ำ (retention.py ลบเฉพาะไฟล์ที่ไม่ได้ใช้นาน)"""
    key = "join-" + hashlib.sha1("|".join([*parts, *map(str, gaps_ms)]).encode()).hexdigest()[:20]
    path = config.TTS_DIR / f"{key}.wav"
    if path.exists() and not rebuild:  # rebuild: มีท่อนถูกแทนด้วยเทคใหม่ ต้องต่อใหม่
        os.utime(path)
    else:
        out = b""
        for i, part in enumerate(parts):
            out += _trim(_read_pcm(part))
            if i < len(gaps_ms):
                out += b"\x00\x00" * int(8 * gaps_ms[i])
        _write_wav(path, out)
    return str(path.with_suffix(""))


SILENCE_SEC = 0.25  # ความยาวของไฟล์ silence250.wav


def make_silence() -> str:
    """เสียงเงียบจริง SILENCE_SEC (0.25) วินาที — เล่นซ้ำๆ ระหว่างรอผู้โทร/รอ AI ให้ส่งเสียงออกต่อเนื่อง
    และต่อท้ายประโยคสุดท้ายก่อนวางสาย (ผู้ให้บริการสายนอกตัดสายถ้าฝั่งเราไม่ส่งเสียงเกิน ~9–10 วินาที — ทดสอบด้วย dialplan เปล่าแล้ว)"""
    path = config.TTS_DIR / "silence250.wav"
    if not path.exists():
        _write_wav(path, b"\x00\x00" * int(8000 * SILENCE_SEC))
    return str(path.with_suffix(""))


def make_beep() -> str:
    """เสียง 'ติ๊ด' สั้นๆ บอกผู้โทรว่าพูดได้แล้ว (image นี้ไม่มีไฟล์เสียงของ Asterisk)"""
    path = config.TTS_DIR / "beep.wav"
    if not path.exists():
        n = int(8000 * 0.15)
        pcm = b"".join(
            struct.pack("<h", int(6000 * math.sin(2 * math.pi * 880 * i / 8000) * min(1, i / 80, (n - i) / 80)))
            for i in range(n)
        )
        _write_wav(path, pcm)
    return str(path.with_suffix(""))
