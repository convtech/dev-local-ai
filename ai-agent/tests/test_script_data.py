"""ตัวโหลด/ตัวตรวจ script.json + stages.json: ผิดที่ไหนต้องล้มตั้งแต่โหลดพร้อมบอกไฟล์ + key + สิ่งที่ผิด"""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

import script_data
from script_data import ScriptError


class ScriptDataTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        for name in ("script.json", "stages.json"):
            shutil.copy(script_data.FLOW_DIR / name, self.dir / name)

    def _read(self, name: str) -> dict:
        return json.loads((self.dir / name).read_text(encoding="utf-8"))

    def _write(self, name: str, data) -> None:
        (self.dir / name).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def _edit_script(self, **changes):
        data = self._read("script.json")
        for key, value in changes.items():
            if value is None:
                del data[key]
            else:
                data[key] = value
        self._write("script.json", data)

    def _edit_stages(self, mutate):
        data = self._read("stages.json")
        mutate(data)
        self._write("stages.json", data)

    def test_shipped_flow_loads(self):
        flow = script_data.load()
        data = self._read("script.json")
        self.assertEqual(set(data), set(script_data.TEXT_KEYS))
        for key, allowed in script_data.TEXT_KEYS.items():
            with self.subTest(key=key):
                self.assertTrue(flow.text(key, **{v: "x" for v in allowed}))
        self.assertIsInstance(script_data.flow, script_data.Flow)

    def test_text_substitutes_values(self):
        self._edit_script(offer="เชิญ {name} ค่ะ")
        flow = script_data.load(self.dir)
        self.assertEqual(flow.text("offer", name="คุณสมชาย"), "เชิญ คุณสมชาย ค่ะ")

    def test_list_parts_are_joined_without_separator(self):
        self._edit_script(thanks=["ขอบคุณค่ะ ", "พบกันนะคะ"])
        flow = script_data.load(self.dir)
        self.assertEqual(flow.text("thanks"), "ขอบคุณค่ะ พบกันนะคะ")

    def test_values_containing_braces_are_not_reinterpreted(self):
        self._edit_script(offer="{name}สนใจไหมคะ")
        flow = script_data.load(self.dir)
        self.assertEqual(flow.text("offer", name="{brand} {0}"), "{brand} {0}สนใจไหมคะ")

    def test_missing_key_is_reported_with_the_key_name(self):
        self._edit_script(q_day=None)
        with self.assertRaises(ScriptError) as ctx:
            script_data.load(self.dir)
        self.assertIn("q_day", str(ctx.exception))
        self.assertIn("script.json", str(ctx.exception))

    def test_unknown_key_is_rejected(self):
        self._edit_script(q_dya="เป็นวันนี้หรือพรุ่งนี้ดีคะ")
        with self.assertRaises(ScriptError) as ctx:
            script_data.load(self.dir)
        self.assertIn("q_dya", str(ctx.exception))

    def test_unknown_placeholder_is_rejected(self):
        self._edit_script(offer="{nmae}สนใจไหมคะ")
        with self.assertRaises(ScriptError) as ctx:
            script_data.load(self.dir)
        message = str(ctx.exception)
        self.assertIn("offer", message)
        self.assertIn("nmae", message)

    def test_unbalanced_or_escaped_braces_are_rejected(self):
        for bad in ("{name สนใจไหมคะ", "สนใจ}ไหมคะ", "สนใจ {{name}} ไหมคะ"):
            with self.subTest(text=bad):
                self._edit_script(offer=bad)
                with self.assertRaises(ScriptError) as ctx:
                    script_data.load(self.dir)
                self.assertIn("offer", str(ctx.exception))

    def test_format_spec_and_conversion_are_rejected(self):
        for bad in ("{name!r}สนใจไหมคะ", "{name:>5}สนใจไหมคะ", "{name.upper}สนใจไหมคะ", "{}สนใจไหมคะ"):
            with self.subTest(text=bad):
                self._edit_script(offer=bad)
                with self.assertRaises(ScriptError):
                    script_data.load(self.dir)

    def test_missing_value_at_call_time_is_rejected(self):
        flow = script_data.load()
        with self.assertRaises(ScriptError) as ctx:
            flow.text("offer")
        self.assertIn("name", str(ctx.exception))

    def test_unexpected_value_or_key_at_call_time_is_rejected(self):
        flow = script_data.load()
        with self.assertRaises(ScriptError):
            flow.text("offer", name="x", brand="y")
        with self.assertRaises(ScriptError):
            flow.text("no_such_key")

    def test_literal_braces_are_not_needed(self):
        self._edit_script(classify_prompt=['ถามว่า: "{question}"\n', 'ตอบ "{unclear}" {brand} {choices}{declined}{extra}'])
        flow = script_data.load(self.dir)
        out = flow.text("classify_prompt", brand="B", question="Q", choices="C", unclear="unclear",
                        declined="D", extra="E")
        self.assertEqual(out, 'ถามว่า: "Q"\nตอบ "unclear" B CDE')

    def test_shipped_classify_prompt_formats_with_quotes(self):
        flow = script_data.load()
        out = flow.text("classify_prompt", brand="B", question="Q", choices="C", unclear="unclear",
                        declined="D", extra="")
        self.assertIn('ตอบ "unclear" ห้ามเดา', out)
        self.assertIn('"Q"', out)

    def test_empty_text_is_rejected(self):
        self._edit_script(hold=["", ""])
        with self.assertRaises(ScriptError) as ctx:
            script_data.load(self.dir)
        self.assertIn("hold", str(ctx.exception))

    def test_wrong_value_type_is_rejected(self):
        self._edit_script(hold=5)
        with self.assertRaises(ScriptError):
            script_data.load(self.dir)
        self._edit_script(hold=["ก", 5])
        with self.assertRaises(ScriptError):
            script_data.load(self.dir)

    def test_stage_returns_options_in_file_order(self):
        flow = script_data.load()
        self.assertEqual(list(flow.stage("interest")["options"]), ["yes", "no"])
        self.assertEqual(list(flow.stage("focus")["options"]), ["fun_class", "boditrax", "weight_training"])
        self.assertIn("item_desc", flow.stage("branch"))
        self.assertNotIn("options", flow.stage("branch"))

    def test_stage_without_options_is_rejected(self):
        self._edit_stages(lambda d: d["day"].pop("options"))
        with self.assertRaises(ScriptError) as ctx:
            script_data.load(self.dir)
        self.assertIn("day", str(ctx.exception))
        self._edit_stages(lambda d: d["day"].update(options={}))
        with self.assertRaises(ScriptError):
            script_data.load(self.dir)

    def test_empty_option_description_is_rejected(self):
        self._edit_stages(lambda d: d["focus"]["options"]["boditrax"].update(desc="  "))
        with self.assertRaises(ScriptError) as ctx:
            script_data.load(self.dir)
        message = str(ctx.exception)
        self.assertIn("focus", message)
        self.assertIn("boditrax", message)

    def test_branch_item_desc_placeholders_are_checked(self):
        self._edit_stages(lambda d: d["branch"].update(item_desc="สาขา {nmae}"))
        with self.assertRaises(ScriptError) as ctx:
            script_data.load(self.dir)
        self.assertIn("nmae", str(ctx.exception))

    def test_unknown_or_missing_stage_is_rejected(self):
        self._edit_stages(lambda d: d.update(interset=d.pop("interest")))
        with self.assertRaises(ScriptError) as ctx:
            script_data.load(self.dir)
        self.assertIn("interset", str(ctx.exception))
        flow = script_data.load()
        with self.assertRaises(ScriptError):
            flow.stage("nope")

    def test_empty_hint_is_rejected(self):
        self._edit_stages(lambda d: d["day"].update(hint=""))
        with self.assertRaises(ScriptError):
            script_data.load(self.dir)

    def test_invalid_json_and_missing_file_give_thai_errors(self):
        (self.dir / "script.json").write_text("{ not json", encoding="utf-8")
        with self.assertRaises(ScriptError) as ctx:
            script_data.load(self.dir)
        self.assertIn("script.json", str(ctx.exception))
        (self.dir / "script.json").unlink()
        with self.assertRaises(ScriptError) as ctx:
            script_data.load(self.dir)
        self.assertIn("script.json", str(ctx.exception))

    def test_non_utf8_file_gives_thai_error(self):
        (self.dir / "stages.json").write_bytes("{}".encode("utf-16"))
        with self.assertRaises(ScriptError) as ctx:
            script_data.load(self.dir)
        self.assertIn("stages.json", str(ctx.exception))

    def _assert_stage_error(self, mutate, *needles):
        self._edit_stages(mutate)
        with self.assertRaises(ScriptError) as ctx:
            script_data.load(self.dir)
        message = str(ctx.exception)
        self.assertIn("stages.json", message)
        for needle in needles:
            self.assertIn(needle, message)

    def test_unknown_stage_field_is_rejected(self):
        self._assert_stage_error(lambda d: d["day"].update(hnit="x"), "day", "hnit")

    def test_unknown_option_field_is_rejected(self):
        self._assert_stage_error(lambda d: d["day"]["options"]["today"].update(spokn="x"), "day", "today", "spokn")

    def test_missing_spoken_is_rejected_for_day_and_period(self):
        self._assert_stage_error(lambda d: d["day"]["options"]["today"].pop("spoken"), "day", "today", "spoken")
        shutil.copy(script_data.FLOW_DIR / "stages.json", self.dir / "stages.json")
        self._assert_stage_error(lambda d: d["period"]["options"]["evening"].pop("spoken"), "period", "evening", "spoken")

    def test_spoken_is_rejected_where_not_used(self):
        self._assert_stage_error(lambda d: d["focus"]["options"]["boditrax"].update(spoken="x"), "focus", "boditrax", "spoken")

    def test_branch_with_options_is_rejected(self):
        self._assert_stage_error(lambda d: d["branch"].update(options={"a": {"desc": "x"}}), "branch", "options")

    def test_non_branch_with_item_desc_is_rejected(self):
        self._assert_stage_error(lambda d: d["day"].update(item_desc="{name}"), "day", "item_desc")

    def test_missing_or_extra_option_id_is_rejected(self):
        self._assert_stage_error(lambda d: d["day"]["options"].pop("tomorrow"), "day", "tomorrow")
        shutil.copy(script_data.FLOW_DIR / "stages.json", self.dir / "stages.json")
        self._assert_stage_error(
            lambda d: d["period"]["options"].update(afternoon={"desc": "x", "spoken": "y"}), "period", "afternoon")
        shutil.copy(script_data.FLOW_DIR / "stages.json", self.dir / "stages.json")
        self._assert_stage_error(lambda d: d["confirm"]["options"].pop("no"), "confirm", "no")

    def test_unclear_is_reserved_as_option_id(self):
        self._assert_stage_error(lambda d: d["focus"]["options"].update(unclear={"desc": "x"}), "focus", "unclear")

    def test_option_order_is_taken_from_the_file(self):
        def reverse(d):
            d["focus"]["options"] = dict(reversed(list(d["focus"]["options"].items())))
        self._edit_stages(reverse)
        flow = script_data.load(self.dir)
        self.assertEqual(list(flow.stage("focus")["options"]), ["weight_training", "boditrax", "fun_class"])

    def test_duplicate_json_key_is_rejected(self):
        (self.dir / "script.json").write_text('{"hold": "ก", "hold": "ข"}', encoding="utf-8")
        with self.assertRaises(ScriptError) as ctx:
            script_data.load(self.dir)
        self.assertIn("script.json", str(ctx.exception))
        self.assertIn("hold", str(ctx.exception))
        shutil.copy(script_data.FLOW_DIR / "script.json", self.dir / "script.json")
        text = (self.dir / "stages.json").read_text(encoding="utf-8")
        (self.dir / "stages.json").write_text(text.replace('"hint"', '"hint": "z", "hint"', 1), encoding="utf-8")
        with self.assertRaises(ScriptError) as ctx:
            script_data.load(self.dir)
        self.assertIn("stages.json", str(ctx.exception))
        self.assertIn("hint", str(ctx.exception))

    def test_top_level_must_be_an_object(self):
        (self.dir / "script.json").write_text("[]", encoding="utf-8")
        with self.assertRaises(ScriptError):
            script_data.load(self.dir)


if __name__ == "__main__":
    unittest.main()
