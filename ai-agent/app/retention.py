"""ลบไฟล์เสียงลูกค้าที่อัดไว้ และไฟล์เสียง AI ที่ cache ไว้ (มีชื่อลูกค้าอยู่ในประโยค) เมื่ออายุเกิน RETENTION_DAYS
เสียงที่อัดไม่เคยถูกใช้ซ้ำหลังถอดความเสร็จ ส่วน cache เสียง AI ถูกแตะเวลาไฟล์ (mtime) ทุกครั้งที่ใช้ (tts._cached)
ประโยคที่ใช้อยู่เป็นประจำจึงไม่หาย — ประโยคของลูกค้าที่ไม่ได้โทรหานานจะถูกลบและสร้างใหม่เมื่อจำเป็น"""
import asyncio
import logging
import time
from pathlib import Path

import config
import tts

log = logging.getLogger("retention")

SECONDS_PER_DAY = 86400
# ไฟล์ใน TTS_DIR ที่ AGI เล่นตรงๆ โดยไม่ผ่าน cache (tts.make_beep / make_silence สร้างใหม่ให้ถ้าหาย แต่ไม่ควรลบตอนกำลังเล่น)
PROTECTED_TTS_FILES = frozenset({"beep.wav", "silence250.wav"})


def purge_old_files(directory: Path, max_age_days: float, *, keep: frozenset[str] = frozenset(),
                    now: float | None = None) -> int:
    """ลบไฟล์ *.wav ในโฟลเดอร์ (ไม่รวมโฟลเดอร์ย่อย) ที่แก้ไขล่าสุดนานกว่า max_age_days วัน — คืนจำนวนที่ลบ
    max_age_days <= 0 = ปิดการลบ · ไฟล์ที่ลบไม่ได้ (สิทธิ์/ถูกใช้อยู่) log เตือนแล้วข้าม ไม่ให้ทั้งงานล้ม"""
    if max_age_days <= 0 or not directory.is_dir():
        return 0
    cutoff = (time.time() if now is None else now) - max_age_days * SECONDS_PER_DAY
    deleted = 0
    for path in directory.glob("*.wav"):
        if path.name in keep:
            continue
        try:
            if path.is_file() and path.stat().st_mtime < cutoff:
                path.unlink()
                deleted += 1
        except OSError as e:
            log.warning("ลบ %s ไม่ได้: %s", path.name, e)
    return deleted


def cleanup_once(now: float | None = None) -> tuple[int, int]:
    """ลบเสียงอัดเก่า + cache เสียง AI เก่า ตาม RETENTION_DAYS — คืน (จำนวนเสียงอัดที่ลบ, จำนวน cache ที่ลบ)"""
    recordings = purge_old_files(config.REC_DIR, config.RETENTION_DAYS, now=now)
    cached = purge_old_files(config.TTS_DIR, config.RETENTION_DAYS, keep=PROTECTED_TTS_FILES, now=now)
    if config.TTS_DIR.is_dir():
        tts.drop_orphan_markers()
    if recordings or cached:
        log.info("ลบไฟล์เก่าเกิน %g วัน: เสียงลูกค้าที่อัด %d ไฟล์, cache เสียง AI %d ไฟล์", config.RETENTION_DAYS, recordings, cached)
    return recordings, cached


async def cleanup_loop() -> None:
    """รันตอนเริ่มโปรแกรมแล้วซ้ำทุก CLEANUP_INTERVAL_SEC — ล้มเหลวชั่วคราวไม่ทำให้ลูปตาย"""
    while True:
        try:
            await asyncio.to_thread(cleanup_once)
        except Exception:  # ลูปต้องไม่ตาย แต่ต้องไม่เงียบ — log พร้อม traceback
            log.exception("ลบไฟล์เก่าล้มเหลว (จะลองใหม่รอบหน้า)")
        await asyncio.sleep(config.CLEANUP_INTERVAL_SEC)
