"""ใบรายการทดสอบสาขาด้วยเสียงจริง (app/branch_test_list.csv): โทรเข้า 5600 แล้วพูดค่า say ทีละแถวตามลำดับ
แต่ละสาขา 2 แถวติดกัน — ชื่อที่ AI พูด แล้วชื่อสั้นที่ลูกค้าพูดจริง"""
import csv
import unittest
from collections import Counter
from pathlib import Path

import config
import phonetic

LIST_PATH = Path(config.__file__).with_name("branch_test_list.csv")
CALLS_PER_BRANCH = 2


def load_rows() -> list[dict]:
    with LIST_PATH.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


class ShippedListTest(unittest.TestCase):
    def test_every_branch_appears_twice_in_order(self):
        rows = load_rows()
        self.assertEqual(len(rows), len(config.BRANCHES) * CALLS_PER_BRANCH)
        self.assertEqual([int(r["order"]) for r in rows], list(range(1, len(rows) + 1)))
        counts = Counter(r["branch_id"] for r in rows)
        self.assertEqual(set(counts), set(config.BRANCH_BY_ID))
        self.assertTrue(all(n == CALLS_PER_BRANCH for n in counts.values()), counts)
        for i in range(0, len(rows), CALLS_PER_BRANCH):  # สองแถวของสาขาเดียวกันต้องติดกัน
            self.assertEqual(rows[i]["branch_id"], rows[i + 1]["branch_id"], rows[i])

    def test_first_row_is_the_spoken_name(self):
        rows = load_rows()
        for first in rows[::CALLS_PER_BRANCH]:
            self.assertEqual(first["say"], config.BRANCH_BY_ID[first["branch_id"]]["name"], first["branch_id"])

    def test_short_names_are_not_shared_words(self):
        rows = load_rows()
        shared = {w for g in config.BRANCH_AMBIGUOUS for w in g["words"]}
        for short in rows[1::CALLS_PER_BRANCH]:
            bid, say = short["branch_id"], short["say"]
            self.assertNotIn(say, shared, bid)
            self.assertEqual(phonetic.pick_branch(say, bid, config.BRANCHES), bid, f"{bid}: {say}")
            alts = phonetic.ambiguous_alternatives(say, bid, config.BRANCH_AMBIGUOUS, config.BRANCH_BY_ID)
            self.assertFalse(alts, f"{bid}: {say} ยังกำกวมกับ {alts}")


if __name__ == "__main__":
    unittest.main()
