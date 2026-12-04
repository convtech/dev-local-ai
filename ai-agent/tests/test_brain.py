import base64
import json
import unittest
from unittest import mock

import booking
import brain
import config

STAGES = (brain.STAGE_INTEREST, brain.STAGE_FOCUS, brain.STAGE_BRANCH, brain.STAGE_DAY, brain.STAGE_PERIOD, brain.STAGE_CONFIRM)
WAV = b"RIFF-fake-wav-bytes"


def payload(**data) -> dict:
    body = {"transcript": "x", "answer": brain.UNCLEAR, "declined": False, **data}
    return {"choices": [{"message": {"content": json.dumps(body, ensure_ascii=False)}}], "model": "m", "provider": "p"}


class OptionsTest(unittest.TestCase):
    def test_every_stage_has_options(self):
        for stage in STAGES:
            self.assertTrue(brain.options(stage), stage)

    def test_stage_values(self):
        self.assertEqual(set(brain.options(brain.STAGE_INTEREST)), {"yes", "no"})
        self.assertEqual(set(brain.options(brain.STAGE_CONFIRM)), {"yes", "no"})
        self.assertEqual(set(brain.options(brain.STAGE_FOCUS)), set(booking.INTERESTS))
        self.assertEqual(set(brain.options(brain.STAGE_BRANCH)), {b["id"] for b in config.BRANCHES})
        self.assertEqual(set(brain.options(brain.STAGE_DAY)), set(booking.DAYS))
        self.assertEqual(set(brain.options(brain.STAGE_PERIOD)), set(booking.PERIODS))

    def test_unknown_stage(self):
        with self.assertRaises(ValueError):
            brain.options("nope")

    def test_schema_enum_covers_all_stages_without_duplicates(self):
        enum = brain._schema()["properties"]["answer"]["enum"]
        self.assertEqual(len(enum), len(set(enum)))
        self.assertIn(brain.UNCLEAR, enum)
        for stage in STAGES:
            self.assertLessEqual(set(brain.options(stage)), set(enum), stage)

    def test_prompt_mentions_question_and_every_choice(self):
        for stage in STAGES:
            prompt = brain._system_prompt(stage, "คำถามทดสอบ")
            self.assertIn("คำถามทดสอบ", prompt)
            for value in brain.options(stage):
                self.assertIn(f'"{value}"', prompt, f"{stage}:{value}")

    def test_prompt_declined_rule_per_stage(self):
        self.assertIn("false เสมอ", brain._system_prompt(brain.STAGE_INTEREST, "q"))
        self.assertNotIn("false เสมอ", brain._system_prompt(brain.STAGE_BRANCH, "q"))

    def test_day_and_period_have_extra_guards(self):
        self.assertIn("วันอื่น", brain._system_prompt(brain.STAGE_DAY, "q"))
        self.assertIn("ช่วงบ่าย", brain._system_prompt(brain.STAGE_PERIOD, "q"))

    def test_late_evening_words_count_as_evening(self):
        # จากสายจริง: "สะดวกตอนดึกๆอะครับ" ได้ unclear ต้องพูดซ้ำถึงจับได้ — ตัวเลือกมีแค่เช้า/เย็น คำว่าดึก/ค่ำ/หลังเลิกงานคือเย็น
        evening = brain.options(brain.STAGE_PERIOD)["evening"]
        for word in ("ดึก", "ค่ำ", "หลังเลิกงาน"):
            self.assertIn(word, evening)
        self.assertNotIn("ดึก", brain.options(brain.STAGE_PERIOD)["morning"])


class ShippedBranchesTest(unittest.TestCase):
    """รายชื่อสาขาที่ติดตั้งมากับโปรแกรม (จริงของ Fitness First ไทย) — ผู้โทรพูดสาขาที่ไม่อยู่ในรายการแล้วจับไม่ได้เคยเกิดจริง"""

    def test_ids_are_unique_and_every_branch_has_name_and_aliases(self):
        ids = [b["id"] for b in config.BRANCHES]
        self.assertEqual(len(ids), len(set(ids)))
        for b in config.BRANCHES:
            self.assertTrue(b["name"].strip() and b["aliases"], b["id"])
            self.assertTrue(all(a.strip() for a in b["aliases"]), b["id"])

    def test_all_36_locations_from_the_company_sheet(self):
        # ชีตของบริษัท: 35 คลับ + สำนักงานใหญ่ Sathorn Square (HQ) — ผู้ใช้ยืนยันให้รับนัดได้ทุกแห่ง
        self.assertEqual(len(config.BRANCHES), 36)

    def test_branches_missing_from_the_website_list_are_included(self):
        # จากสายจริง: ลูกค้าพูด "สามย่านมิตรทาวน์" 3 รอบแล้วได้ unclear เพราะรายชื่อจากเว็บไม่มีสาขานี้
        self.assertIn("สามย่านมิตรทาวน์", config.BRANCH_BY_ID["samyan"]["aliases"])
        for branch_id in ("landmark_plaza", "central_rayong", "sathorn_square_hq"):
            self.assertIn(branch_id, config.BRANCH_BY_ID)

    def test_spoken_names_are_written_in_thai(self):
        # ตรวจเสียงจริง (ให้ LLM ถอดเสียง Ara กลับ): ชื่อที่เขียนอังกฤษอ่านเพี้ยนบ่อย เช่น "sukhumvit thirty nine" → "สุขุมวิทเติร์กสิบเก้า",
        # "central changwattana" → "เซ็นทรัลชางวัฒนะ", "seacon square" → "สีคอนสแควร์" — เขียนไทยอ่านถูก
        # the promenade ลอง 7 แบบ x 5 รอบ: "เดอะ พรอมานาด" อ่านนิ่งสุด (5/5) ส่วนแบบอังกฤษได้ยินเป็นอังกฤษหรือเพี้ยน 3/5
        for b in config.BRANCHES:
            self.assertTrue(any("฀" <= ch <= "๿" for ch in b["name"]), b["id"])

    def test_sheet_names_are_still_recognised_from_callers(self):
        # ชื่อที่ AI พูดเป็นไทยแล้ว ชื่ออังกฤษตามชีตต้องยังอยู่ใน aliases ให้จับคำตอบลูกค้าได้
        for branch_id, sheet_name in (("club_icon", "iconsiam"), ("platinum_siam_paragon", "paragon"), ("central_world", "central world")):
            self.assertIn(sheet_name, config.BRANCH_BY_ID[branch_id]["aliases"])

    def test_promenade_is_recognised_in_the_ways_callers_say_it(self):
        # สายจริง: ลูกค้าพูด "พรอมานาด" สองครั้ง AI จับเป็นพระราม 9 — ชื่อที่ AI พูดต้องอยู่ในคำที่ลูกค้าอาจพูด และต้องมีเสียงใกล้เคียงอื่นๆ ด้วย
        aliases = config.BRANCH_BY_ID["the_promenade"]["aliases"]
        for said in ("พรอมานาด", "เดอะ พรอมานาด", "พรอมเมนาด", "โปรมานาด", "the promenade"):
            self.assertIn(said, aliases)

    def test_every_spoken_branch_name_is_also_something_a_caller_may_say(self):
        # ลูกค้ามักพูดซ้ำตามที่ AI พูดชื่อสาขา — ชื่อที่ AI พูดต้องจับคำตอบได้เสมอ
        for b in config.BRANCHES:
            options = brain.options(brain.STAGE_BRANCH)[b["id"]]
            self.assertIn(b["name"], options, b["id"])

    def test_sathorn_club_and_head_office_are_separate(self):
        club, hq = config.BRANCH_BY_ID["platinum_sathorn_square"], config.BRANCH_BY_ID["sathorn_square_hq"]
        self.assertNotEqual(club["name"], hq["name"])
        self.assertIn("สำนักงานใหญ่", hq["aliases"])
        self.assertNotIn("สำนักงานใหญ่", club["aliases"])

    def test_icon_siam_is_a_branch_callers_can_name(self):
        # จากสายจริง: ลูกค้าพูด "ไอคอนสยาม" แล้วระบบตอบ unclear เพราะไม่มีสาขานี้ในรายการ
        club_icon = config.BRANCH_BY_ID["club_icon"]
        self.assertIn("ไอคอนสยาม", club_icon["aliases"])
        self.assertIn("icon siam", club_icon["aliases"])
        self.assertIn("ไอคอนสยาม", brain.options(brain.STAGE_BRANCH)["club_icon"])

    def test_no_alias_is_shared_between_two_branches(self):
        # คำเดียวชี้สองสาขา = LLM ต้องเดา ซึ่งอาจนัดผิดที่
        seen: dict[str, str] = {}
        for b in config.BRANCHES:
            for a in b["aliases"]:
                key = a.strip().lower()
                self.assertNotIn(key, seen, f"{a!r} ซ้ำระหว่าง {seen.get(key)} กับ {b['id']}")
                seen[key] = b["id"]


class ClassifyTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        key = mock.patch.object(config, "OPENROUTER_API_KEY", "test-key-not-real")
        key.start()
        self.addCleanup(key.stop)

    async def run_classify(self, stage: str, response: dict) -> brain.Heard:
        with mock.patch.object(brain, "_post", mock.AsyncMock(return_value=response)):
            return await brain.classify(WAV, stage, "q")

    async def test_valid_answer(self):
        h = await self.run_classify(brain.STAGE_DAY, payload(transcript="พรุ่งนี้ค่ะ", answer="tomorrow"))
        self.assertEqual((h.transcript, h.answer, h.declined), ("พรุ่งนี้ค่ะ", "tomorrow", False))

    async def test_answer_from_other_stage_becomes_unclear(self):
        h = await self.run_classify(brain.STAGE_DAY, payload(answer="morning"))
        self.assertEqual(h.answer, brain.UNCLEAR)

    async def test_declined_ignored_for_interest_but_kept_elsewhere(self):
        self.assertFalse((await self.run_classify(brain.STAGE_INTEREST, payload(answer="no", declined=True))).declined)
        self.assertTrue((await self.run_classify(brain.STAGE_BRANCH, payload(declined=True))).declined)

    async def test_missing_fields_default_to_unclear_and_empty(self):
        h = await self.run_classify(brain.STAGE_CONFIRM, {"choices": [{"message": {"content": "{}"}}]})
        self.assertEqual((h.transcript, h.answer, h.declined), ("", brain.UNCLEAR, False))

    async def test_json_wrapped_in_code_fence(self):
        fenced = {"choices": [{"message": {"content": '```json\n{"transcript":"ยืนยัน","answer":"yes","declined":false}\n```'}}]}
        h = await self.run_classify(brain.STAGE_CONFIRM, fenced)
        self.assertEqual((h.transcript, h.answer), ("ยืนยัน", "yes"))

    async def test_request_body(self):
        post = mock.AsyncMock(return_value=payload(answer="yes"))
        with mock.patch.object(brain, "_post", post):
            await brain.classify(WAV, brain.STAGE_INTEREST, "คำถามทดสอบ")
        body = post.await_args.args[0]
        audio = body["messages"][1]["content"][0]["input_audio"]
        self.assertEqual(base64.b64decode(audio["data"]), WAV)
        self.assertTrue(body["response_format"]["json_schema"]["strict"])
        self.assertEqual(body["models"][0], config.LLM_MODEL)
        self.assertIn("คำถามทดสอบ", body["messages"][0]["content"])

    async def test_routes_to_the_fastest_provider(self):
        # วัดแล้ว: ให้ OpenRouter เลือกผู้ให้บริการที่ตอบไวที่สุด เฉลี่ย 1.53 วิ เทียบกับ 1.77 วิ (ถูก 12/12 เท่ากัน)
        post = mock.AsyncMock(return_value=payload(answer="yes"))
        with mock.patch.object(brain, "_post", post), mock.patch.object(config, "LLM_PROVIDER_SORT", "latency"):
            await brain.classify(WAV, brain.STAGE_INTEREST, "q")
        self.assertEqual(post.await_args.args[0]["provider"], {"sort": "latency"})

    async def test_provider_sort_can_be_turned_off(self):
        post = mock.AsyncMock(return_value=payload(answer="yes"))
        with mock.patch.object(brain, "_post", post), mock.patch.object(config, "LLM_PROVIDER_SORT", ""):
            await brain.classify(WAV, brain.STAGE_INTEREST, "q")
        self.assertNotIn("provider", post.await_args.args[0])

    async def test_branch_stage_checks_the_heard_sound_against_branch_names(self):
        # สายจริง: ลูกค้าพูด "พรอมานาด" AI (ที่เห็นรายชื่อสาขา) จับเป็นพระราม 9 — ถอดเสียงล้วนได้ "พรมานาถ" ใกล้ The Promenade
        calls = []

        async def post(body):
            calls.append("classify" if "response_format" in body else "plain")
            if "response_format" in body:
                return payload(transcript="สาขาพระรามเก้า", answer="centralplaza_grand_rama9")
            return {"choices": [{"message": {"content": "สาขา พรมานาถ"}}]}

        with mock.patch.object(brain, "_post", post), self.assertLogs("brain", level="INFO") as logs:
            h = await brain.classify(WAV, brain.STAGE_BRANCH, "q")
        self.assertEqual(sorted(calls), ["classify", "plain"])
        self.assertEqual(h.answer, "the_promenade")
        self.assertEqual(h.alternatives, ["centralplaza_grand_rama9"])  # เสียงสองทางไม่ตรงกัน = ถามย้ำ ไม่เปลี่ยนเงียบๆ
        self.assertEqual(h.transcript, "สาขาพระรามเก้า")
        # ล็อกต้องบอกว่าได้ยินอะไรและแก้จากสาขาไหนเป็นสาขาไหน — ไว้ตรวจเมื่อสายจริงจับผิด
        text = " ".join(logs.output)
        self.assertIn("พรมานาถ", text)
        self.assertIn("centralplaza_grand_rama9", text)
        self.assertIn("the_promenade", text)

    async def test_ambiguous_branch_sound_is_reported_as_alternatives(self):
        async def post(body):
            if "response_format" in body:
                return payload(transcript="สาขาพระรามสาม", answer="centralplaza_rama3")
            return {"choices": [{"message": {"content": "อ่า เป็น สาขา พรมาส ครับ"}}]}

        with mock.patch.object(brain, "_post", post):
            h = await brain.classify(WAV, brain.STAGE_BRANCH, "q")
        self.assertEqual(h.answer, "centralplaza_rama3")
        self.assertIn("the_promenade", h.alternatives)

    async def test_bare_bangna_asks_even_though_the_llm_picked_a_branch_confidently(self):
        async def post(body):
            if "response_format" in body:
                return payload(transcript="ตัวสาขาบางนาครับ", answer="centralplaza_bangna")
            return {"choices": [{"message": {"content": "ตัว สังข์ ปางนา ครับ"}}]}

        with mock.patch.object(brain, "_post", post):
            h = await brain.classify(WAV, brain.STAGE_BRANCH, "q")
        self.assertEqual(h.answer, "centralplaza_bangna")
        self.assertEqual(h.alternatives, ["mega_bangna"])

    async def test_restricted_question_offers_only_the_candidates_and_also_takes_the_plain_transcription(self):
        # เปลี่ยนโดยตั้งใจ (เดิม: ข้ามถอดเสียงล้วน): ถามย้ำ AI ถูกบีบเลือกจากตัวเลือก จึงต้องเก็บถอดเสียงล้วนไว้ให้ผู้เรียกตรวจว่าเสียงสนับสนุนคำตอบจริงไหม
        calls = []

        async def post(body):
            calls.append("classify" if "response_format" in body else "plain")
            if "response_format" in body:
                return payload(answer="the_promenade")
            return {"choices": [{"message": {"content": "เฉลิมพระมาศครับ"}}]}

        with mock.patch.object(brain, "_post", post):
            h = await brain.classify(WAV, brain.STAGE_BRANCH, "q", only=["the_promenade", "centralplaza_rama3"])
        self.assertEqual(h.answer, "the_promenade")
        self.assertEqual(sorted(calls), ["classify", "plain"])
        self.assertEqual(h.plain, "เฉลิมพระมาศครับ")

    async def test_restricted_question_prompt_lists_only_the_candidates(self):
        post = mock.AsyncMock(return_value=payload(answer="the_promenade"))
        with mock.patch.object(brain, "_post", post):
            await brain.classify(WAV, brain.STAGE_BRANCH, "q", only=["the_promenade", "centralplaza_rama3"])
        prompt = next(c.args[0] for c in post.await_args_list if "response_format" in c.args[0])["messages"][0]["content"]
        self.assertIn('"the_promenade"', prompt)
        self.assertIn('"centralplaza_rama3"', prompt)
        self.assertNotIn('"club_icon"', prompt)

    async def test_restricted_question_never_changes_the_answer_or_sets_alternatives_from_the_plain_text(self):
        async def post(body):
            if "response_format" in body:
                return payload(answer="centralplaza_rama3")
            return {"choices": [{"message": {"content": "พรอมานาด"}}]}  # ใกล้ the_promenade ชัดเจน แต่เส้นทางนี้ห้ามแก้คำตอบ

        with mock.patch.object(brain, "_post", post):
            h = await brain.classify(WAV, brain.STAGE_BRANCH, "q", only=["the_promenade", "centralplaza_rama3"])
        self.assertEqual(h.answer, "centralplaza_rama3")
        self.assertEqual(h.alternatives, [])
        self.assertEqual(h.plain, "พรอมานาด")

    async def test_restricted_question_without_plain_transcription_leaves_plain_empty(self):
        async def post(body):
            if "response_format" in body:
                return payload(answer="the_promenade")
            raise RuntimeError("down")

        with mock.patch.object(brain, "_post", post):
            h = await brain.classify(WAV, brain.STAGE_BRANCH, "q", only=["the_promenade", "centralplaza_rama3"])
        self.assertEqual((h.answer, h.plain), ("the_promenade", ""))

    async def test_restricted_question_skips_the_plain_transcription_when_phonetic_is_off(self):
        post = mock.AsyncMock(return_value=payload(answer="the_promenade"))
        with mock.patch.object(brain, "_post", post), mock.patch.object(config, "BRANCH_PHONETIC", False):
            h = await brain.classify(WAV, brain.STAGE_BRANCH, "q", only=["the_promenade", "centralplaza_rama3"])
        self.assertEqual(post.await_count, 1)
        self.assertEqual(h.plain, "")

    async def test_normal_branch_stage_reports_the_plain_transcription(self):
        async def post(body):
            if "response_format" in body:
                return payload(answer="the_promenade")
            return {"choices": [{"message": {"content": "พรมานาถ"}}]}

        with mock.patch.object(brain, "_post", post):
            h = await brain.classify(WAV, brain.STAGE_BRANCH, "q")
        self.assertEqual(h.plain, "พรมานาถ")

    def test_branch_prompt_carries_the_do_not_invent_hint_and_other_stages_do_not(self):
        hint = "ถอดเสียง (transcript) ตามที่ได้ยินจริงเท่านั้น ห้ามเติมหรือเดาชื่อสาขาจากรายการ"
        self.assertTrue(brain._system_prompt(brain.STAGE_BRANCH, "q").rstrip().endswith("ให้ตอบ unclear"))
        self.assertIn(hint, brain._system_prompt(brain.STAGE_BRANCH, "q"))
        self.assertIn(hint, brain._system_prompt(brain.STAGE_BRANCH, "q", only=["the_promenade", "centralplaza_rama3"]))
        for stage in (brain.STAGE_INTEREST, brain.STAGE_FOCUS, brain.STAGE_DAY, brain.STAGE_PERIOD, brain.STAGE_CONFIRM):
            self.assertNotIn(hint, brain._system_prompt(stage, "q"))

    async def test_real_call_garbled_crystal_asks_which_crystal(self):
        # สายจริง 16 พ.ย. 16:29: ถอดล้วน "ดักกิตตัน ครับ" AI ได้ยินเป็น "เดอะคริสตัลครับ" เลือกราชพฤกษ์ — ต้องถามว่าคริสตัลสาขาไหน
        async def post(body):
            if "response_format" in body:
                return payload(transcript="เดอะคริสตัลครับ", answer="crystal_sb_ratchapruek")
            return {"choices": [{"message": {"content": "ดักกิตตัน ครับ"}}]}

        with mock.patch.object(brain, "_post", post):
            h = await brain.classify(WAV, brain.STAGE_BRANCH, "q")
        self.assertEqual((h.answer, h.alternatives, h.unsupported), ("crystal_sb_ratchapruek", ["crystal_ramindra"], False))

    async def test_clear_crystal_name_asks_nothing(self):
        async def post(body):
            if "response_format" in body:
                return payload(transcript="เดอะ คริสตัล ราชพฤกษ์", answer="crystal_sb_ratchapruek")
            return {"choices": [{"message": {"content": "เดอะ คริสตัล ราชพฤกษ์ ครับ"}}]}

        with mock.patch.object(brain, "_post", post):
            h = await brain.classify(WAV, brain.STAGE_BRANCH, "q")
        self.assertEqual(h.alternatives, [])

    async def test_restricted_question_never_adds_group_alternatives(self):
        async def post(body):
            if "response_format" in body:
                return payload(answer="crystal_sb_ratchapruek")
            return {"choices": [{"message": {"content": "ดักกิตตัน ครับ"}}]}

        with mock.patch.object(brain, "_post", post):
            h = await brain.classify(WAV, brain.STAGE_BRANCH, "q", only=["crystal_sb_ratchapruek", "crystal_ramindra"])
        self.assertEqual(h.alternatives, [])

    async def classify_branch(self, plain_text: str, pick: str) -> brain.Heard:
        async def post(body):
            if "response_format" in body:
                return payload(answer=pick)
            return {"choices": [{"message": {"content": plain_text}}]}

        with mock.patch.object(brain, "_post", post):
            return await brain.classify(WAV, brain.STAGE_BRANCH, "q")

    async def test_pick_far_from_the_plain_transcript_is_flagged_unsupported(self):
        h = await self.classify_branch("คลองมหานาค ครับ", "future_park_rangsit")  # ไม่อยู่ในกลุ่มชื่อซ้ำ (สาขาในกลุ่มจะถามย้ำแทน)
        self.assertEqual((h.answer, h.alternatives, h.unsupported), ("future_park_rangsit", [], True))

    async def test_pick_near_the_plain_transcript_is_not_flagged(self):
        h = await self.classify_branch("เซ็นทรัล รถไฟ", "central_northville")
        self.assertFalse(h.unsupported)

    async def test_empty_plain_transcript_is_not_flagged(self):
        h = await self.classify_branch("", "centralplaza_rama3")
        self.assertFalse(h.unsupported)

    async def test_unclear_pick_is_not_flagged(self):
        h = await self.classify_branch("คลองมหานาค ครับ", brain.UNCLEAR)
        self.assertFalse(h.unsupported)

    async def test_restricted_question_rejects_an_answer_outside_the_candidates(self):
        post = mock.AsyncMock(return_value=payload(answer="club_icon"))
        with mock.patch.object(brain, "_post", post):
            h = await brain.classify(WAV, brain.STAGE_BRANCH, "q", only=["the_promenade", "centralplaza_rama3"])
        self.assertEqual(h.answer, brain.UNCLEAR)

    async def test_branch_stage_can_use_its_own_model(self):
        # ขั้นถามสาขาฟังยากสุด (36 ตัวเลือก ชื่อคล้ายกัน) — ตั้งโมเดลที่เก่งกว่าเฉพาะขั้นนี้ได้ ขั้นอื่นใช้โมเดลหลักที่เร็วและถูก
        seen = []

        async def post(body):
            seen.append(body["models"][0])
            if "response_format" in body:
                return payload(answer="the_promenade")
            return {"choices": [{"message": {"content": "พรอมานาด"}}]}

        with mock.patch.object(brain, "_post", post), mock.patch.object(config, "LLM_MODEL_BRANCH", "vendor/strong-model"), \
                mock.patch.object(config, "LLM_MODEL", "vendor/fast-model"):
            await brain.classify(WAV, brain.STAGE_BRANCH, "q")
            self.assertEqual(sorted(set(seen)), ["vendor/strong-model"])  # ทั้งตัวจับคำตอบและถอดเสียงล้วน
            seen.clear()
            await brain.classify(WAV, brain.STAGE_DAY, "q")
            self.assertEqual(seen, ["vendor/fast-model"])

    async def test_unset_branch_model_uses_the_main_model(self):
        post = mock.AsyncMock(return_value=payload(answer="tomorrow"))
        with mock.patch.object(brain, "_post", post), mock.patch.object(config, "LLM_MODEL_BRANCH", ""), \
                mock.patch.object(config, "LLM_MODEL", "vendor/fast-model"):
            await brain.classify(WAV, brain.STAGE_DAY, "q")
        self.assertEqual(post.await_args.args[0]["models"][0], "vendor/fast-model")

    async def test_branch_model_that_cannot_be_used_falls_back_to_the_main_model(self):
        # โมเดลถูกบัญชีปฏิเสธ (guardrail) หรือล่ม → สายต้องไม่ล้ม: ลองโมเดลหลักต่อ
        async def post(body):
            if body["models"][0] == "vendor/blocked-model":
                raise RuntimeError("OpenRouter error: 0 endpoints available (guardrail)")
            if "response_format" in body:
                return payload(answer="the_promenade")
            return {"choices": [{"message": {"content": "พรอมานาด"}}]}

        with mock.patch.object(brain, "_post", post), mock.patch.object(config, "LLM_MODEL_BRANCH", "vendor/blocked-model"), \
                mock.patch.object(config, "LLM_MODEL", "vendor/fast-model"), self.assertLogs("brain", level="WARNING"):
            h = await brain.classify(WAV, brain.STAGE_BRANCH, "q")
        self.assertEqual(h.answer, "the_promenade")

    async def test_main_model_failure_is_still_raised(self):
        post = mock.AsyncMock(side_effect=RuntimeError("OpenRouter error: boom"))
        with mock.patch.object(brain, "_post", post), mock.patch.object(config, "LLM_MODEL_BRANCH", "vendor/other-model"), \
                self.assertLogs("brain", level="WARNING"):
            with self.assertRaises(RuntimeError):
                await brain.classify(WAV, brain.STAGE_BRANCH, "q")

    async def test_two_hearings_that_disagree_always_ask_instead_of_switching_silently(self):
        # สายทดสอบจริง: ลูกค้าพูด "พระราม 9" — ถอดเสียงล้วนได้ "39" (ตรงสาขา Sukhumvit 39) แต่ AI ได้ยิน "รามอินทรา" ถ้าเปลี่ยนเป็น Sukhumvit 39 เงียบๆ
        # ลูกค้าจะถูกพาไปผิดสาขาโดยไม่รู้ตัว — ต้องถามย้ำระหว่างสองทาง
        async def post(body):
            if "response_format" in body:
                return payload(transcript="รามอินทราค่ะ", answer="crystal_ramindra")
            return {"choices": [{"message": {"content": "39"}}]}

        with mock.patch.object(brain, "_post", post):
            h = await brain.classify(WAV, brain.STAGE_BRANCH, "q")
        self.assertEqual(h.answer, "club_39")
        self.assertEqual(h.alternatives, ["crystal_ramindra"])

    async def test_only_the_branch_stage_pays_for_the_extra_transcription(self):
        post = mock.AsyncMock(return_value=payload(answer="tomorrow"))
        with mock.patch.object(brain, "_post", post):
            await brain.classify(WAV, brain.STAGE_DAY, "q")
        self.assertEqual(post.await_count, 1)

    async def test_transcription_failure_keeps_the_llm_answer(self):
        async def post(body):
            if "response_format" in body:
                return payload(answer="centralplaza_grand_rama9")
            raise RuntimeError("OpenRouter error: boom")

        with mock.patch.object(brain, "_post", post), self.assertLogs("brain", level="WARNING"):
            h = await brain.classify(WAV, brain.STAGE_BRANCH, "q")
        self.assertEqual(h.answer, "centralplaza_grand_rama9")

    async def test_phonetic_check_can_be_turned_off(self):
        post = mock.AsyncMock(return_value=payload(answer="centralplaza_grand_rama9"))
        with mock.patch.object(brain, "_post", post), mock.patch.object(config, "BRANCH_PHONETIC", False):
            await brain.classify(WAV, brain.STAGE_BRANCH, "q")
        self.assertEqual(post.await_count, 1)

    async def test_requires_api_key(self):
        with mock.patch.object(config, "OPENROUTER_API_KEY", ""):
            with self.assertRaises(RuntimeError):
                await brain.classify(WAV, brain.STAGE_INTEREST, "q")

    async def test_api_error_propagates(self):
        post = mock.AsyncMock(side_effect=RuntimeError("OpenRouter error: boom"))
        with mock.patch.object(brain, "_post", post):
            with self.assertRaises(RuntimeError):
                await brain.classify(WAV, brain.STAGE_INTEREST, "q")


if __name__ == "__main__":
    unittest.main()
