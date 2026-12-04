"""จับสาขาด้วยเสียง: เทียบสิ่งที่ลูกค้าพูดจริง (ถอดเสียงล้วน ไม่มีรายชื่อสาขามาชี้นำ) กับชื่อสาขาด้วยโครงพยัญชนะ
เหตุผล: สายจริง ลูกค้าพูด "พรอมานาด" AI จับเป็นพระราม 3/9 ทุกครั้ง เพราะมีรายชื่อสาขา "พระราม" หลายสาขาชี้นำ
แต่ถอดเสียงล้วนได้ "พอมาน่า", "พรมานาถ", "พรหมนาถ" ซึ่งโครงพยัญชนะตรงกับ "พรอมานาด"
ตัวอย่างในเทสต์คือผลถอดเสียงจริงจากสายทดสอบ"""
import unittest

import brain
import config
import phonetic

ROMA9, ROMA3, PROM = "centralplaza_grand_rama9", "centralplaza_rama3", "the_promenade"


class SkeletonTest(unittest.TestCase):
    def test_vowels_tones_and_fillers_are_ignored(self):
        self.assertEqual(phonetic.skeleton("สาขา พรมานาถ ครับ"), phonetic.skeleton("พรอมานาด"))
        self.assertEqual(phonetic.skeleton("พรหมนาถ"), phonetic.skeleton("พรอมานาด"))

    def test_similar_sounding_consonants_are_treated_alike(self):
        # ท/ธ/ถ/ด/ต เสียงเดียวกัน ร/ล สลับกันบ่อยในเสียงสาย
        self.assertEqual(phonetic.skeleton("นาถ"), phonetic.skeleton("นาด"))
        self.assertEqual(phonetic.skeleton("ลาด"), phonetic.skeleton("ราด"))

    def test_silent_consonant_before_karan_is_dropped(self):
        self.assertEqual(phonetic.skeleton("พันธ์"), phonetic.skeleton("พัน"))

    def test_digits_are_read_as_thai_numbers(self):
        self.assertEqual(phonetic.skeleton("พระราม 9"), phonetic.skeleton("พระรามเก้า"))

    def test_empty_and_non_thai_text_have_no_skeleton(self):
        self.assertEqual(phonetic.skeleton(""), "")
        self.assertEqual(phonetic.skeleton("the promenade"), "")


class PickTest(unittest.TestCase):
    def pick(self, heard: str, llm: str) -> str:
        return phonetic.pick_branch(heard, llm, config.BRANCHES)

    def test_promenade_heard_as_rama_is_corrected(self):
        # "เฉลิมพระมาศครับ" = ผลถอดเสียงล้วนจริงของสายทดสอบ 16 พ.ย. (ลูกค้าพูด "พรอมานาด" AI เห็นรายชื่อแต่งเป็น "พระรามเก้า")
        for heard in ("สาขา พรมานาถ", "สาขา พรหมนาถ", "ค่าสาขา พรอมมานาท", "สาขา พอมาน่า ครับ", "เฉลิมพระมาศครับ"):
            self.assertEqual(self.pick(heard, ROMA9), PROM, heard)
            self.assertEqual(self.pick(heard, ROMA3), PROM, heard)

    def test_agreement_keeps_the_answer(self):
        self.assertEqual(self.pick("พระรามเก้าครับ", ROMA9), ROMA9)
        self.assertEqual(self.pick("เซ็นทรัลพระราม 9 ค่ะ", ROMA9), ROMA9)
        self.assertEqual(self.pick("พรอมานาดครับ", PROM), PROM)

    def test_rama_branches_are_not_confused_with_each_other(self):
        self.assertEqual(self.pick("พระรามสาม", ROMA3), ROMA3)
        self.assertEqual(self.pick("พระราม 2 ครับ", "centralplaza_rama2"), "centralplaza_rama2")

    def test_garbled_speech_does_not_override_the_llm(self):
        # ถอดเสียงได้คำที่ไม่ใกล้ชื่อสาขาใดเลย → ไม่เดา เชื่อ AI ตามเดิม
        self.assertEqual(self.pick("คลองมหานาค ครับ", ROMA3), ROMA3)
        self.assertEqual(self.pick("ตลาดมหาชัยครับ", ROMA3), ROMA3)
        self.assertEqual(self.pick("อา สาขา ธรรมะนาถะ", ROMA3), ROMA3)

    def test_llm_unclear_is_never_overridden(self):
        # AI บอกว่าไม่แน่ใจ = ถามซ้ำ ปลอดภัยกว่าให้โปรแกรมเดาแทน
        self.assertEqual(self.pick("พรมานาถ", brain.UNCLEAR), brain.UNCLEAR)

    def test_empty_transcript_keeps_the_answer(self):
        self.assertEqual(self.pick("", ROMA3), ROMA3)
        self.assertEqual(self.pick("ok", ROMA3), ROMA3)  # สั้นเกินกว่าจะตัดสิน

    def test_unknown_llm_answer_is_returned_untouched(self):
        self.assertEqual(self.pick("พรมานาถ", "no_such_branch"), "no_such_branch")


class AmbiguousNameTest(unittest.TestCase):
    """สายทดสอบจริง: ลูกค้าพูดแค่ "บางนา" (หมายถึงเมกา บางนา) AI เดาเป็นเซ็นทรัล บางนาเงียบๆ — ชื่อสั้นที่ใช้ร่วมกันหลายสาขาต้องถามย้ำ"""

    def alts(self, heard: str, answer: str) -> list[str] | None:
        # heard = ถอดเสียงล้วน (ไม่มีรายชื่อสาขาชี้นำ) — ที่ AI ถอดตอนเลือกคำตอบถูกชี้นำ ไม่ใช้
        return phonetic.ambiguous_alternatives(heard, answer, config.BRANCH_AMBIGUOUS, config.BRANCH_BY_ID)

    def test_bangna_alone_asks_between_central_and_mega(self):
        self.assertEqual(self.alts("บางนา", "centralplaza_bangna"), ["mega_bangna"])
        self.assertEqual(self.alts("บางนา", "mega_bangna"), ["centralplaza_bangna"])

    def test_real_garbled_hearing_of_bangna_still_asks(self):
        # สายจริง: ถอดเสียงล้วนได้ "ตัว สังข์ ปางนา" (ป/บ เสียงใกล้กัน — โครงเสียงเท่ากับ "บางนา")
        self.assertEqual(self.alts("ตัว สังข์ ปางนา ครับ", "centralplaza_bangna"), ["mega_bangna"])

    def test_the_full_name_is_not_ambiguous(self):
        self.assertEqual(self.alts("เซ็นทรัล บางนา", "centralplaza_bangna"), [])
        self.assertEqual(self.alts("เมกา บางนา ครับ", "mega_bangna"), [])
        self.assertEqual(self.alts("central bangna", "centralplaza_bangna"), [])
        self.assertEqual(self.alts("mega bangna", "mega_bangna"), [])

    def test_bare_rama_asks_which_rama(self):
        self.assertEqual(sorted(self.alts("พระรามครับ", "centralplaza_rama3")), ["centralplaza_grand_rama9", "centralplaza_rama2"])
        self.assertEqual(self.alts("พระราม สาม", "centralplaza_rama3"), [])
        self.assertEqual(self.alts("เซ็นทรัล พระราม เก้า", "centralplaza_grand_rama9"), [])

    def test_sathorn_club_versus_head_office(self):
        self.assertEqual(self.alts("สาทร", "platinum_sathorn_square"), ["sathorn_square_hq"])
        self.assertEqual(self.alts("สาทร สแควร์", "platinum_sathorn_square"), [])
        self.assertEqual(self.alts("สาทร สแควร์ สำนักงานใหญ่", "sathorn_square_hq"), [])
        self.assertEqual(self.alts("สาทร สแควร์", "sathorn_square_hq"), ["platinum_sathorn_square"])  # ไม่ได้พูดสำนักงานใหญ่ = ไม่แน่ใจ

    def test_crystal_and_siam(self):
        self.assertEqual(self.alts("คริสตัล", "crystal_ramindra"), ["crystal_sb_ratchapruek"])
        self.assertEqual(self.alts("คริสตัล ราชพฤกษ์", "crystal_sb_ratchapruek"), [])
        self.assertEqual(self.alts("สยาม", "club_icon"), ["platinum_siam_paragon"])
        self.assertEqual(self.alts("ไอคอนสยาม", "club_icon"), [])
        self.assertEqual(self.alts("สยามพารากอน", "platinum_siam_paragon"), [])

    def test_unrelated_names_never_trigger(self):
        for heard, answer in (("ท่าพระ", "mall_thapra"), ("ขอนแก่น", "centralplaza_khonkaen"), ("พรอมานาด", "the_promenade")):
            self.assertIsNone(self.alts(heard, answer), heard)  # None = ไม่เกี่ยวกลุ่มคำร่วม ใช้เกณฑ์เทียบเสียงทั่วไป

    def test_answer_outside_every_group_or_empty_text_is_ignored(self):
        self.assertIsNone(self.alts("", "centralplaza_bangna"))
        self.assertIsNone(self.alts("บางนา", "mall_thapra"))

    def test_a_clear_full_name_does_not_fall_back_to_the_general_sound_check(self):
        # เสียงชัดแล้ว (พูด "เซ็นทรัล บางนา" ครบ) = [] ไม่ใช่ None — ไม่ให้เกณฑ์เทียบเสียงทั่วไปมาถามย้ำซ้ำจากถอดเสียงที่เพี้ยนเล็กน้อย
        self.assertEqual(self.alts("เซ็นทรัล บางนา", "centralplaza_bangna"), [])

    def test_groups_in_branches_json_are_consistent(self):
        ids = {b["id"] for b in config.BRANCHES}
        for g in config.BRANCH_AMBIGUOUS:
            self.assertTrue(g["words"] and len(g["branches"]) >= 2)
            self.assertTrue(set(g["branches"]) <= ids)
            for bid in g["branches"]:
                # สมาชิกทุกสาขาต้องมีคำเรียกที่ยาวกว่าคำร่วม (ไม่งั้นลูกค้าพูดชื่อเต็มแล้วก็ยังถูกถามย้ำ)
                self.assertTrue(phonetic.distinguishing_aliases(config.BRANCH_BY_ID[bid], g["words"]), (g["words"], bid))


class EnglishSpeechTest(unittest.TestCase):
    """ลูกค้าพูดชื่ออังกฤษ → ถอดเสียงล้วนเป็นตัวละติน เทียบกับชื่ออังกฤษของสาขาด้วยตัวอักษร (ตรวจเสียงสังเคราะห์ครบ 36 สาขา:
    "the mall thapra" ถูกถอดเป็น "The Mall Saphra" แล้ว AI เลือกบางแคเงียบๆ)"""

    def test_english_mishearing_is_corrected_to_the_nearest_english_name(self):
        self.assertEqual(phonetic.pick_branch("The Mall Saphra", "mall_bangkhae", config.BRANCHES), "mall_thapra")
        self.assertEqual(phonetic.pick_branch("the promenade", ROMA3, config.BRANCHES), PROM)

    def test_correct_english_answer_is_kept(self):
        self.assertEqual(phonetic.pick_branch("The Mall Tha Phra", "mall_thapra", config.BRANCHES), "mall_thapra")
        self.assertEqual(phonetic.pick_branch("Central Rama 3", ROMA3, config.BRANCHES), ROMA3)

    def test_english_names_of_every_branch_are_unambiguous_for_their_own_branch(self):
        for b in config.BRANCHES:
            for said in (b["name"], *b["aliases"]):
                if not any("฀" <= ch <= "๿" for ch in said):
                    self.assertEqual(phonetic.alternatives(said, b["id"], config.BRANCHES), [], f"{b['id']}: {said}")

    def test_short_or_unrelated_english_text_is_ignored(self):
        self.assertEqual(phonetic.pick_branch("yes please", ROMA3, config.BRANCHES), ROMA3)
        self.assertEqual(phonetic.pick_branch("okay", ROMA3, config.BRANCHES), ROMA3)


class SpeechFillerTest(unittest.TestCase):
    """สายทดสอบจริง 5600: ลูกค้าพูด "เป็นตัวลุมพินี" คำว่า "ตัว" ติดมาในโครงเสียง คะแนนตกต่ำกว่าเกณฑ์ → ถามย้ำโดยไม่จำเป็น"""

    def test_filler_words_around_the_branch_name_are_ignored(self):
        for filler in ("เป็นตัว", "อ๋อ ", "คือ ", "แบบ ", "โอเค ", "ใช่ ", "อันนี้ ", "ประมาณ "):
            self.assertEqual(phonetic.skeleton(f"{filler}ลุมพินี ครับ"), phonetic.skeleton("ลุมพินี"), filler)

    def test_clear_name_with_a_filler_does_not_trigger_a_question(self):
        self.assertEqual(phonetic.alternatives("อ่า เป็น ตัว ลุมพินี ครับ", "platinum_q_house_lumpini", config.BRANCHES), [])
        self.assertEqual(phonetic.alternatives("เป็นตัวสาขาปิ่นเกล้าครับ", "centralplaza_pinklao", config.BRANCHES), [])

    def test_no_filler_erases_a_thai_name_a_caller_may_say(self):
        # คำเติมถูกตัดทุกที่ที่พบ — ต้องไม่ไปกินส่วนของชื่อสาขา (ถ้าโครงเสียงของชื่อว่างเปล่า จะเทียบไม่ได้เลย)
        for b in config.BRANCHES:
            for said in (b["name"], *b["aliases"]):
                # ข้ามคำที่ไม่มีพยัญชนะให้เทียบอยู่แล้ว (เช่น "เอไอเอ" = สระล้วน) — ตรวจเฉพาะคำที่ถูกตัดจนว่างเพราะคำเติม
                if any(ch in phonetic._CONSONANT for ch in said):
                    self.assertTrue(phonetic.skeleton(said), f"{b['id']}: {said}")


class LandmarkPlazaTest(unittest.TestCase):
    """สายทดสอบจริง: ลูกค้าพูดชื่อ Landmark Plaza ถอดเสียงล้วนได้แค่ "พลาซ่า" (คำ "แลนด์มาร์ค" หาย) AI เลือกสยามพารากอน"""

    def test_plaza_alone_is_a_way_to_say_landmark_plaza(self):
        aliases = config.BRANCH_BY_ID["landmark_plaza"]["aliases"]
        for said in ("พลาซ่า", "พลาซา", "plaza", "แลนด์มาร์ก"):
            self.assertIn(said, aliases)

    def test_heard_plaza_is_corrected_from_paragon_to_landmark_plaza(self):
        self.assertEqual(phonetic.pick_branch("สาขา พลาซ่า ครับ", "platinum_siam_paragon", config.BRANCHES), "landmark_plaza")

    def test_a_short_alias_does_not_pull_in_other_words(self):
        # alias สั้นเทียบแบบเป๊ะเท่านั้น: "พรมาส" (prms) ไม่ควรไปใกล้ "พลาซ่า" (prs) จนแย่งที่ของ The Promenade ใน alternatives
        self.assertIn("the_promenade", phonetic.alternatives("อ่า เป็น สาขา พรมาส ครับ", "centralplaza_rama3", config.BRANCHES))

    def test_central_plaza_branches_are_not_stolen_by_the_word_plaza(self):
        # "เซ็นทรัลพลาซา ปิ่นเกล้า/บางนา" ต้องยังจับเป็นสาขาของตัวเอง ไม่ใช่ Landmark Plaza
        self.assertEqual(phonetic.pick_branch("เซ็นทรัล พลาซา ปิ่นเกล้า ครับ", "centralplaza_pinklao", config.BRANCHES), "centralplaza_pinklao")
        self.assertEqual(phonetic.pick_branch("เซ็นทรัลพลาซา บางนา", "centralplaza_bangna", config.BRANCHES), "centralplaza_bangna")
        self.assertEqual(phonetic.alternatives("เซ็นทรัล พลาซา ปิ่นเกล้า", "centralplaza_pinklao", config.BRANCHES), [])


class AlternativesTest(unittest.TestCase):
    """เสียงกำกวมระหว่างหลายสาขา → ถามลูกค้าย้ำแทนเดา (สายจริง: พรอมานาด ถูกได้ยินเป็น "พรมาส" ใกล้พระราม 3 มากกว่า)"""

    def alternatives(self, heard: str, llm: str) -> list[str]:
        return phonetic.alternatives(heard, llm, config.BRANCHES)

    def test_promenade_heard_as_pramas_offers_the_other_candidates(self):
        alts = self.alternatives("อ่า เป็น สาขา พรมาส ครับ", ROMA3)
        self.assertIn(PROM, alts)
        self.assertLessEqual(len(alts), phonetic.MAX_ALTERNATIVES)
        self.assertNotIn(ROMA3, alts)

    def test_generic_rama_asks_which_rama(self):
        alts = self.alternatives("พระรามครับ", ROMA9)
        self.assertTrue({ROMA3, "centralplaza_rama2"} & set(alts))

    def test_clear_speech_never_triggers_a_question(self):
        for heard, answer in (("พระรามสามครับ", ROMA3), ("เซ็นทรัลพระรามเก้า", ROMA9), ("พรอมานาดครับ", PROM), ("ไอคอนสยามครับ", "club_icon")):
            self.assertEqual(self.alternatives(heard, answer), [], heard)

    def test_every_name_a_caller_may_say_is_unambiguous_for_its_own_branch(self):
        # ไม่มีชื่อ/คำที่ลูกค้าพูดคำไหนทำให้ AI ต้องถามย้ำโดยไม่จำเป็น
        for b in config.BRANCHES:
            for said in (b["name"], *b["aliases"]):
                self.assertEqual(self.alternatives(said, b["id"]), [], f"{b['id']}: {said}")

    def test_unclear_or_unknown_answer_has_no_alternatives(self):
        self.assertEqual(self.alternatives("พรมาส", brain.UNCLEAR), [])
        self.assertEqual(self.alternatives("พรมาส", "no_such_branch"), [])
        self.assertEqual(self.alternatives("", ROMA3), [])

    def test_too_short_a_sound_is_not_enough_to_judge(self):
        # เสียงสังเคราะห์ "ท่าพระ" ถูกถอดเป็น "ทา ปะ" (tp) ได้ ถ้าเอาโครง 2 ตัวมาตัดสิน จะถามย้ำ/แก้ผิดโดยไม่จำเป็น
        self.assertEqual(self.alternatives("ทา ปะ ครับ", "mall_thapra"), [])
        self.assertEqual(phonetic.pick_branch("ทา ปะ ครับ", "mall_thapra", config.BRANCHES), "mall_thapra")

    def test_garbled_speech_far_from_every_branch_has_no_alternatives(self):
        self.assertEqual(self.alternatives("คลองมหานาค ครับ", ROMA3), [])


class UnverifiedGroupTest(unittest.TestCase):
    """สายจริง 16 พ.ย. 16:29: ลูกค้าพูด "คริสตัล" ถอดล้วนเพี้ยนเป็น "ดักกิตตัน" ไม่มีคำร่วมให้จับ แต่ AI เลือกราชพฤกษ์เงียบๆ (50% ผิด)
    สาขาที่เลือกอยู่ในกลุ่มชื่อซ้ำ + ไม่ได้ยินชื่อที่แยกสาขาได้ = ยังไม่รู้ว่าสาขาไหน ต้องถามย้ำ"""
    RAT, RAM = "crystal_sb_ratchapruek", "crystal_ramindra"

    def alts(self, plain: str, answer: str) -> list[str]:
        return phonetic.unverified_group_alternatives(plain, answer, config.BRANCH_AMBIGUOUS, config.BRANCH_BY_ID)

    def test_real_garbled_crystal_asks_for_the_other_branch(self):
        self.assertEqual(self.alts("ดักกิตตัน ครับ", self.RAT), [self.RAM])
        self.assertEqual(self.alts("ดักกิตตัน ครับ", self.RAM), [self.RAT])

    def test_a_distinguishing_name_heard_asks_nothing(self):
        self.assertEqual(self.alts("เดอะ คริสตัล ราชพฤกษ์", self.RAT), [])
        self.assertEqual(self.alts("ราชพฤกษ์ครับ", self.RAT), [])
        self.assertEqual(self.alts("เมกา บางนา", "mega_bangna"), [])

    def test_garbled_speech_in_the_other_groups_asks_for_the_rest_of_the_group(self):
        self.assertEqual(self.alts("ดักกิตตัน ครับ", "centralplaza_bangna"), ["mega_bangna"])
        self.assertEqual(self.alts("ดักกิตตัน ครับ", ROMA3), ["centralplaza_rama2", ROMA9])  # เพดาน MAX_ALTERNATIVES = 2

    def test_pick_outside_every_group_or_unusable_text_is_not_asked(self):
        self.assertEqual(self.alts("ดักกิตตัน ครับ", PROM), [])
        self.assertEqual(self.alts("", self.RAT), [])
        self.assertEqual(self.alts("ครับ", self.RAT), [])

    def test_clear_names_of_group_members_are_never_asked(self):
        # ชื่อ/คำเรียกที่ยาวกว่าคำร่วมของกลุ่ม พูดชัดแล้วต้องไม่ถูกถามซ้ำ · ที่เหลือ (มีแต่คำร่วม) = กำกวมจริง
        asked = []
        for group in config.BRANCH_AMBIGUOUS:
            for bid in group["branches"]:
                branch = config.BRANCH_BY_ID[bid]
                distinguishing = phonetic.distinguishing_aliases(branch, group["words"])
                for text in (branch["name"], *branch["aliases"]):
                    if not any(phonetic._heard(text)):
                        continue
                    result = phonetic.unverified_group_alternatives(text, bid, config.BRANCH_AMBIGUOUS, config.BRANCH_BY_ID)
                    if text in distinguishing:
                        self.assertEqual(result, [], (bid, text))
                    elif result:
                        asked.append((bid, text))
        # เหลือเฉพาะคำที่กำกวมจริง (ไม่มีส่วนที่แยกสาขา) — "สาทร" เฉยๆ ถามระหว่างสาทร สแควร์กับสำนักงานใหญ่
        self.assertEqual(asked, [("platinum_sathorn_square", "สาทร")])


class ConfirmsTest(unittest.TestCase):
    """ถามย้ำแล้ว AI ถูกบีบให้เลือกจากตัวเลือก — ต้องมีเสียงถอดล้วนสนับสนุนคำตอบจริง ไม่งั้นเป็น "ผิดแบบเงียบ" """
    CAND = [ROMA9, "centralplaza_chonburi", "landmark_plaza"]
    NEAR = ["centralplaza_rama2", ROMA3, ROMA9]

    def confirms(self, heard: str, answer: str, candidates: list[str]) -> bool:
        return phonetic.confirms(heard, answer, candidates, config.BRANCHES)

    def test_real_call_promenade_is_not_confirmed_as_any_candidate(self):
        # สายจริง 16 พ.ย. 14:44: ลูกค้าพูด "พรอมานาด" ถอดล้วนได้ "เฉลิมพระมาศครับ" แต่ AI ถูกบีบให้ตอบพระราม 9
        self.assertFalse(self.confirms("เฉลิมพระมาศครับ", ROMA9, self.CAND))

    def test_clear_speech_of_the_answer_is_confirmed(self):
        self.assertTrue(self.confirms("พระรามเก้าครับ", ROMA9, self.CAND))
        self.assertTrue(self.confirms("ชลบุรี", "centralplaza_chonburi", self.CAND))

    def test_empty_or_too_short_text_does_not_confirm(self):
        self.assertFalse(self.confirms("", ROMA9, self.CAND))
        self.assertFalse(self.confirms("ครับ", ROMA9, self.CAND))

    def test_answer_outside_the_candidates_does_not_confirm(self):
        self.assertFalse(self.confirms("พระรามเก้าครับ", ROMA9, ["centralplaza_chonburi", "landmark_plaza"]))

    def test_close_candidates_are_told_apart_by_the_spoken_number(self):
        self.assertTrue(self.confirms("พระราม สาม", ROMA3, self.NEAR))

    def test_ambiguous_speech_between_candidates_does_not_confirm(self):
        self.assertFalse(self.confirms("พระราม", ROMA3, self.NEAR))


    def test_a_non_offered_branch_is_not_accepted_as_a_similar_candidate(self):
        # สายจริงคือลูกค้าพูดสาขาที่ไม่อยู่ในตัวเลือก — ตัวเลือกที่เสียงคล้ายต้องไม่ผ่านเพียงเพราะชนะตัวเลือกอื่น
        tail = ["centralplaza_chonburi", "landmark_plaza"]
        cases = [("พระราม 2", ROMA3), ("เซ็นทรัล พระราม สอง", ROMA3), ("เดอะมอลล์ บางแค", "mall_bangkapi"), ("พรอมานาด", "crystal_ramindra"),
                 ("เซ็นทรัล นอร์ธวิลล์", "central_world")]
        for heard, answer in cases:
            with self.subTest(heard=heard, answer=answer):
                self.assertFalse(self.confirms(heard, answer, [answer, *tail]))
        self.assertFalse(self.confirms("sathorn square", "sathorn_square_hq", ["sathorn_square_hq", "seacon_square", "landmark_plaza"]))

    def test_exact_full_names_are_accepted_inside_the_ambiguity_groups(self):
        for heard, answer in (("เซ็นทรัล พระราม สอง", "centralplaza_rama2"), ("เซ็นทรัล พระราม สาม", ROMA3), ("central rama 9", ROMA9)):
            with self.subTest(heard=heard):
                self.assertTrue(self.confirms(heard, answer, self.NEAR))
        pair = ["platinum_sathorn_square", "sathorn_square_hq"]
        self.assertTrue(self.confirms("sathorn square", pair[0], pair))
        self.assertFalse(self.confirms("sathorn square", pair[1], pair))

    def test_no_branch_name_confirms_a_different_branch(self):
        ids = [b["id"] for b in config.BRANCHES]
        rejected = []
        for i, b in enumerate(config.BRANCHES):
            candidates = [b["id"], ids[(i + 1) % len(ids)], ids[(i + 2) % len(ids)]]
            for text in (b["name"], *b["aliases"]):
                if not any(phonetic._heard(text)):
                    continue
                for other in candidates[1:]:
                    self.assertFalse(phonetic.confirms(text, other, candidates, config.BRANCHES), (text, other))
                if not phonetic.confirms(text, b["id"], candidates, config.BRANCHES):
                    rejected.append((b["id"], text))
        self.assertEqual(rejected, [])


class SupportsTest(unittest.TestCase):
    """ตัวเลือกที่ AI เลือกมีเสียงรองรับไหม — ไม่รองรับ = AI เห็นรายชื่อแล้วแต่งชื่อสาขาเอง (สายจริง: "พีวัน" → ฟิวเจอร์พาร์ครังสิต)"""

    def supports(self, heard: str, branch: str) -> bool:
        return phonetic.supports(heard, branch, config.BRANCHES)

    def test_garbled_speech_far_from_the_pick_is_not_supported(self):
        self.assertFalse(self.supports("คลองมหานาค ครับ", ROMA3))
        self.assertFalse(self.supports("เฉลิมพระมาศครับ", ROMA9))

    def test_speech_near_the_pick_is_supported(self):
        self.assertTrue(self.supports("เซ็นทรัล รถไฟ", "central_northville"))  # สายจริง คะแนน 0.71
        self.assertTrue(self.supports("พระรามเก้าครับ", ROMA9))

    def test_unusable_text_or_unknown_branch_gives_no_evidence_against_the_pick(self):
        self.assertTrue(self.supports("", ROMA3))
        self.assertTrue(self.supports("ครับ", ROMA3))
        self.assertTrue(self.supports("พระรามเก้าครับ", "no_such_branch"))

    def test_short_branch_name_with_extra_words_is_still_supported(self):
        # ชื่อสั้น (โครงพยัญชนะสั้นกว่า MIN_ALIAS_LENGTH) เทียบคล้ายๆ ไม่ได้ — มีคำอื่นพ่วงต้องไม่ถูกมองว่าไม่รองรับ ถ้าชื่อสาขาอยู่ในประโยคเป๊ะ
        for heard, branch in (("ทีวัน สุขุมวิท", "platinum_t_one_building"), ("ทีวันเอกมัยค่ะ", "platinum_t_one_building"),
                              ("ตึกทีวันครับ", "platinum_t_one_building"), ("อยากไปทีวันที่อยู่ใกล้ออฟฟิศ", "platinum_t_one_building"),
                              ("แถวๆ โฮมโปร", "homepro_petchkasem"), ("แถวๆ ซีคอน", "seacon_square")):
            with self.subTest(heard=heard):
                self.assertTrue(self.supports(heard, branch))

    def test_real_garbles_stay_unsupported(self):
        for heard, branch in (("เฉลิมพระมาศครับ", ROMA9), ("ครับ เป็นสาขาพีวัน ครับ", "future_park_rangsit"),
                              ("ติด ตั้ง ครับ", "centralplaza_pinklao"), ("คลองมหานาค ครับ", ROMA3)):
            with self.subTest(heard=heard):
                self.assertFalse(self.supports(heard, branch))

    def test_real_call_t_one_heard_as_p_one_now_picks_t_one(self):
        self.assertEqual(phonetic.pick_branch("ครับ เป็นสาขาพีวัน ครับ", "future_park_rangsit", config.BRANCHES), "platinum_t_one_building")


class ClarifyTextTest(unittest.TestCase):
    def test_two_branches(self):
        text = phonetic.clarify_text([ROMA3, PROM], config.BRANCH_BY_ID)
        self.assertEqual(text, "ขออภัยค่ะ ลูกค้าหมายถึง เซ็นทรัล พระราม สาม หรือ เดอะ พรอมานาด คะ")

    def test_three_branches(self):
        text = phonetic.clarify_text([ROMA3, "centralplaza_rama2", PROM], config.BRANCH_BY_ID)
        # สายจริง: "นอร์ธวิลล์ อุดร หรือ เวิลด์" ฟังเหมือนตัวเลือกเดียว — ทุกตัวเลือกคั่นด้วย "หรือ"
        self.assertEqual(text, "ขออภัยค่ะ ลูกค้าหมายถึง เซ็นทรัล พระราม สาม หรือ เซ็นทรัล พระราม สอง หรือ เดอะ พรอมานาด คะ")

    def test_short_spoken_names_are_read_out_in_full_when_asking_again(self):
        # สายจริง: ถามย้ำพูดแค่ "อุดร" — ตอนถามย้ำให้พูดชื่อเต็ม (ประโยคยืนยันนัดยังใช้ชื่อสั้นตามเดิม)
        text = phonetic.clarify_text(["central_northville", "centralplaza_udonthani", "central_world"], config.BRANCH_BY_ID)
        self.assertEqual(text, "ขออภัยค่ะ ลูกค้าหมายถึง เซ็นทรัล นอร์ธวิลล์ หรือ เซ็นทรัล อุดรธานี หรือ เซ็นทรัลเวิลด์ คะ")
        text = phonetic.clarify_text(["centralplaza_khonkaen", "centralplaza_chonburi"], config.BRANCH_BY_ID)
        self.assertEqual(text, "ขออภัยค่ะ ลูกค้าหมายถึง เซ็นทรัล ขอนแก่น หรือ เซ็นทรัล ชลบุรี คะ")
        self.assertEqual(config.BRANCH_BY_ID["centralplaza_udonthani"]["name"], "อุดร")


if __name__ == "__main__":
    unittest.main()
