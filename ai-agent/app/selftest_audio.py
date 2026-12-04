"""สร้างเสียงลูกค้าจำลอง (selftest-call.wav) ให้ทดสอบทั้งสายโดยไม่ต้องมีคนพูด — ใช้กับ context fitness-selftest ใน dialplan
  docker exec fitness-ai-agent python selftest_audio.py 1500     (เบอร์ลูกค้าใน data/leads.sample.csv ที่นำเข้าแล้ว)

ลูกค้าจำลองตอบครบทุกขั้นแล้วยืนยันนัด (พรุ่งนี้ช่วงเย็น สาขาแรกใน branches.json) ความเงียบระหว่างคำตอบคำนวณจากความยาวเสียงถามของ AI
ต้องฝังไว้ในไฟล์ — Wait() ในช่อง Local ไม่ส่งเสียงออก ทำให้ RECORD FILE ไม่เห็นว่าเงียบแล้วอัดคำตอบหลายรอบรวมกัน
ระหว่างสร้างจะสังเคราะห์ประโยคทั้งหมดไว้ใน cache ด้วย AI จึงถามได้ทันที ตรงตามเวลาที่คำนวณไว้
"""
import asyncio
import sys
import wave
from datetime import datetime

import booking
import config
import leads
import main
import tts

SAMPLE_RATE = 8000
ANSWER_WAIT_SEC = 1.0  # Wait(1) ใน dialplan ก่อนเรียก AGI
OVERHEAD_SEC = 0.45  # ค่าเผื่อ AGI สั่งเล่นเสียง/เริ่มอัด
START_AFTER_SEC = 1.0  # ลูกค้าเริ่มพูดหลัง AI ถามจบกี่วินาที (ต้องน้อยกว่า LISTEN_START_SEC)
LLM_ALLOW_SEC = 2.0  # เวลาที่ AI คิดระหว่างลูกค้าพูดจบกับถามข้อต่อไป
TAIL_SEC = 15  # เงียบท้ายไฟล์ ให้ AI พูดขอบคุณจบก่อนวางสาย
OUTPUT = config.AUDIO_DIR / "selftest-call.wav"


def _read(path_no_ext: str) -> bytes:
    with wave.open(path_no_ext + ".wav") as w:
        return w.readframes(w.getnframes())


def _silence(sec: float) -> bytes:
    return b"\x00\x00" * int(SAMPLE_RATE * sec)


async def build(phone: str) -> None:
    lead = leads.find_lead(phone)
    name = lead.call_name() if lead else main.DEFAULT_NAME
    branch = config.BRANCHES[0]["id"]
    visit = booking.visit_date("tomorrow", datetime.now(config.TZ).date())
    # (ประโยคที่ AI พูดก่อนฟัง, คำตอบของลูกค้า) ตามลำดับขั้นใน Call.flow
    script = [
        ([main.opening_text(name)], "สนใจค่ะ"),
        ([main.Q_FOCUS], "เวทเทรนนิ่งค่ะ"),
        ([main.invite_text(name), main.Q_BRANCH], f"สาขา {config.BRANCH_BY_ID[branch]['name']} ค่ะ"),
        ([main.Q_DAY], "พรุ่งนี้ค่ะ"),
        ([main.Q_PERIOD], "ช่วงเย็นค่ะ"),
        ([booking.confirm_text(name, branch, "tomorrow", visit, "evening")], "ยืนยันค่ะ"),
    ]
    await tts.synthesize(main.THANKS)
    pcm = b""
    for step, (prompts, reply) in enumerate(script):
        ai_pcm = [_read(await tts.synthesize(p)) for p in prompts]
        ai_sec = sum(len(p) for p in ai_pcm) / 2 / SAMPLE_RATE
        wait = ANSWER_WAIT_SEC if step == 0 else config.RECORD_SILENCE_SEC + LLM_ALLOW_SEC
        pcm += _silence(wait + ai_sec + OVERHEAD_SEC + START_AFTER_SEC)
        pcm += _read(await tts.synthesize(reply))
    pcm += _silence(TAIL_SEC)
    with wave.open(str(OUTPUT), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm)
    print(f"สร้าง {OUTPUT} ยาว {len(pcm) / 2 / SAMPLE_RATE:.0f} วินาที (ลูกค้า: {'พบในรายชื่อ' if lead else 'ไม่พบในรายชื่อ'})")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("ใช้: python selftest_audio.py <เบอร์ลูกค้า>")
    asyncio.run(build(sys.argv[1]))
