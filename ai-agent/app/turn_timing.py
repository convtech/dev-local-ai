"""เวลาแยกส่วนต่อเทิร์นของสายเข้า: ฟัง (ถอดเสียง) · ตัดสินใจ (LLM/กฎจับคำ) · รอเสียงพูด (สร้าง TTS จนได้เฟรมแรก) · รวมถึงเสียงแรก
เวลาเริ่มนับจากที่จับได้ว่าผู้โทรพูดจบแล้ว (ไม่รวมเวลาเงียบ INBOUND_SILENCE_SEC ที่บอทรอก่อนหน้านั้น)
พิมพ์ลง log หนึ่งบรรทัดต่อเทิร์น (ไม่มีข้อความที่ผู้โทรพูด/ชื่อ/เบอร์) เพื่อสรุปด้วย tools/turn_times.py"""
import contextlib
import time
from collections.abc import Callable

STAGES = ("stt", "decide")


class TurnClock:
    def __init__(self, now: Callable[[], float] = time.monotonic):
        self._now = now
        self._started = now()
        self._stages = {name: 0.0 for name in STAGES}
        self._play_started: float | None = None
        self._tts_wait: float | None = None
        self._first_audio: float | None = None

    @contextlib.contextmanager
    def stage(self, name: str):
        if name not in self._stages:
            raise ValueError(f"ส่วนที่จับเวลาได้: {', '.join(STAGES)} (ได้ {name!r})")
        began = self._now()
        try:
            yield
        finally:  # ล้มกลางทางก็ยังนับเวลาที่ใช้ไปแล้ว
            self._stages[name] += self._now() - began

    def play_started(self) -> None:
        self._play_started = self._now()

    def first_audio(self) -> None:
        if self._first_audio is not None:
            return  # นับเฉพาะเฟรมแรก
        now = self._now()
        self._first_audio = now - self._started
        if self._play_started is not None:
            self._tts_wait = now - self._play_started

    def line(self) -> str:
        def seconds(value: float | None) -> str:
            return "-" if value is None else f"{value:.2f}s"

        return (f"เวลาเทิร์น ฟัง={seconds(self._stages['stt'])} ตัดสิน={seconds(self._stages['decide'])} "
                f"รอเสียงพูด={seconds(self._tts_wait)} ถึงเสียงแรก={seconds(self._first_audio)}")
