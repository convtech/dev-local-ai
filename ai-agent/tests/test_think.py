"""Call.think: ระหว่างรอ LLM ต้องส่งความเงียบออกต่อเนื่อง ไม่ใช้เพลงรอสาย และไม่รอเกินเวลา"""
import asyncio
import unittest
from unittest import mock

import brain
import config
import main
from agi import Hangup


class FakeAGI:
    env = {"agi_uniqueid": "test-call"}

    def __init__(self, hangup_after=None):
        self.played = []
        self._hangup_after = hangup_after

    async def stream_file(self, path):
        await asyncio.sleep(0.01)  # AGI จริงรอ Asterisk เล่นไฟล์ — คืนการควบคุมให้ event loop
        self.played.append(path)
        if self._hangup_after is not None and len(self.played) >= self._hangup_after:
            raise Hangup("customer hung up")

    async def command(self, cmd):
        raise AssertionError(f"ห้ามส่งคำสั่ง AGI อื่นระหว่างรอ AI (เช่น เพลงรอสาย): {cmd}")


HEARD = brain.Heard("สนใจค่ะ", "yes", False)


class ThinkTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for p in (mock.patch.object(main.tts, "make_silence", lambda: "silence"),
                  mock.patch.object(main.tts, "synthesize", mock.AsyncMock(return_value="hold-line")),
                  mock.patch.object(config, "HOLD_AFTER_SEC", 0.05),
                  mock.patch.object(config, "LLM_TIMEOUT_SEC", 2.0)):
            p.start()
            self.addCleanup(p.stop)

    def call(self, agi) -> main.Call:
        return main.Call(agi, "1500", None)

    def classify_after(self, seconds: float):
        async def classify(wav, stage, question):
            await asyncio.sleep(seconds)
            return HEARD
        return classify

    async def test_instant_answer_plays_nothing(self):
        async def instant(wav, stage, question):  # ไม่มี await เลย — เสร็จในรอบแรกที่ task ได้ทำงาน
            return HEARD

        agi = FakeAGI()
        with mock.patch.object(main.brain, "classify", instant):
            self.assertEqual(await self.call(agi).think(b"wav", "interest", "q"), HEARD)
        self.assertEqual(agi.played, [])

    async def test_slow_answer_keeps_line_alive_and_asks_for_time_once(self):
        agi = FakeAGI()
        with mock.patch.object(main.brain, "classify", self.classify_after(0.3)):
            self.assertEqual(await self.call(agi).think(b"wav", "interest", "q"), HEARD)
        self.assertGreaterEqual(agi.played.count("silence"), 3)  # ไม่เงียบสนิทระหว่างรอ
        self.assertEqual(agi.played.count("hold-line"), 1)  # พูดขอเวลาแค่ครั้งเดียว
        self.assertLess(agi.played.index("silence"), agi.played.index("hold-line"))  # เงียบก่อน แล้วค่อยพูดเมื่อเกิน HOLD_AFTER_SEC

    async def test_timeout_raises_and_cancels_the_request(self):
        cancelled = []

        async def never(wav, stage, question):
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled.append(True)
                raise

        with mock.patch.object(config, "LLM_TIMEOUT_SEC", 0.2), mock.patch.object(main.brain, "classify", never):
            with self.assertRaises(asyncio.TimeoutError):
                await self.call(FakeAGI()).think(b"wav", "interest", "q")
        await asyncio.sleep(0)
        self.assertEqual(cancelled, [True])

    async def test_llm_error_propagates(self):
        async def broken(wav, stage, question):
            raise RuntimeError("OpenRouter error: boom")

        with mock.patch.object(main.brain, "classify", broken):
            with self.assertRaises(RuntimeError):
                await self.call(FakeAGI()).think(b"wav", "interest", "q")

    async def test_customer_hangup_while_waiting_cancels_the_request(self):
        cancelled = []

        async def slow(wav, stage, question):
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled.append(True)
                raise

        with mock.patch.object(main.brain, "classify", slow):
            with self.assertRaises(Hangup):
                await self.call(FakeAGI(hangup_after=2)).think(b"wav", "interest", "q")
        await asyncio.sleep(0)
        self.assertEqual(cancelled, [True])


class NoBeepTest(unittest.IsolatedAsyncioTestCase):
    """ไม่มีเสียงติ๊ดเลย ทั้งตอน AI พูดจบและตอนลูกค้าพูดจบ — ผู้ใช้ขอหลังทดสอบสายจริง (ให้คุยเหมือนคนคุยกัน)"""

    def setUp(self):
        self.events: list[str] = []
        for p in (mock.patch.object(main.tts, "make_silence", lambda: "silence"),
                  mock.patch.object(main.tts, "make_beep", lambda: "beep"),
                  mock.patch.object(config, "ACK_TEXT", ""),
                  mock.patch.object(config, "HOLD_AFTER_SEC", 5.0)):
            p.start()
            self.addCleanup(p.stop)

    def agi(self):
        events = self.events

        class RecordingAGI(FakeAGI):
            async def stream_file(self, path):
                events.append(f"play:{path}")
                await super().stream_file(path)

            async def record_file(self, path_no_ext, max_sec, silence_sec):
                events.append("record")
                return "result=0 (timeout) endpos=8000"

        return RecordingAGI()

    async def test_recording_starts_right_after_the_ai_without_a_beep(self):
        call = main.Call(self.agi(), "1500", None)
        with mock.patch.object(main.Call, "_read_recording", mock.AsyncMock(return_value=bytes([0x10, 0x27]) * 8000)), \
                mock.patch.object(main, "has_speech", lambda wav: True):
            await call.listen(1)
        self.assertEqual(self.events, ["record"])

    async def test_no_beep_after_the_caller_finishes_speaking(self):
        async def classify(wav, stage, question):
            await asyncio.sleep(0.05)
            return HEARD

        call = main.Call(self.agi(), "1500", None)
        with mock.patch.object(main.Call, "listen", mock.AsyncMock(return_value=b"speech")), \
                mock.patch.object(main, "has_speech", lambda wav: True), \
                mock.patch.object(main.brain, "classify", classify):
            self.assertEqual(await call.hear("interest", "q"), HEARD)
        self.assertNotIn("play:beep", self.events)


class AckTest(unittest.IsolatedAsyncioTestCase):
    """ลูกค้าพูดจบแล้ว AI พูดรับ (ACK_TEXT เช่น "ค่ะ") ทันที ระหว่างที่ LLM กำลังคิด — ผู้ใช้บอกว่ารอนานเกินไป
    LLM ใช้ ~2 วินาที ถ้าเงียบตลอดช่วงนั้นลูกค้ารู้สึกว่าระบบค้าง"""

    def setUp(self):
        self.events: list[str] = []
        events = self.events

        async def synth(text, clean=False):
            return f"tts:{text}"

        for p in (mock.patch.object(main.tts, "make_silence", lambda: "silence"),
                  mock.patch.object(main.tts, "synthesize", synth),
                  mock.patch.object(config, "HOLD_AFTER_SEC", 5.0)):
            p.start()
            self.addCleanup(p.stop)

        class RecordingAGI(FakeAGI):
            async def stream_file(self, path):
                events.append(f"play:{path}")
                await super().stream_file(path)

        self.agi = RecordingAGI()

    async def hear(self, wav=b"speech", speech=True):
        async def classify(wav, stage, question):
            self.events.append("llm")
            await asyncio.sleep(0.05)
            return HEARD

        call = main.Call(self.agi, "1500", None)
        with mock.patch.object(main.Call, "listen", mock.AsyncMock(return_value=wav)),                 mock.patch.object(main, "has_speech", lambda wav: speech),                 mock.patch.object(main.brain, "classify", classify):
            return await call.hear("interest", "q")

    async def test_ack_plays_right_after_the_caller_while_llm_works(self):
        with mock.patch.object(config, "ACK_TEXT", "ค่ะ"):
            self.assertEqual(await self.hear(), HEARD)
        self.assertEqual(self.events.count("play:tts:ค่ะ"), 1)
        self.assertLess(self.events.index("llm"), self.events.index("play:tts:ค่ะ"))  # ไม่รอพูดรับจบก่อนส่งให้ LLM
        self.assertEqual(self.events[self.events.index("llm") + 1], "play:tts:ค่ะ")  # เสียงแรกที่ลูกค้าได้ยิน ไม่ใช่ความเงียบ

    async def test_no_ack_when_the_caller_said_nothing(self):
        with mock.patch.object(config, "ACK_TEXT", "ค่ะ"):
            self.assertIsNone(await self.hear(wav=b"silence", speech=False))
        self.assertNotIn("play:tts:ค่ะ", self.events)

    async def test_ack_can_be_turned_off(self):
        with mock.patch.object(config, "ACK_TEXT", ""):
            await self.hear()
        self.assertFalse([e for e in self.events if e.startswith("play:tts:")])

    async def test_ack_failure_does_not_break_the_turn(self):
        async def broken(text, clean=False):
            raise RuntimeError("TTS ล้ม")

        with mock.patch.object(config, "ACK_TEXT", "ค่ะ"), mock.patch.object(main.tts, "synthesize", broken),                 self.assertLogs("main", level="WARNING"):
            self.assertEqual(await self.hear(), HEARD)


if __name__ == "__main__":
    unittest.main()
