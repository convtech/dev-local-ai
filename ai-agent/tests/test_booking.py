import unittest
from datetime import date, datetime

import booking
import config

TODAY = date(2026, 11, 4)


class ThaiNumberTest(unittest.TestCase):
    def test_numbers(self):
        cases = {0: "ศูนย์", 1: "หนึ่ง", 7: "เจ็ด", 10: "สิบ", 11: "สิบเอ็ด", 20: "ยี่สิบ",
                 21: "ยี่สิบเอ็ด", 30: "สามสิบ", 31: "สามสิบเอ็ด", 45: "สี่สิบห้า"}
        for n, expected in cases.items():
            self.assertEqual(booking.thai_number(n), expected, n)

    def test_out_of_range(self):
        for bad in (-1, 100):
            with self.assertRaises(ValueError, msg=bad):
                booking.thai_number(bad)


class VisitDateTest(unittest.TestCase):
    def test_today_and_tomorrow(self):
        self.assertEqual(booking.visit_date("today", TODAY), TODAY)
        self.assertEqual(booking.visit_date("tomorrow", TODAY), date(2026, 11, 5))

    def test_tomorrow_rolls_over_month_and_year(self):
        self.assertEqual(booking.visit_date("tomorrow", date(2026, 11, 30)), date(2026, 12, 1))
        self.assertEqual(booking.visit_date("tomorrow", date(2026, 12, 31)), date(2027, 1, 1))

    def test_invalid_day(self):
        with self.assertRaises(ValueError):
            booking.visit_date("yesterday", TODAY)


class PeriodPassedTest(unittest.TestCase):
    @staticmethod
    def at(hour: int, minute: int = 0) -> datetime:
        return datetime(2026, 11, 4, hour, minute)

    def test_morning_boundary(self):
        end = config.MORNING_END_HOUR
        self.assertFalse(booking.period_passed("today", "morning", self.at(end - 1, 59)))
        self.assertTrue(booking.period_passed("today", "morning", self.at(end)))

    def test_evening_boundary(self):
        close = config.CLOSE_HOUR
        self.assertFalse(booking.period_passed("today", "evening", self.at(close - 1, 59)))
        self.assertTrue(booking.period_passed("today", "evening", self.at(close)))

    def test_evening_not_passed_when_morning_is(self):
        self.assertTrue(booking.period_passed("today", "morning", self.at(config.MORNING_END_HOUR + 2)))
        self.assertFalse(booking.period_passed("today", "evening", self.at(config.MORNING_END_HOUR + 2)))

    def test_tomorrow_never_passed(self):
        for period in booking.PERIODS:
            self.assertFalse(booking.period_passed("tomorrow", period, self.at(23, 59)), period)

    def test_invalid_period(self):
        with self.assertRaises(ValueError):
            booking.period_passed("today", "noon", self.at(9))


class SpokenTest(unittest.TestCase):
    def test_spoken_date(self):
        self.assertEqual(booking.spoken_date("today", TODAY), "วันนี้ ที่ สี่ พฤศจิกายน")
        self.assertEqual(booking.spoken_date("tomorrow", date(2026, 12, 21)), "วันพรุ่งนี้ ที่ ยี่สิบเอ็ด ธันวาคม")

    def test_confirm_text_follows_script_template(self):
        # สคริปต์: "คุณ.....สามารถยืนยันนัดวัน ___ เวลา ___ สาขา ___ นะคะ แล้วพบกันที่คลับ … ค่ะ"
        self.assertEqual(
            booking.confirm_text("คุณสมชาย", "central_northville", "tomorrow", date(2026, 11, 5), "evening"),
            "คุณสมชายสามารถยืนยันนัดวันพรุ่งนี้ ที่ ห้า พฤศจิกายน เวลาช่วงเย็น สาขา เซ็นทรัล นอร์ธวิลล์ นะคะ "
            "แล้วพบกันที่คลับ เซ็นทรัล นอร์ธวิลล์ ค่ะ",
        )

    def test_confirm_text_unknown_branch(self):
        with self.assertRaises(KeyError):
            booking.confirm_text("คุณสมชาย", "nowhere", "today", TODAY, "morning")


if __name__ == "__main__":
    unittest.main()
