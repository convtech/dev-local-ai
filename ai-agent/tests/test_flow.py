"""ทดสอบ flow สนทนาของ Call ตามสคริปต์: จำลองเสียงและ LLM แต่ใช้ฐานข้อมูลจริง (ไฟล์ชั่วคราว) — ตรวจลำดับคำถาม ทางแยก และผลที่บันทึก"""
import asyncio
import math
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import booking
import brain
import config
import leads
import main
from agi import Hangup

# ข้อมูลปลอมทั้งหมด
PHONE = "0800000001"
NAME = "สมชาย ทดสอบ"
BRANCH = "central_northville"
OTHER_BRANCH = "central_world"
SILENCE = object()  # ลูกค้าไม่พูด
HANGUP = object()  # ลูกค้าวางสายระหว่างฟัง


class FixedClock(datetime):
    """14:00 วันที่ 4 พ.ย. 2026 — ช่วงเช้าของวันนี้ผ่านไปแล้ว ช่วงเย็นยังไม่ผ่าน"""

    @classmethod
    def now(cls, tz=None):
        return cls(2026, 11, 4, 14, 0, tzinfo=tz)


def heard(answer: str, declined: bool = False, text: str = "x", alternatives=(), plain: str = "", unsupported: bool = False) -> brain.Heard:
    return brain.Heard(text, answer, declined, list(alternatives), plain, unsupported)


class FakeAGI:
    env = {"agi_uniqueid": "test-call"}

    def __init__(self):
        self.played = []  # ไฟล์ที่สั่งเล่นตรงๆ ผ่าน AGI (say ถูกจำลองแยก) — ในเทสต์นี้มีแต่ความเงียบท้ายประโยคสุดท้าย

    async def stream_file(self, path):
        self.played.append(path)


# สายที่ลูกค้าตอบครบและยืนยัน (พรุ่งนี้ช่วงเย็น)
HAPPY = [heard("yes"), heard("fun_class"), heard(BRANCH), heard("tomorrow"), heard("evening"), heard("yes")]
STAGES_HAPPY = [brain.STAGE_INTEREST, brain.STAGE_FOCUS, brain.STAGE_BRANCH, brain.STAGE_DAY,
                brain.STAGE_PERIOD, brain.STAGE_CONFIRM]


class FlowTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for p in (mock.patch.object(config, "DB_PATH", Path(tmp.name) / "fitness.db"),
                  mock.patch.object(main, "datetime", FixedClock),
                  mock.patch.object(config, "TTS_VERIFY", False),  # ตรวจทานเสียงทดสอบแยกใน test_verify
                  mock.patch.object(config, "ACK_TEXT", "")):  # คำรับทดสอบแยกใน test_think — ที่นี่ไม่ให้เรียก TTS จริง
            p.start()
            self.addCleanup(p.stop)
        self.lead = leads.upsert_lead(PHONE, NAME)

    def calls(self) -> list[sqlite3.Row]:
        conn = sqlite3.connect(config.DB_PATH)
        conn.row_factory = sqlite3.Row
        try:
            return conn.execute("SELECT * FROM calls ORDER BY id").fetchall()
        finally:
            conn.close()

    async def run_call(self, script, lead="default", callee=PHONE):
        """script = สิ่งที่ลูกค้าทำแต่ละรอบฟัง: brain.Heard / Exception (LLM พัง) / SILENCE / HANGUP
        คืน (ประโยคที่ AI พูด, ขั้นที่ถูกถาม, hangup หรือไม่)"""
        said, stages, queue = [], [], list(script)
        self.only = []  # ตัวเลือกที่จำกัดไว้ (ถามย้ำสาขากำกวม) ของแต่ละรอบ — None = ไม่จำกัด
        self.questions = []  # คำถามที่ส่งให้ LLM ใช้ตัดสินคำตอบ (ต้องเป็นตัวคำถามล้วน ไม่รวมประโยคเปิดสาย)
        current = {}

        async def say(_, text):
            said.append(text)

        async def listen(_, turn):
            item = queue.pop(0)
            if item is HANGUP:
                raise Hangup("customer hung up")
            current["item"] = item
            return b"silence" if item is SILENCE else b"speech"

        async def classify(wav, stage, question, only=None):
            stages.append(stage)
            self.questions.append(question)
            self.only.append(only)
            if isinstance(current["item"], BaseException):
                raise current["item"]
            return current["item"]

        for p in (mock.patch.object(main.Call, "say", say), mock.patch.object(main.Call, "listen", listen),
                  mock.patch.object(main, "has_speech", lambda wav: wav == b"speech"),
                  mock.patch.object(main.tts, "make_silence", lambda: "silence"),
                  mock.patch.object(main.brain, "classify", classify)):
            p.start()
            self.addCleanup(p.stop)
        self.agi = FakeAGI()
        call = main.Call(self.agi, callee, self.lead if lead == "default" else lead)
        hung_up = False
        try:
            await call.run()
        except Hangup:
            hung_up = True
        self.assertEqual(queue, [], "script เหลือ — flow จบก่อนที่ลูกค้าจะตอบครบ")
        return said, stages, hung_up

    async def test_happy_path(self):
        said, stages, _ = await self.run_call(HAPPY)
        self.assertEqual(stages, STAGES_HAPPY)
        self.assertEqual(said[0], main.opening_text(f"คุณ{NAME}"))
        self.assertIn(NAME, said[0])
        self.assertEqual(said[-1], main.THANKS)
        (call,) = self.calls()
        self.assertEqual((call["result"], call["reason"], call["lead_id"]), (leads.RESULT_CONFIRMED, "", self.lead.id))
        self.assertEqual((call["interest"], call["branch"], call["visit_date"], call["period"]),
                         ("fun_class", BRANCH, "2026-11-05", "evening"))
        lead = leads.list_leads()[0]
        self.assertEqual((lead["status"], lead["call_count"]), ("appointed", 1))

    async def test_opening_is_one_utterance_intro_then_offer(self):
        # เสียงเดียวต่อเนื่อง (ผู้ใช้เลือกแบบ R2 หลังฟังเทียบ): ไม่แยกเป็น 2 ไฟล์ที่แต่ละไฟล์จบด้วยน้ำเสียงจบประโยค
        said, _, _ = await self.run_call(HAPPY)
        self.assertEqual(said[0], f"{main.intro_text(f'คุณ{NAME}')}\n{main.offer_text(f'คุณ{NAME}')}")
        self.assertEqual(said.count(main.intro_text(f"คุณ{NAME}")), 0)  # ประโยคเปิดไม่ได้ถูกพูดแยก
        self.assertEqual(said[1], main.Q_FOCUS)  # ข้อถัดไปคือคำถามความสนใจทันที

    async def test_llm_is_judged_against_the_offer_question_only(self):
        await self.run_call(HAPPY)
        self.assertEqual(self.questions[0], main.offer_text(f"คุณ{NAME}"))

    async def test_repeat_after_unclear_answer_does_not_replay_the_intro(self):
        said, _, _ = await self.run_call([heard(brain.UNCLEAR)] + HAPPY)
        intro = main.intro_text(f"คุณ{NAME}")
        self.assertEqual(sum(intro in s for s in said), 1)  # มีเฉพาะใน utterance แรก
        self.assertIn(f"{main.CLARIFY} {main.offer_text(f'คุณ{NAME}')}", said)

    async def test_agent_name_is_spoken_in_the_intro(self):
        with mock.patch.object(config, "AGENT_NAME", "กวิณธิดา"):
            said, _, _ = await self.run_call(HAPPY)
        self.assertIn("ดิฉัน กวิณธิดา จาก", said[0])

    async def test_no_agent_name_omits_it_from_the_intro(self):
        with mock.patch.object(config, "AGENT_NAME", ""):
            said, _, _ = await self.run_call(HAPPY)
        self.assertIn("ดิฉัน จาก", said[0])

    async def greeted_by_number(self, phone: str, name: str):
        # เบอร์ภายใน (softphone ทดสอบ) ถูกเรียกด้วยชื่อตามรายชื่อ — 1 สายต่อ 1 test เพราะ call_id ซ้ำจะไม่ถูกบันทึกซ้ำ
        lead = leads.upsert_lead(phone, name)
        said, _, _ = await self.run_call(HAPPY, lead=lead, callee=phone)
        self.assertEqual(said[0], main.opening_text(f"คุณ{name}"))
        (call,) = self.calls()
        self.assertEqual((call["phone"], call["lead_id"]), (phone, lead.id))

    async def test_number_1500_is_greeted_as_phleng(self):
        await self.greeted_by_number("1500", "เพลง")

    async def test_number_1501_is_greeted_as_tan(self):
        await self.greeted_by_number("1501", "ตัน")

    async def test_confirm_question_reads_back_the_answers(self):
        said, _, _ = await self.run_call(HAPPY)
        expected = booking.confirm_text(f"คุณ{NAME}", BRANCH, "tomorrow", FixedClock(2026, 11, 5).date(), "evening")
        self.assertIn(expected, said)

    async def test_today_evening_is_allowed(self):
        _, _, _ = await self.run_call([heard("yes"), heard("boditrax"), heard(BRANCH), heard("today"), heard("evening"), heard("yes")])
        self.assertEqual((self.calls()[0]["visit_date"], self.calls()[0]["period"]), ("2026-11-04", "evening"))

    def assert_closing_tail(self, seconds: float):
        """ท้ายประโยคสุดท้ายต้องมีความเงียบต่ออีก `seconds` วินาที (ชิ้นละ SILENCE_SEC) ก่อนที่ dialplan จะวางสาย"""
        self.assertEqual(self.agi.played, ["silence"] * math.ceil(seconds / main.tts.SILENCE_SEC))

    async def test_every_closing_line_is_followed_by_silence(self):
        # ประโยคสุดท้ายถูกตัดท้ายเพราะวางสายทันทีที่ไฟล์เล่นจบ → ทุกทางที่จบสายต้องเว้นช่วงก่อนวาง
        with mock.patch.object(config, "CLOSING_TAIL_SEC", 1.0):
            cases = {
                "ขอบคุณ (ยืนยันนัด)": (HAPPY, main.THANKS),
                "ลา (ไม่สนใจ)": ([heard("no")], main.BYE_DECLINED),
                "ลา (ไม่ว่างกลางทาง)": ([heard("yes"), heard("fun_class"), heard(brain.UNCLEAR, declined=True)], main.BYE_DECLINED),
                "ให้เจ้าหน้าที่โทรกลับ": ([heard(brain.UNCLEAR), heard(brain.UNCLEAR)], main.GIVE_UP),
                "ระบบขัดข้อง": ([RuntimeError("boom")], main.SYSTEM_ERROR),
            }
            for label, (script, last_line) in cases.items():
                with self.subTest(label):
                    said, _, _ = await self.run_call(script)
                    self.assertEqual(said[-1], last_line)
                    self.assert_closing_tail(1.0)

    async def test_closing_tail_length_follows_config(self):
        with mock.patch.object(config, "CLOSING_TAIL_SEC", 2.0):
            await self.run_call([heard("no")])
        self.assert_closing_tail(2.0)

    async def test_no_tail_in_the_middle_of_the_call(self):
        # ถามต่อกลางสายไม่ต้องเว้นช่วง (ลูกค้ากำลังรอคำถามถัดไป) — เฉพาะประโยคสุดท้าย
        _, _, hung_up = await self.run_call([heard("yes"), heard("fun_class"), HANGUP])
        self.assertTrue(hung_up)
        self.assertEqual(self.agi.played, [])

    async def test_not_interested(self):
        said, stages, _ = await self.run_call([heard("no")])
        self.assertEqual(stages, [brain.STAGE_INTEREST])
        self.assertEqual(said[-1], main.BYE_DECLINED)
        (call,) = self.calls()
        self.assertEqual((call["result"], call["reason"], call["interest"]), (leads.RESULT_DECLINED, "not_interested", None))
        self.assertEqual(leads.list_leads()[0]["status"], "declined")

    async def test_declined_midway_keeps_what_was_answered(self):
        said, _, _ = await self.run_call([heard("yes"), heard("weight_training"), heard(brain.UNCLEAR, declined=True)])
        self.assertEqual(said[-1], main.BYE_DECLINED)
        (call,) = self.calls()
        self.assertEqual((call["result"], call["reason"], call["interest"]), (leads.RESULT_DECLINED, "declined", "weight_training"))

    async def test_unclear_answer_repeats_question_once(self):
        script = [heard(brain.UNCLEAR)] + HAPPY
        said, stages, _ = await self.run_call(script)
        self.assertEqual(stages[:2], [brain.STAGE_INTEREST, brain.STAGE_INTEREST])
        self.assertIn(f"{main.CLARIFY} {main.offer_text(f'คุณ{NAME}')}", said)
        self.assertEqual(self.calls()[0]["result"], leads.RESULT_CONFIRMED)

    async def test_unclear_twice_gives_up_for_callback(self):
        said, _, _ = await self.run_call([heard(brain.UNCLEAR), heard(brain.UNCLEAR)])
        self.assertEqual(said[-1], main.GIVE_UP)
        (call,) = self.calls()
        self.assertEqual((call["result"], call["reason"]), (leads.RESULT_CALLBACK, "unclear"))
        self.assertEqual(leads.list_leads()[0]["status"], "callback")

    async def test_silence_once_then_answer(self):
        said, stages, _ = await self.run_call([SILENCE] + HAPPY)
        # จากสายจริง: บอกแค่ "ไม่ได้ยินเสียง" ลูกค้าต้องขอให้ถามใหม่ — ต้องถามคำถามเดิมซ้ำให้ด้วย
        self.assertEqual(said.count(f"{main.NOT_HEARD} {main.offer_text(f'คุณ{NAME}')}"), 1)
        self.assertEqual(stages, STAGES_HAPPY)  # รอบเงียบไม่ถูกส่งให้ LLM
        self.assertEqual(self.calls()[0]["result"], leads.RESULT_CONFIRMED)

    async def test_silence_twice_gives_up(self):
        said, stages, _ = await self.run_call([SILENCE, SILENCE])
        self.assertEqual(stages, [])
        self.assertEqual(said[-2:], [f"{main.NOT_HEARD} {main.offer_text(f'คุณ{NAME}')}", main.GIVE_UP])
        self.assertEqual((self.calls()[0]["result"], self.calls()[0]["reason"]), (leads.RESULT_CALLBACK, "not_heard"))

    async def test_silence_mid_flow_repeats_that_question(self):
        script = [heard("yes"), SILENCE, heard("fun_class")] + HAPPY[2:]
        said, _, _ = await self.run_call(script)
        self.assertIn(f"{main.NOT_HEARD} {main.Q_FOCUS}", said)
        self.assertEqual(self.calls()[0]["result"], leads.RESULT_CONFIRMED)

    def test_not_heard_never_mentions_a_beep(self):
        # เอาเสียงติ๊ดออกแล้ว — ถ้ายังบอกให้ "พูดหลังเสียงสัญญาณ" ลูกค้าจะรอเสียงที่ไม่มีวันมา (เกิดจริงในสายทดสอบ)
        for word in ("สัญญาณ", "ติ๊ด", "บี๊บ"):
            self.assertNotIn(word, main.NOT_HEARD)

    async def test_empty_transcript_counts_as_not_heard(self):
        said, _, _ = await self.run_call([heard("yes", text=""), heard("yes", text="")])
        self.assertEqual(said[-1], main.GIVE_UP)
        self.assertEqual(self.calls()[0]["reason"], "not_heard")

    async def test_period_passed_today_asks_day_again(self):
        script = [heard("yes"), heard("fun_class"), heard(BRANCH),
                  heard("today"), heard("morning"),  # 14:00 แล้ว ช่วงเช้าผ่านไปแล้ว
                  heard("tomorrow"), heard("morning"), heard("yes")]
        said, _, _ = await self.run_call(script)
        self.assertIn(main.PERIOD_PASSED["morning"], said)
        self.assertEqual((self.calls()[0]["visit_date"], self.calls()[0]["period"]), ("2026-11-05", "morning"))

    async def test_period_passed_repeatedly_gives_up(self):
        with mock.patch.object(config, "DAY_ATTEMPTS", 2):
            script = [heard("yes"), heard("fun_class"), heard(BRANCH)] + [heard("today"), heard("morning")] * 2
            said, _, _ = await self.run_call(script)
        self.assertEqual(said.count(main.PERIOD_PASSED["morning"]), 2)
        self.assertEqual((self.calls()[0]["result"], self.calls()[0]["reason"]), (leads.RESULT_CALLBACK, "period_passed"))

    async def test_customer_rejects_confirmation_then_confirms_new_choice(self):
        script = [heard("yes"), heard("fun_class"),
                  heard(BRANCH), heard("tomorrow"), heard("evening"), heard("no"),
                  heard(OTHER_BRANCH), heard("today"), heard("evening"), heard("yes")]
        said, stages, _ = await self.run_call(script)
        self.assertIn(main.ASK_AGAIN, said)
        self.assertEqual(stages.count(brain.STAGE_CONFIRM), 2)
        (call,) = self.calls()
        self.assertEqual((call["result"], call["branch"], call["visit_date"], call["period"]),
                         (leads.RESULT_CONFIRMED, OTHER_BRANCH, "2026-11-04", "evening"))

    async def test_customer_rejects_confirmation_every_round(self):
        script = [heard("yes"), heard("fun_class")]
        script += [heard(BRANCH), heard("tomorrow"), heard("evening"), heard("no")]
        script += [heard(OTHER_BRANCH), heard("tomorrow"), heard("evening"), heard("no")]
        said, _, _ = await self.run_call(script)
        self.assertEqual(said[-1], main.GIVE_UP)
        (call,) = self.calls()
        self.assertEqual((call["result"], call["reason"], call["branch"]), (leads.RESULT_CALLBACK, "not_confirmed", OTHER_BRANCH))

    async def test_new_round_does_not_keep_stale_answers(self):
        script = [heard("yes"), heard("fun_class"), heard(BRANCH), heard("tomorrow"), heard("evening"), heard("no"),
                  heard(OTHER_BRANCH), HANGUP]
        _, _, hung_up = await self.run_call(script)
        self.assertTrue(hung_up)
        call = self.calls()[0]
        self.assertEqual((call["branch"], call["visit_date"], call["period"]), (OTHER_BRANCH, None, None))

    async def test_llm_failure_saves_callback_and_apologises(self):
        said, _, _ = await self.run_call([RuntimeError("boom")])
        self.assertEqual(said[-1], main.SYSTEM_ERROR)
        self.assertEqual((self.calls()[0]["result"], self.calls()[0]["reason"]), (leads.RESULT_CALLBACK, "system_error"))

    async def test_hangup_midway_saves_partial_callback(self):
        _, _, hung_up = await self.run_call([heard("yes"), heard("boditrax"), HANGUP])
        self.assertTrue(hung_up)
        (call,) = self.calls()
        self.assertEqual((call["result"], call["reason"], call["interest"], call["branch"]),
                         (leads.RESULT_CALLBACK, "hangup", "boditrax", None))

    async def test_hangup_right_after_greeting_still_recorded(self):
        _, _, hung_up = await self.run_call([HANGUP])
        self.assertTrue(hung_up)
        self.assertEqual(self.calls()[0]["reason"], "hangup")

    async def test_unknown_number_uses_default_name(self):
        said, _, _ = await self.run_call(HAPPY, lead=None, callee="0899999999")
        self.assertEqual(said[0], main.opening_text(main.DEFAULT_NAME))
        (call,) = self.calls()
        self.assertEqual((call["result"], call["lead_id"], call["phone"]), (leads.RESULT_CONFIRMED, None, "0899999999"))
        self.assertEqual(leads.list_leads()[0]["call_count"], 0)

    async def test_database_failure_does_not_break_the_call(self):
        with mock.patch.object(leads, "save_call", side_effect=sqlite3.OperationalError("disk full")):
            with self.assertLogs("main", level="ERROR"):
                said, _, _ = await self.run_call(HAPPY)
        self.assertEqual(said[-1], main.THANKS)

    async def test_ambiguous_branch_sound_asks_the_customer_which_one(self):
        # สายจริง: ลูกค้าพูด "พรอมานาด" AI ได้ยินเป็น "พรมาส" ใกล้พระราม 3 — ถามย้ำ 2 ทางเลือก ลูกค้าตอบ แล้วเดินต่อด้วยสาขาที่ตอบ
        script = [heard("yes"), heard("fun_class"), heard("centralplaza_rama3", alternatives=["the_promenade"]), heard("the_promenade"),
                  heard("tomorrow"), heard("evening"), heard("yes")]
        said, stages, _ = await self.run_call(script)
        clarify = "ขออภัยค่ะ ลูกค้าหมายถึง เซ็นทรัล พระราม สาม หรือ เดอะ พรอมานาด คะ"
        self.assertIn(clarify, said)
        self.assertEqual(stages[2:4], [brain.STAGE_BRANCH, brain.STAGE_BRANCH])
        self.assertEqual(self.only[3], ["centralplaza_rama3", "the_promenade"])
        (call,) = self.calls()
        self.assertEqual((call["result"], call["branch"]), (leads.RESULT_CONFIRMED, "the_promenade"))
        self.assertIn(booking.confirm_text(f"คุณ{NAME}", "the_promenade", "tomorrow", datetime(2026, 11, 5).date(), "evening"), said)

    async def test_clarifying_question_is_logged_with_the_call_id(self):
        # บรรทัดล็อกนี้ให้สคริปต์สรุปผลนับถามย้ำต่อสาย (ประโยค TTS ไม่มีรหัสสาย)
        script = [heard("yes"), heard("fun_class"), heard("centralplaza_rama3", alternatives=["the_promenade"]), heard("the_promenade"),
                  heard("tomorrow"), heard("evening"), heard("yes")]
        with self.assertLogs("main", level="INFO") as logs:
            await self.run_call(script)
        self.assertTrue([line for line in logs.output if "[test-call] ถามย้ำสาขา: centralplaza_rama3,the_promenade" in line])

    async def test_unclear_answer_to_the_clarifying_question_asks_the_branch_openly_again(self):
        # เดิม: ใช้สาขาที่เข้าใจครั้งแรกเงียบๆ (ผู้ใช้อนุมัติให้เปลี่ยน: ตอบไม่ชัดรอบถามย้ำ = ถามสาขาใหม่แบบเปิด)
        script = [heard("yes"), heard("fun_class"), heard("centralplaza_rama3", alternatives=["the_promenade"]), heard(brain.UNCLEAR),
                  heard("the_promenade"), heard("tomorrow"), heard("evening"), heard("yes")]
        said, _, _ = await self.run_call(script)
        self.assertEqual(said.count(main.BRANCH_REASK), 1)
        self.assertEqual(self.only[3:5], [["centralplaza_rama3", "the_promenade"], None])
        self.assertEqual(self.calls()[0]["branch"], "the_promenade")

    async def test_silence_after_the_clarifying_question_asks_the_branch_openly_again(self):
        script = [heard("yes"), heard("fun_class"), heard("centralplaza_rama3", alternatives=["the_promenade"]), SILENCE,
                  heard("the_promenade"), heard("tomorrow"), heard("evening"), heard("yes")]
        said, _, _ = await self.run_call(script)
        self.assertEqual(said.count(main.BRANCH_REASK), 1)
        self.assertEqual(self.calls()[0]["branch"], "the_promenade")

    async def test_unclear_again_in_the_open_round_keeps_that_rounds_branch_without_a_third_ask(self):
        script = [heard("yes"), heard("fun_class"), heard("centralplaza_rama3", alternatives=["the_promenade"]), heard(brain.UNCLEAR),
                  heard("the_promenade", alternatives=["centralplaza_rama3"]), SILENCE, heard("tomorrow"), heard("evening"), heard("yes")]
        said, _, _ = await self.run_call(script)
        self.assertEqual(said.count(main.BRANCH_REASK), 1)
        self.assertEqual(self.calls()[0]["branch"], "the_promenade")

    async def test_declined_in_the_clarifying_round_keeps_the_first_guess_without_an_open_ask(self):
        # declined ใน hear รอบถามย้ำ: พฤติกรรมเดิม = ใช้สาขาแรก แล้วไปต่อ (ไม่ถามเปิด)
        script = [heard("yes"), heard("fun_class"), heard("centralplaza_rama3", alternatives=["the_promenade"]), heard(brain.UNCLEAR, declined=True),
                  heard("tomorrow"), heard("evening"), heard("yes")]
        said, _, _ = await self.run_call(script)
        self.assertNotIn(main.BRANCH_REASK, said)
        self.assertEqual(self.calls()[0]["branch"], "centralplaza_rama3")

    async def test_unsupported_pick_asks_the_branch_openly_again(self):
        # สายจริง 16 พ.ย. 15:43: ลูกค้าพูด "ทีวัน" ถอดล้วนได้ "พีวัน" AI แต่งเป็นฟิวเจอร์พาร์ครังสิต โดยไม่มีสาขาใกล้เคียงให้ถามย้ำ
        script = [heard("yes"), heard("fun_class"), heard("future_park_rangsit", unsupported=True), heard("platinum_t_one_building"),
                  heard("tomorrow"), heard("evening"), heard("yes")]
        with self.assertLogs("main", level="INFO") as logs:
            said, stages, _ = await self.run_call(script)
        self.assertEqual(said.count(main.BRANCH_REASK), 1)
        self.assertEqual(self.only[2:4], [None, None])
        self.assertEqual(self.questions[3], main.Q_BRANCH)
        self.assertEqual(self.calls()[0]["branch"], "platinum_t_one_building")
        reask = [line for line in logs.output if "[test-call] ถามสาขาใหม่แบบเปิด: " in line]
        self.assertEqual(len(reask), 1)
        self.assertNotIn("ถามย้ำสาขา: ", reask[0])

    async def test_unsupported_again_in_the_open_round_is_not_asked_a_third_time(self):
        script = [heard("yes"), heard("fun_class"), heard("future_park_rangsit", unsupported=True), heard("central_world", unsupported=True),
                  heard("tomorrow"), heard("evening"), heard("yes")]
        said, _, _ = await self.run_call(script)
        self.assertEqual(said.count(main.BRANCH_REASK), 1)
        self.assertEqual(self.calls()[0]["branch"], "central_world")

    # สายจริง 16 พ.ย.: ลูกค้าพูด "พรอมานาด" ถอดล้วนได้ "เฉลิมพระมาศครับ" แต่ AI เลือกพระราม 9 แล้วถามย้ำจากตัวเลือกที่ไม่มีสาขาจริง
    CAND = ["centralplaza_grand_rama9", "centralplaza_chonburi", "landmark_plaza"]
    TAIL = [heard("tomorrow"), heard("evening"), heard("yes")]

    def reask_script(self, second, *more):
        return [heard("yes"), heard("fun_class"), heard("centralplaza_grand_rama9", alternatives=self.CAND[1:]), second, *more, *self.TAIL]

    async def test_reask_answer_supported_by_the_plain_transcript_is_accepted(self):
        said, _, _ = await self.run_call(self.reask_script(heard("centralplaza_grand_rama9", plain="พระรามเก้าครับ")))
        self.assertNotIn(main.BRANCH_REASK, said)
        self.assertEqual(self.calls()[0]["branch"], "centralplaza_grand_rama9")

    async def test_reask_answer_not_supported_by_the_plain_transcript_asks_openly_again(self):
        script = self.reask_script(heard("centralplaza_grand_rama9", plain="เฉลิมพระมาศครับ"), heard("the_promenade"))
        said, stages, _ = await self.run_call(script)
        self.assertEqual(said.count(main.BRANCH_REASK), 1)
        self.assertEqual(stages[2:5], [brain.STAGE_BRANCH] * 3)
        self.assertEqual(self.only[3], self.CAND)  # ถามย้ำจำกัดตัวเลือก
        self.assertIsNone(self.only[4])  # ถามใหม่แบบเปิด
        self.assertEqual(self.questions[4], main.Q_BRANCH)
        (call,) = self.calls()
        self.assertEqual((call["result"], call["branch"]), (leads.RESULT_CONFIRMED, "the_promenade"))

    async def test_open_reask_is_not_repeated_when_it_fails_the_check_again(self):
        # รอบเปิดได้คำตอบที่ยังมี alternatives และถามย้ำจำกัดตัวเลือกที่เสียงไม่สนับสนุนอีก — ไม่ถามเปิดซ้ำ ใช้สาขาที่เข้าใจ
        second = heard("centralplaza_grand_rama9", alternatives=self.CAND[1:])
        third = heard("centralplaza_grand_rama9", plain="เฉลิมพระมาศครับ")
        script = self.reask_script(heard("centralplaza_grand_rama9", plain="เฉลิมพระมาศครับ"), second, third)
        said, _, _ = await self.run_call(script)
        self.assertEqual(said.count(main.BRANCH_REASK), 1)
        self.assertEqual(self.calls()[0]["branch"], "centralplaza_grand_rama9")

    async def test_reask_with_empty_plain_transcript_keeps_the_old_behaviour(self):
        said, _, _ = await self.run_call(self.reask_script(heard("centralplaza_grand_rama9", plain="")))
        self.assertNotIn(main.BRANCH_REASK, said)
        self.assertEqual(self.calls()[0]["branch"], "centralplaza_grand_rama9")

    async def test_open_reask_is_logged_without_looking_like_the_clarifying_line(self):
        import branch_report
        script = self.reask_script(heard("centralplaza_grand_rama9", plain="เฉลิมพระมาศครับ"), heard("the_promenade"))
        with self.assertLogs("main", level="INFO") as logs:
            await self.run_call(script)
        reask = [line for line in logs.output if "[test-call] ถามสาขาใหม่แบบเปิด: " in line]
        self.assertEqual(len(reask), 1)
        self.assertNotIn("ถามย้ำสาขา: ", reask[0])
        self.assertTrue([line for line in logs.output if "[test-call] ถามย้ำสาขา: " in line])
        (result,) = branch_report.parse_log(logs.output)
        self.assertTrue(result.asked)

    async def test_unverified_group_pick_asks_which_crystal(self):
        # สายจริง 16 พ.ย. 16:29: ได้ยินแค่ "คริสตัล" (เพี้ยน) — ถามย้ำทั้งสองสาขา แล้วใช้คำตอบ
        script = [heard("yes"), heard("fun_class"), heard("crystal_sb_ratchapruek", alternatives=["crystal_ramindra"]), heard("crystal_ramindra"),
                  heard("tomorrow"), heard("evening"), heard("yes")]
        said, _, _ = await self.run_call(script)
        self.assertIn("ขออภัยค่ะ ลูกค้าหมายถึง เดอะ คริสตัล ราชพฤกษ์ หรือ เดอะ คริสตัล รามอินทรา คะ", said)
        self.assertEqual(self.only[3], ["crystal_sb_ratchapruek", "crystal_ramindra"])
        self.assertEqual(self.calls()[0]["branch"], "crystal_ramindra")

    async def test_clear_branch_answer_asks_nothing_extra(self):
        said, _, _ = await self.run_call(HAPPY)
        self.assertFalse([s for s in said if s.startswith("ขออภัยค่ะ ลูกค้าหมายถึง")])
        self.assertEqual(self.only, [None] * len(HAPPY))

    async def run_branch_start(self, script):
        """เบอร์ทดสอบ 5600 (dialplan ตั้ง AI_START=branch): ข้ามทักทาย/ถามความสนใจ/เลือกโฟกัส/ชวน เริ่มที่คำถามสาขาเลย"""
        said, stages, queue = [], [], list(script)

        async def say(_, text):
            said.append(text)

        async def listen(_, turn):
            current["item"] = queue.pop(0)
            return b"speech"

        async def classify(wav, stage, question, only=None):
            stages.append(stage)
            return current["item"]

        current = {}
        for p in (mock.patch.object(main.Call, "say", say), mock.patch.object(main.Call, "listen", listen),
                  mock.patch.object(main, "has_speech", lambda wav: True), mock.patch.object(main.tts, "make_silence", lambda: "silence"),
                  mock.patch.object(main.brain, "classify", classify)):
            p.start()
            self.addCleanup(p.stop)
        await main.Call(FakeAGI(), PHONE, self.lead, start="branch").run()
        self.assertEqual(queue, [])
        return said, stages

    async def test_branch_start_skips_the_opening_and_asks_the_branch_first(self):
        said, stages = await self.run_branch_start([heard(BRANCH), heard("tomorrow"), heard("evening"), heard("yes")])
        self.assertEqual(said[0], main.Q_BRANCH)
        self.assertEqual(stages, [brain.STAGE_BRANCH, brain.STAGE_DAY, brain.STAGE_PERIOD, brain.STAGE_CONFIRM])
        self.assertNotIn(main.opening_text(f"คุณ{NAME}"), said)
        self.assertNotIn(main.Q_FOCUS, said)
        self.assertNotIn(main.invite_text(f"คุณ{NAME}"), said)
        self.assertEqual(said[-1], main.THANKS)
        (call,) = self.calls()
        self.assertEqual((call["result"], call["branch"], call["interest"]), (leads.RESULT_CONFIRMED, BRANCH, None))  # ไม่ได้ถามความสนใจ = ไม่มีค่า

    async def test_branch_start_still_confirms_and_retries_like_a_real_call(self):
        said, stages = await self.run_branch_start([heard(brain.UNCLEAR), heard(BRANCH), heard("today"), heard("evening"), heard("yes")])
        self.assertIn(f"{main.CLARIFY} {main.Q_BRANCH}", said)

    async def test_default_start_is_the_normal_opening(self):
        said, stages, _ = await self.run_call(HAPPY)
        self.assertEqual(stages[0], brain.STAGE_INTEREST)

    # ประโยคยืนยันมีชื่อ/สาขา/วัน จึงสร้างเสียงสดตอนท้ายสาย (เคยใช้ 15 วินาที) — เริ่มสร้างล่วงหน้าตั้งแต่รู้สาขากับวัน
    # ระหว่างที่ลูกค้ากำลังตอบช่วงเวลา ตอนยืนยัน cache พร้อมเล่นทันที

    async def run_with_synth(self, script, synth=None):
        asked = []

        async def fake_synth(text, clean=False):
            asked.append(text)
            return "/tmp/x"

        with mock.patch.object(main.tts, "synthesize", synth or fake_synth):
            result = await self.run_call(script)
        return asked, result

    def confirm(self, day, period):
        visit = booking.visit_date(day, datetime(2026, 11, 4).date())
        return booking.confirm_text(f"คุณ{NAME}", BRANCH, day, visit, period)

    async def test_both_periods_are_prefetched_for_tomorrow(self):
        asked, _ = await self.run_with_synth(HAPPY)
        for period in ("morning", "evening"):
            self.assertEqual(asked.count(self.confirm("tomorrow", period)), 1, period)

    async def test_passed_period_of_today_is_not_prefetched(self):
        # 14:00 — ช่วงเช้าของวันนี้ผ่านไปแล้ว ไม่เสียค่า TTS สร้างประโยคที่จะไม่ได้พูด
        script = [heard("yes"), heard("fun_class"), heard(BRANCH), heard("today"), heard("evening"), heard("yes")]
        asked, _ = await self.run_with_synth(script)
        self.assertEqual(asked.count(self.confirm("today", "evening")), 1)
        self.assertNotIn(self.confirm("today", "morning"), asked)

    async def test_prefetch_failure_does_not_break_the_call(self):
        async def broken(text, clean=False):
            raise RuntimeError("TTS ล้ม")

        _, (said, stages, _) = await self.run_with_synth(HAPPY, synth=broken)
        self.assertEqual(stages, STAGES_HAPPY)
        (call,) = self.calls()
        self.assertEqual(call["result"], leads.RESULT_CONFIRMED)

    async def test_prefetch_is_cancelled_when_the_call_ends(self):
        started = asyncio.Event()
        cancelled = []

        async def never_finishes(text, clean=False):
            started.set()
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                cancelled.append(text)
                raise

        script = [heard("yes"), heard("fun_class"), heard(BRANCH), heard("tomorrow"), heard("evening"), HANGUP]  # วางสายตอนฟังคำยืนยัน
        _, (_, _, hung_up) = await self.run_with_synth(script, synth=never_finishes)
        await asyncio.sleep(0)  # ให้งานที่ถูกสั่งยกเลิกได้รับสัญญาณ
        self.assertTrue(hung_up)
        self.assertTrue(started.is_set())
        self.assertEqual(len(cancelled), 2)


class PhrasesTest(unittest.TestCase):
    def test_intro_uses_name_and_agent(self):
        text = main.intro_text("คุณสมชาย")
        self.assertEqual(text.count("คุณสมชาย"), 2)
        self.assertIn(config.BRAND_NAME, text)

    def test_fixed_lines_match_the_script(self):
        # ข้อความจากชีต "AI Outbound Script" — แก้ประโยคใน main.py ต้องแก้ที่นี่ด้วยโดยตั้งใจ
        self.assertEqual(main.Q_FOCUS, "ดีเลยค่ะ คุณลูกค้าสนใจเข้าคลาสสนุกๆ ตรวจวัดมวลร่างกาย Boditrax หรือ เวทเทรนนิ่งเป็นพิเศษคะ")
        self.assertEqual(main.Q_BRANCH, "ลูกค้าสะดวกทดลองที่สาขาไหนคะ")
        self.assertEqual(main.Q_DAY, "เป็นวันนี้หรือพรุ่งนี้ดีคะ")
        self.assertEqual(main.Q_PERIOD, "ลูกค้าสะดวกทดลองเล่นช่วงเช้าหรือช่วงเย็นคะ")
        self.assertEqual(main.THANKS, "ขอบคุณค่ะ ขอให้สนุกกับการออกกำลังกายและพบกันที่คลับนะคะ")
        self.assertEqual(main.BYE_DECLINED, "ได้เลยค่ะ ถ้าสนใจหรืออยากได้คำแนะนำเรื่องการออกกำลังกาย ติดต่อพวกเราได้เสมอนะคะ "
                                            "ขอให้วันนี้เป็นวันที่ดีค่ะ สวัสดีค่ะ")

    def test_named_lines_match_the_script(self):
        with mock.patch.object(config, "BRAND_NAME", "Fitness First"), mock.patch.object(config, "AGENT_NAME", "กวิณธิดา"):
            self.assertEqual(
                main.intro_text("คุณสมชาย"),
                "สวัสดีค่ะ คุณสมชาย ดิฉัน กวิณธิดา จาก Fitness First สำนักงานใหญ่ ค่ะ "
                "ช่วงนี้เทรนด์รักสุขภาพกำลังมาแรงเลยอยากชวนคุณสมชายมาฟิตหุ่นด้วยกันค่ะ")
            self.assertEqual(
                main.offer_text("คุณสมชาย"),
                "จากที่ลูกค้าลงทะเบียนรับสิทธิ์เข้ามา ตอนนี้เรามีสิทธิ์ทดลองออกกำลังกายพร้อมเทรนเนอร์ส่วนตัวฟรี หนึ่ง ครั้ง "
                "คุณสมชายสนใจไหมคะ")
            self.assertEqual(
                main.invite_text("คุณสมชาย"),
                "เข้าใจเลยค่ะ สำหรับเป้าหมายแบบนี้ ทาง Fitness First มีทีมที่ช่วยแนะนำการออกกำลังกายให้เหมาะกับลูกค้าด้วยนะคะ "
                "เลยอยากเชิญคุณสมชายเข้ามาทดลองและเยี่ยมชมคลับก่อนค่ะ")

    def test_period_passed_covers_every_period(self):
        self.assertEqual(set(main.PERIOD_PASSED), set(booking.PERIODS))


if __name__ == "__main__":
    unittest.main()

