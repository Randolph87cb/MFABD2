"""Native uncertain home number, full restaurant, and retained transaction gates."""
import json
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import chapter_probe as probe
import daily_settlement as settlement
import restaurant_decor as decor
import season_activity as season
import settlement_batch as batch

FIXTURES = Path(__file__).parent / "fixtures/recognition"
READING = dict(balance=17644, earned_today=0, daily_limit=20)


def load(name):
    with Image.open(FIXTURES / name) as source:
        return source.convert("RGB")


class HomeBalanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.image = load("probe-home-low-confidence-dec12.png")
        cls.entries = probe.chapter._entries(cls.image)

    def test_real_low_confidence_number_is_reread_for_probe_and_shared_home(self):
        value = next(row for row in self.entries if row[2] == "1,240,873")
        self.assertLess(value[3], .95)
        self.assertGreater(value[3], .90)
        # The original full-frame field fails the unchanged numeric gate.
        self.assertIsNone(probe.chapter._one(self.entries, season.HOME_BALANCE_PATTERN,
                                            season.HOME_BALANCE_BOXES[2]))
        found, details = probe.recognize_probe_home(self.image)
        self.assertTrue(found, details)
        self.assertEqual(details["balance"], 1240873)
        found, details = season.recognize_season_home(self.image)
        self.assertTrue(found, details)
        self.assertEqual(details["balances"], (193316, 125195769, 1240873))

    def test_physical_obstruction_and_nonhome_never_inherit_the_number(self):
        covered = self.image.copy()
        covered.paste("black", (1620, 40, 1780, 100))
        self.assertFalse(probe.recognize_probe_home(covered)[0])
        self.assertFalse(season.recognize_season_home(covered)[0])
        for name in ("home-ad-visible-menu-20261126.png", "chapter-probe-talent-1.png"):
            self.assertFalse(probe.recognize_probe_home(load(name))[0], name)


class FullRestaurantTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.images = [load(f"restaurant-decor-full-dec12-{i}.png") for i in (1, 2)]
        cls.readings = [decor.recognize_decor_balance(image) for image in cls.images]

    def test_full_controls_and_daily_zero_are_readonly_identity(self):
        for reading, details in self.readings:
            self.assertEqual(reading, READING, details)
            self.assertTrue(any(text == "已满" for _, _, text, _ in details["texts"]))
        # Hide the actual full control. A known balance/title cannot replace it.
        for box in ((1880, 1150, 2150, 1230), (1380, 90, 1510, 130), (1395, 40, 1535, 90)):
            covered = self.images[0].copy()
            covered.paste("black", box)
            self.assertIsNone(decor.recognize_decor_balance(covered)[0], box)

    def test_real_entry_handoff_then_two_consistent_reads_returns_without_claim(self):
        first, second = self.images
        def destination(hwnd, logger, label, recognize):
            found, details = recognize(first)
            self.assertTrue(found, details)
            self.assertEqual(details["reading"], READING)
            self.assertEqual(details["state"], "restaurant_home")
            return first, details

        with tempfile.TemporaryDirectory() as temporary, ExitStack() as stack:
            stack.enter_context(patch.object(decor, "find_game_window", return_value=1))
            stack.enter_context(patch.object(settlement, "find_game_window", return_value=1))
            stack.enter_context(patch.object(decor, "prepare_actionable_home", return_value=(True, first, "home")))
            stack.enter_context(patch.object(decor, "open_business_management", return_value=(True, "daily")))
            stack.enter_context(patch.object(settlement, "_open", return_value=(first, {"resources": ("1", "0/180", "0/60")})))
            stack.enter_context(patch.object(settlement, "read_business_item", return_value={"title_y": 736}))
            stack.enter_context(patch.object(settlement, "_wait", side_effect=destination))
            stack.enter_context(patch.object(decor, "recognize_decor_balance", side_effect=lambda image:
                                            self.readings[0 if image is first else 1]))
            stack.enter_context(patch.object(decor, "safe_capture_client", side_effect=[first, second]))
            stack.enter_context(patch.object(decor.time, "sleep"))
            home = stack.enter_context(patch.object(decor, "return_home_from_restaurant", return_value=(True, "home")))
            click = stack.enter_context(patch.object(settlement, "_click"))
            ok, reason = decor.run_restaurant_decor_recheck(dry_run=False, log_root=Path(temporary))
            self.assertTrue(ok, reason)
            self.assertIn("每日 0/20", reason)
            home.assert_called_once()
            self.assertEqual([call.args[3] for call in click.call_args_list], ["settlement_restaurant_arrow"])
            self.assertFalse(list(Path(temporary).rglob("*.json")))

    def test_late_target_is_accepted_without_second_navigation_and_rejections_are_logged(self):
        first = self.images[0]
        for late in (True, False):
            reading = self.readings[0] if late else (None, {"error": "unverified daily counter"})
            with self.subTest(late=late), tempfile.TemporaryDirectory() as temporary, \
                    patch.object(settlement, "find_game_window", return_value=1), \
                    patch.object(settlement, "_open", return_value=(first, {"resources": ("1", "0/180", "0/60")})), \
                    patch.object(settlement, "read_business_item", return_value={"title_y": 736}), \
                    patch.object(settlement, "safe_capture_client", return_value=first), \
                    patch.object(decor, "recognize_decor_balance", return_value=reading), \
                    patch.object(settlement, "recognize_settlement_page", return_value=("unknown", {})), \
                    patch.object(settlement, "_click") as click:
                def wait(hwnd, logger, label, recognize):
                    _, details = recognize(first)
                    self.assertIn("state" if late else "error", details)
                    raise RuntimeError("timeout")
                with patch.object(settlement, "_wait", side_effect=wait):
                    ok, reason = settlement.enter_settlement_restaurant(dry_run=False, log_root=Path(temporary))
                self.assertEqual(ok, late, reason)
                click.assert_called_once()
                events = [json.loads(line) for line in (Path(temporary) / "events.jsonl").read_text(encoding="utf-8").splitlines()]
                event = next(e for e in events if e["action"] == "restaurant_retry_destination")
                self.assertEqual(event["found"], late)
                if not late:
                    self.assertEqual(event["details"]["error"], "unverified daily counter")


class HistoricalGateTests(unittest.TestCase):
    def test_same_day_component_waits_for_accounting_even_before_reward_is_recorded(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            day = "2026-12-11"
            path = root / day / "batch.json"
            path.parent.mkdir()
            path.write_text(json.dumps(dict(version=1, item="batch", game_day=day,
                                            status="action_pending", mode="zero_price_claims")), encoding="utf-8")
            with patch.object(settlement, "STATE_ROOT", root), patch.object(settlement, "game_day_key", return_value=day):
                with self.assertRaisesRegex(RuntimeError, "read-only accounting required, never replay") as error:
                    settlement.batch_covers("free_gacha")
            self.assertIn("absent_from_journal=['reward', 'post_business', 'post', 'home']", str(error.exception))

    def test_old_batch_still_blocks_all_owners_with_traceable_journal_and_no_input(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "state/2026-12-11/batch.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(dict(version=1, item="batch", game_day="2026-12-11",
                                            mode="zero_price_claims", reward="reward.png", reward_kinds=12,
                                            status="action_pending", reserved_at="2026-12-11T08:36:33+08:00")), encoding="utf-8")
            original = path.read_bytes()
            with patch.object(settlement, "STATE_ROOT", root / "state"), \
                    patch.object(batch, "STATE_ROOT", root / "state"), \
                    patch.object(settlement, "game_day_key", return_value="2026-12-12"), \
                    patch.object(batch, "game_day_key", return_value="2026-12-12"), \
                    patch.object(batch, "find_game_window") as window, \
                    patch.object(batch, "_click") as click:
                ok, reason = batch.run_settlement_batch(dry_run=False, log_root=root / "logs")
                self.assertFalse(ok)
                self.assertIn("cross-day batch accounting unavailable", reason)
                self.assertIn("reward_kinds=12; absent_from_journal=['post_business', 'post', 'home']", reason)
                self.assertIn("day=2026-12-11", reason)
                for item in ("hunting_ground", "free_gacha", "restaurant_income", "plaza_prayer"):
                    with self.assertRaisesRegex(RuntimeError, "never replay") as error:
                        settlement.batch_covers(item)
                    self.assertEqual(str(error.exception), reason)
                    self.assertIn(str(path), str(error.exception))
                    self.assertIn("current_day=2026-12-12", str(error.exception))
                window.assert_not_called()
                click.assert_not_called()
            self.assertEqual(path.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
