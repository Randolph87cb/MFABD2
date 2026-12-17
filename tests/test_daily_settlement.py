from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image, ImageEnhance

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import daily_settlement as s


FIXTURES = Path(__file__).parent / "fixtures/recognition"


def frame(name):
    return Image.open(FIXTURES / f"settlement-{name}-2304x1296.png").convert("RGB")


class RecognitionTests(unittest.TestCase):
    def test_upright_counters_survive_full_page_and_isolated_reread_without_reset(self):
        with Image.open(FIXTURES / "settlement-upright-counters.png") as image, \
                patch.object(s, "safe_capture_client", return_value=image), \
                patch.object(s, "prepare_actionable_home", side_effect=AssertionError("already on settlement")), \
                patch.object(s, "_click") as click:
            _, details = s._open(1, None)
            click.assert_not_called()
            self.assertEqual(details["resources"], ("1,243,933", "0/90", "0/120"))
            self.assertIsNotNone(s._one(details["texts"], "0/90", (1680, 35, 1810, 90)))
            # A missing or merged field must be read from the original pixels,
            # never repaired by reversing the misclassified text.
            original = s._entries
            merged = [entry for entry in details["texts"] if not (1680 <= entry[0] <= 1810 and entry[1] < 90)]
            with patch.object(s, "_entries", side_effect=lambda frame:
                              merged if frame.size == image.size else original(frame)):
                state, reread = s.recognize_settlement_page(image)
                self.assertEqual(state, "daily")
                self.assertEqual(reread["resources"], details["resources"])
                covered = image.copy()
                covered.paste("black", (1665, 35, 1840, 90))
                state, rejected = s.recognize_settlement_page(covered)
                self.assertEqual(state, "unknown")
                self.assertEqual(rejected["missing_fields"], ["rice"])

    def test_business_first_allows_stable_restaurant_link_only(self):
        with Image.open(FIXTURES / "settlement-business-first.png") as image:
            state, details = s.recognize_settlement_page(image)
            self.assertEqual(state, "daily")
            self.assertEqual(details["resources"], ("1,243,933", "0/90", "0/120"))
            self.assertEqual(s.read_business_item(image, "restaurant_income", details)["title_y"], 160)

            def wait(hwnd, logger, label, recognize):
                if label == "settlement-restaurant":
                    return image, {}
                self.assertEqual(label, "restaurant-link")
                incomplete = {**details, "texts": [entry for entry in details["texts"]
                                                    if "渔笼" not in entry[2]]}
                changed = {**details, "resources": ("1,243,932", "0/90", "0/120")}
                with patch.object(s, "recognize_settlement_page", side_effect=[
                        ("daily", sample) for sample in (incomplete, details, changed, details, details)]):
                    for _ in range(4):
                        self.assertFalse(recognize(image)[0])
                    ok, fresh = recognize(image)
                    self.assertTrue(ok)
                    return image, fresh

            with tempfile.TemporaryDirectory() as folder, patch.object(s, "find_game_window", return_value=1), \
                    patch.object(s, "_open", return_value=(image, details)), \
                    patch.object(s, "_wait", side_effect=wait), patch.object(s, "_click") as click:
                ok, reason = s.enter_settlement_restaurant(dry_run=False, log_root=Path(folder))
                self.assertTrue(ok, reason)
                click.assert_called_once()
                self.assertEqual(click.call_args.args[2:4], ((666, 160), "settlement_restaurant_arrow"))

    def test_rice_digits_are_read_apart_from_icon_on_live_retry(self):
        with Image.open(FIXTURES / "settlement-upright-counters.png") as image:
            state, details = s.recognize_settlement_page(image)
            self.assertEqual(state, "daily", details.get("error"))
            self.assertEqual(details["resources"], ("1,243,933", "0/90", "0/120"))
            self.assertEqual(s.read_business_item(image, "restaurant_income", details)["seconds"], 3286)
            self.assertEqual(s.read_business_item(image, "fishing_basket", details)["seconds"], 3286)
            with patch.object(s, "safe_capture_client", return_value=image), patch.object(s, "_click") as click:
                s._open(1, MagicMock(), for_restaurant=True)
                click.assert_not_called()

    def test_changed_caps_allow_navigation_and_restaurant_lookup_after_crop_reread(self):
        image = frame("variable-caps")
        state, details = s.recognize_settlement_page(image)
        self.assertEqual(state, "daily", details.get("error"))
        self.assertEqual(details["resources"], ("1,241,713", "180/90", "120/120"))
        self.assertEqual(s.read_business_item(image, "restaurant_income", details)["seconds"], 86400)

        # A merged header must be read from the full printed fields, including
        # the leading digit of a three-digit torch balance.
        merged = [entry for entry in details["texts"] if not (1650 < entry[0] < 1980 and entry[1] < 90)]
        merged.append((1790, 58, "180/90120/120", .999))
        original = s._entries
        with patch.object(s, "_entries", side_effect=lambda im: merged if im.size == image.size else original(im)):
            found, reread = s._page("daily")(image)
        self.assertTrue(found, reread.get("error"))
        self.assertEqual(reread["resources"], details["resources"])

    def test_resource_counter_still_requires_one_complete_confident_fraction(self):
        image = Image.new("RGB", (160, 55))
        box = (0, 0, 160, 55)
        reading = s._field(image, [(80, 25, "72/100", .95)], s.RESOURCE_COUNTER, box)
        self.assertEqual(reading.group(), "72/100")
        for text, score in (("72/100", .949), ("领取72/100", .99), ("72/", .99),
                            ("72/0", .99), ("72/010", .99), ("72/100/2", .99)):
            entries = [(80, 25, text, score)]
            with self.subTest(text=text), patch.object(s, "_entries", return_value=entries):
                self.assertIsNone(s._field(image, entries, s.RESOURCE_COUNTER, box))

    def test_native_rows_rewards_and_row_disappearance(self):
        for name, item, status in (
            ("top", "restaurant_income", "ready"),
            ("top", "regular_customers", "ready"),
            ("top", "fishing_basket", "ready"),
            ("income-empty", "restaurant_income", "empty"),
            ("customers-absent", "regular_customers", "absent"),
            ("after", "fishing_basket", "empty"),
            ("shifted", "fishing_basket", "ready"),
        ):
            with self.subTest(name=name, item=item):
                image = frame(name)
                state, details = s.recognize_settlement_page(image)
                self.assertEqual(state, "daily", details.get("error"))
                reading = s.read_business_item(image, item, details)
                self.assertEqual(reading["status"], status)
                if name == "shifted":
                    self.assertLess(reading["point"][1], 1000)  # Removed customer row moved the target.
        for name in ("income-reward", "customers-reward", "basket-reward"):
            self.assertTrue(s.recognize_business_reward(frame(name))[0])
            self.assertEqual(s.recognize_settlement_page(frame(name))[0], "unknown")

    def test_obstruction_dimmed_page_and_changed_fee_art_never_authorize_claim(self):
        self.assertEqual(s.recognize_settlement_page(frame("tooltip"))[0], "unknown")
        self.assertEqual(s.recognize_settlement_page(frame("challenge"))[0], "challenge")
        self.assertEqual(s.recognize_settlement_page(ImageEnhance.Brightness(frame("top")).enhance(.35))[0], "unknown")
        image = frame("top")
        _, details = s.recognize_settlement_page(image)
        # Future resource charge drawn over the hand must invalidate its template.
        image.paste((30, 150, 220), (2080, 724, 2155, 766))
        with self.assertRaisesRegex(ValueError, "cost unknown"):
            s.read_business_item(image, "restaurant_income", details)
        # Missing title cannot be treated as claimed unless two adjacent rows prove it.
        details["texts"] = [e for e in details["texts"] if not ("格鲁菲餐厅" in e[2])]
        with self.assertRaisesRegex(ValueError, "missing"):
            s.read_business_item(frame("top"), "regular_customers", details)


class JournalTests(unittest.TestCase):
    def test_restaurant_navigation_recovery_requires_fresh_same_row(self):
        image = Image.new("RGB", (2304, 1296))
        resources = ("1,237,463", "0/180", "0/60")
        for state, fresh_resources, row_y, expected in (("daily", resources, 735, True),
                                                        ("unknown", resources, 735, False),
                                                        ("daily", ("1", "0/180", "0/60"), 735, False),
                                                        ("daily", resources, 879, False)):
            with self.subTest(state=state, row_y=row_y), tempfile.TemporaryDirectory() as temporary, \
                    patch.object(s, "find_game_window", return_value=1), \
                    patch.object(s, "_open", return_value=(image, {"resources": resources, "texts": []})), \
                    patch.object(s, "_restaurant_link", side_effect=[
                        (image, {"resources": resources}, 735), (image, {"resources": fresh_resources}, row_y)]), \
                    patch.object(s, "_click") as click, \
                    patch.object(s, "_wait", side_effect=[RuntimeError("dropped navigation"), (image, {})]), \
                    patch.object(s, "safe_capture_client", return_value=image), \
                    patch.object(s, "recognize_settlement_page", return_value=(state, {"resources": fresh_resources, "texts": []})):
                ok, _ = s.enter_settlement_restaurant(dry_run=False, log_root=Path(temporary))
                self.assertEqual(ok, expected)
                self.assertEqual(click.call_count, 2 if expected else 1)

    def setUp(self):
        self.image = Image.new("RGB", (2304, 1296), "white")
        self.resources = ("1,235,513", "180/180", "60/60")
        self.before = {"status": "ready", "point": (2117, 764), "seconds": 43200}

    def claim(self, root, *, reward_failure=False, changed_resources=False, reset=True):
        path = root / "restaurant_income.json"
        before = (self.image, {"resources": self.resources}, self.before, str(root / "before.png"))
        post = (self.image, {"resources": self.resources if not changed_resources else ("1", "180/180", "60/60")},
                {**self.before, "seconds": 60 if reset else 43200}, str(root / "post.png"))
        def wait(*args):
            if reward_failure:
                raise RuntimeError("no reward after input")
            return self.image, {"kinds": 3}
        with patch.object(s, "_sample", side_effect=[before, before, post, post]), \
                patch.object(s, "_wait", side_effect=wait), \
                patch.object(s, "_click") as click, \
                patch.object(s, "game_day_key", return_value="2026-12-04"):
            if reward_failure or changed_resources or not reset:
                with self.assertRaises(RuntimeError):
                    s._claim_item(1, s.RunLogger(root), "restaurant_income", path, "2026-12-04")
            else:
                self.assertTrue(s._claim_item(1, s.RunLogger(root), "restaurant_income", path, "2026-12-04"))
            record = json.loads(path.read_text(encoding="utf-8"))
            keys = [call.args[3] for call in click.call_args_list]
            self.assertEqual(keys.count("single_restaurant_income"), 1)
            return record, keys

    def test_success_journals_and_failed_or_ambiguous_results_stay_pending(self):
        for options in ({}, {"reward_failure": True}, {"changed_resources": True}, {"reset": False}):
            with self.subTest(options=options), tempfile.TemporaryDirectory() as temporary:
                record, keys = self.claim(Path(temporary), **options)
                self.assertEqual(record["status"], "action_pending" if options else "completed")
                self.assertEqual(len(keys), 1 if options.get("reward_failure") else 2)

    def test_pending_input_and_corrupt_completed_record_cannot_replay(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            record, _ = self.claim(root, reward_failure=True)
            with patch.object(s, "STATE_ROOT", root), patch.object(s, "game_day_key", return_value="2026-12-04"), \
                    patch.object(s, "_load_record", return_value=record), \
                    patch.object(s, "find_game_window", return_value=1), \
                    patch.object(s, "safe_capture_client", return_value=self.image), \
                    patch.object(s, "_open") as opening, patch.object(s, "_click") as click:
                ok, reason = s.run_settlement_business(dry_run=False, log_root=root / "retry")
                self.assertFalse(ok)
                self.assertIn("pending", reason)
                opening.assert_not_called()
                click.assert_not_called()
            record.update(status="completed", reward="missing.png", post=["a.png", "b.png"])
            path = root / "corrupt.json"
            path.write_text(json.dumps(record), encoding="utf-8")
            with self.assertRaisesRegex(s.ReceiptBlocked, "evidence missing"):
                s._load_record(path, "2026-12-04", "restaurant_income")

    def test_same_day_completed_has_no_input_and_dry_run_writes_no_record(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch.object(s, "STATE_ROOT", root / "state"), \
                    patch.object(s, "_load_record", return_value={"status": "completed"}), \
                    patch.object(s, "find_game_window", return_value=1), \
                    patch.object(s, "safe_capture_client", return_value=self.image), \
                    patch.object(s, "_recognize_actionable_home", return_value=(True, {})), \
                    patch.object(s, "_open") as opening, patch.object(s, "_click") as click:
                ok, reason = s.run_settlement_business(dry_run=False, log_root=root / "retry")
                self.assertTrue(ok)
                self.assertTrue(reason.startswith("skipped:"))
                opening.assert_not_called()
                click.assert_not_called()
                events = [json.loads(line) for line in (root / "retry/events.jsonl").read_text(encoding="utf-8").splitlines()]
                self.assertEqual(events[-1]["result"], "skipped")
                self.assertEqual(events[-1]["reason"], reason)
            with patch.object(s, "STATE_ROOT", root / "state"), patch.object(s, "find_game_window", return_value=1), \
                    patch.object(s, "_open"), patch.object(s, "_claim_item") as claim:
                self.assertTrue(s.run_settlement_business(dry_run=True, log_root=root / "dry")[0])
                claim.assert_not_called()
                self.assertFalse((root / "state").exists())

    def test_empty_and_absent_have_no_reward_input_or_record(self):
        for row in ({"status": "empty"}, {"status": "absent"}):
            with self.subTest(row=row), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                sample = (self.image, {"resources": self.resources}, row, str(root / "source.png"))
                with patch.object(s, "_sample", return_value=sample), patch.object(s, "_click") as click:
                    self.assertFalse(s._claim_item(1, s.RunLogger(root), "regular_customers", root / "x.json", "2026-12-04"))
                    click.assert_not_called()
                    self.assertFalse((root / "x.json").exists())

    def test_existing_reservation_blocks_another_input(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.claim(root, reward_failure=True)
            before = (self.image, {"resources": self.resources}, self.before, str(root / "before.png"))
            with patch.object(s, "_sample", return_value=before), patch.object(s, "_click") as click, \
                    patch.object(s, "game_day_key", return_value="2026-12-04"):
                with self.assertRaises(FileExistsError):
                    s._claim_item(1, s.RunLogger(root), "restaurant_income", root / "restaurant_income.json", "2026-12-04")
                click.assert_not_called()

    def test_previous_day_pending_is_preserved_and_completed_dry_run_never_returns(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            prior = root / "state/2026-12-03/restaurant_income.json"
            prior.parent.mkdir(parents=True)
            prior.write_text(json.dumps({"status": "action_pending"}), encoding="utf-8")
            with patch.object(s, "STATE_ROOT", root / "state"), \
                    patch.object(s, "game_day_key", return_value="2026-12-04"), \
                    patch.object(s, "find_game_window", return_value=1), \
                    patch.object(s, "_open") as opening:
                ok, reason = s.run_settlement_business(dry_run=True, log_root=root / "retry")
                self.assertTrue(ok, reason)
                opening.assert_called_once()
                self.assertEqual(json.loads(prior.read_text(encoding="utf-8"))["status"], "action_pending")
            with patch.object(s, "STATE_ROOT", root / "unused"), \
                    patch.object(s, "_load_record", return_value={"status": "completed"}), \
                    patch.object(s, "find_game_window", return_value=1), \
                    patch.object(s, "safe_capture_client") as capture, \
                    patch.object(s, "return_from_settlement") as back:
                self.assertTrue(s.run_settlement_business(dry_run=True, log_root=root / "dry")[0])
                back.assert_not_called()
                capture.assert_not_called()

    def test_settlement_recovery_precedes_old_loading_and_overlay_heuristics(self):
        import daily_automation as daily
        with tempfile.TemporaryDirectory() as temporary, \
                patch("open_game.find_game_window", return_value=1), \
                patch.object(daily, "safe_capture_client", return_value=self.image), \
                patch.object(daily, "classify_state", return_value=("restaurant_loading", {})), \
                patch.object(daily, "recognize_settlement_page", return_value=("daily", {})), \
                patch.object(daily, "return_from_settlement", return_value=(True, "home")) as back:
            self.assertEqual(daily.ensure_home(timeout=1, log_root=Path(temporary)), (True, "home"))
            back.assert_called_once()


if __name__ == "__main__":
    unittest.main()
