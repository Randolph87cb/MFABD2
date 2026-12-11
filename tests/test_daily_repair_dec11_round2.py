"""Dropped settlement navigation and restaurant titles merged with NPC speech."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import daily_settlement as settlement
import restaurant_decor as decor
import reward_flow as flow

FIXTURES = Path(__file__).parent / "fixtures/recognition"
READING = dict(balance=17644, earned_today=20, daily_limit=20)


def load(name):
    with Image.open(FIXTURES / name) as source:
        return source.convert("RGB")


class SettlementEntryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = load("settlement-entry-still-home-dec11.png")
        cls.daily = load("settlement-top-2304x1296.png")
        cls.ad = load("home-ad-visible-menu-20261126.png")
        cls.unknown = Image.new("RGB", cls.home.size)
        cls.pages, cls.sources = {}, {}
        for image in (cls.home, cls.daily, cls.ad, cls.unknown):
            cls.pages[id(image)] = settlement.recognize_settlement_page(image)
            cls.sources[id(image)] = flow._recognize_actionable_home(image)

    def test_real_retained_failure_is_source_home_and_ad_does_not_grant_retry(self):
        self.assertEqual(self.pages[id(self.home)][0], "unknown")
        self.assertTrue(self.sources[id(self.home)][0])
        self.assertEqual(self.pages[id(self.daily)][0], "daily")
        self.assertFalse(self.sources[id(self.ad)][0])
        self.assertFalse(self.sources[id(self.unknown)][0])

    def test_settlement_open_retries_only_fresh_home_and_accepts_late_destination(self):
        # Run the real _open -> navigate_from_home handoff. Reuse readings from
        # the actual images so expensive OCR does not obscure transition tests.
        cases = (("home", self.home, True, 2), ("still-home", self.home, False, 2),
                 ("late-daily", self.daily, True, 1), ("unknown", self.unknown, False, 1),
                 ("advert", self.ad, False, 1))
        for name, fresh, expected, clicks in cases:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temporary:
                logger = settlement.RunLogger(Path(temporary))
                destination = self.pages[id(self.daily)][1]
                outcomes = [(False, self.home, {"error": "settlement title missing"}),
                            (name == "home", self.daily if name == "home" else self.home, destination)]
                with patch.object(settlement, "safe_capture_client", return_value=self.home), \
                        patch.object(settlement, "recognize_settlement_page", side_effect=lambda image: self.pages[id(image)]), \
                        patch.object(settlement, "prepare_actionable_home", return_value=(True, self.home, "home")), \
                        patch.object(flow, "safe_capture_client", return_value=fresh), \
                        patch.object(flow, "_recognize_actionable_home", side_effect=lambda image: self.sources[id(image)]), \
                        patch.object(flow, "wait_for_recognition", side_effect=outcomes), \
                        patch.object(flow, "click_ratio_logged") as click, patch.object(settlement, "_click") as other_input:
                    if expected:
                        _, details = settlement._open(1, logger)
                        self.assertIn("resources", details)
                    else:
                        with self.assertRaisesRegex(RuntimeError, "daily-settlement entry unverified"):
                            settlement._open(1, logger)
                    self.assertEqual(click.call_count, clicks)
                    self.assertTrue(all(call.kwargs["key"] == "daily_settlement_entry" for call in click.call_args_list))
                    if clicks == 2:
                        self.assertIs(click.call_args.args[1], fresh)
                    other_input.assert_not_called()
                if name != "late-daily":
                    events = [json.loads(line) for line in (Path(temporary) / "events.jsonl").read_text(encoding="utf-8").splitlines()]
                    self.assertEqual(events[-1]["action"], "navigation_retry_source")
                    self.assertEqual(events[-1]["confirmed"], fresh is self.home)


class DecorTitleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.before = load("restaurant-decor-before-title-speech-dec11.png")
        cls.merged = load("restaurant-decor-title-speech-dec11.png")
        cls.readings = [decor.recognize_decor_balance(image) for image in (cls.before, cls.merged)]

    def test_real_title_speech_is_reread_in_title_roi_with_same_numeric_reading(self):
        for reading, details in self.readings:
            self.assertEqual(reading, READING, details)
        details = self.readings[1][1]
        self.assertTrue(any("格鲁菲餐厅" in text and x > 345 for x, _, text, _ in details["texts"]))
        self.assertIn("(150, 35, 345, 95)", details["region_reads"])
        with tempfile.TemporaryDirectory() as temporary, \
                patch.object(decor, "find_game_window", return_value=1), \
                patch.object(decor, "prepare_actionable_home", return_value=(True, self.before, "home")), \
                patch.object(decor, "open_business_management", return_value=(True, "opened")), \
                patch.object(decor, "enter_restaurant", return_value=(True, "entered")), \
                patch.object(decor, "safe_capture_client", side_effect=[self.before, self.merged]), \
                patch.object(decor, "recognize_decor_balance", side_effect=self.readings), \
                patch.object(decor.time, "sleep"), \
                patch.object(decor, "return_home_from_restaurant", return_value=(True, "home")) as home, \
                patch.object(flow, "click_ratio_logged") as click:
            ok, reason = decor.run_restaurant_decor_recheck(dry_run=False, log_root=Path(temporary))
            self.assertTrue(ok, reason)
            self.assertIn("每日 20/20", reason)
            home.assert_called_once()
            click.assert_not_called()

    def test_hidden_title_controls_and_numbers_do_not_borrow_old_evidence(self):
        for box in ((150, 35, 345, 95), (150, 1210, 260, 1270), (1395, 40, 1535, 90)):
            with self.subTest(box=box):
                hidden = self.merged.copy()
                hidden.paste("black", box)
                self.assertIsNone(decor.recognize_decor_balance(hidden)[0])

    def test_title_crop_keeps_keyword_uniqueness_and_field_confidence(self):
        original = decor._ocr_engine()
        region_shape = (60, 195)
        for texts, scores, expected in ((["格鲁菲餐厅帮助"], [.91], True),
                                        (["格鲁菲餐厅"], [.89], False),
                                        (["格鲁菲餐厅", "其他餐厅"], [.99, .99], False),
                                        (["格鲁菲"], [.99], False)):
            def recognize(pixels):
                if pixels.shape[:2] == region_shape:
                    return SimpleNamespace(txts=texts, scores=scores)
                return original(pixels)
            with self.subTest(texts=texts, scores=scores), patch.object(decor, "_ocr_engine", return_value=recognize):
                reading, _ = decor.recognize_decor_balance(self.merged)
                self.assertEqual(reading is not None, expected)


if __name__ == "__main__":
    unittest.main()
