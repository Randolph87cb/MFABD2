import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import season_quick as q
from daily_settlement import recognize_business_reward
from season_activity import recognize_season_navigation

FIXTURES = Path(__file__).parent / "fixtures/recognition"


class SeasonQuickTests(unittest.TestCase):
    def test_visible_quick_label_is_independent_of_lock_and_qualification(self):
        # Combine existing UI regions to vary the lock, button and claimed
        # rewards independently without changing the stage or the 5/5 AP.
        with Image.open(FIXTURES / "season-quick-eligible-2304x1296.png") as source, \
                Image.open(FIXTURES / "season-quick-exhausted-2304x1296.png") as exhausted, \
                Image.open(FIXTURES / "season-quick-uncleared-2304x1296.png") as uncleared:
            frame = source.convert("RGB")
            button = (1130, 1150, 1570, 1230)
            lock = (2008, 199, 2037, 232)
            rewards = (2000, 335, 2115, 695)
            frame.paste(exhausted.crop(button), button)
            self.assertEqual(q._quick_button_state(frame), "disabled")
            entries = q._entries(frame)
            with patch.object(q, "_entries", return_value=entries):
                self.assertEqual(q.recognize_quick(frame)[0], "unknown")
                frame.paste(uncleared.crop(lock), lock)
                self.assertEqual(q.recognize_quick(frame)[0], "unknown")  # lock vs three checks
                frame.paste(uncleared.crop(rewards), rewards)
                state, details = q.recognize_quick(frame)
                self.assertEqual((state, details["stage"], details["ap"]), ("locked", 5, 5))
                self.assertFalse(details["cleared"])
                frame.paste(source.crop(button), button)
                self.assertEqual(q.recognize_quick(frame)[0], "unknown")  # lock vs enabled
                frame.paste(exhausted.crop(button), button)
                frame.paste("black", lock)
                self.assertEqual(q.recognize_quick(frame)[0], "unknown")  # dim alone

    def test_stale_locked_stage_is_not_the_destination(self):
        def wait(hwnd, *, recognize, **kwargs):
            self.assertFalse(recognize("previous")[0])
            ok, details = recognize("target")
            return ok, "target", details

        with patch.object(q, "_wait_for_season_recognition", side_effect=wait), \
                patch.object(q, "recognize_quick", side_effect=[("locked", {"stage": 1}),
                                                              ("locked", {"stage": 5})]):
            frame, reading = q._wait(1, None, "season-five-1", {"eligible", "locked"})
        self.assertEqual((frame, reading["stage"]), ("target", 5))

    def test_highlighted_one_requires_five_and_lock_independently(self):
        with Image.open(FIXTURES / "season-locked-1.png") as source:
            frame = source.convert("RGB")
        self.assertEqual(q.stage_five_point(frame), (326, 654))
        self.assertTrue(q._repeat_locked(frame))
        frame.paste("black", (2008, 199, 2037, 232))
        self.assertFalse(q._repeat_locked(frame))
        frame.paste("black", (295, 615, 375, 700))
        with self.assertRaises(RuntimeError):
            q.stage_five_point(frame)

    def test_currency_reread_does_not_select_between_conflicting_values(self):
        with Image.open(FIXTURES / "season-quick-eligible-2304x1296.png") as frame:
            self.assertEqual(q._event_currency(frame, []).group(), "100")
            entries = [(1990, 63, "0", .99), (2008, 63, "100", .99)]
            self.assertIsNone(q._event_currency(frame, entries))
        with Image.open(FIXTURES / "season-quick-exhausted-2304x1296.png") as frame:
            self.assertEqual(q._event_currency(frame, []).group(), "1,100")

    def test_native_qualification_free_toggle_cost_exhausted_reward_and_adjacent(self):
        for name, state, ap, count, free in (("eligible", "eligible", 5, None, None),
                                            ("dialog-off", "dialog", 5, 1, False),
                                            ("dialog-on", "dialog", 5, 1, True),
                                            ("dialog-max", "dialog", 5, 5, True),
                                            ("exhausted", "eligible", 0, None, None)):
            with self.subTest(name=name):
                image = Image.open(FIXTURES / f"season-quick-{name}-2304x1296.png").convert("RGB")
                actual, details = q.recognize_quick(image)
                self.assertEqual(actual, state, details)
                self.assertEqual(details["ap"], ap)
                if state == "dialog":
                    self.assertEqual((details["count"], details["cost"], details["free_only"]), (count, count, free))
                    if name == "dialog-max":
                        q.verify_source(details, details)
                    if not free:
                        with self.assertRaises(RuntimeError):q.verify_source(details, details)
                else:
                    self.assertEqual(recognize_season_navigation(image)[0], "normal_selection")
        image = Image.open(FIXTURES / "season-quick-uncleared-2304x1296.png").convert("RGB")
        self.assertEqual(q.recognize_quick(image)[0], "locked")
        self.assertEqual(q.stage_five_point(Image.open(FIXTURES / "season-normal-list-top-2304x1296.png").convert("RGB")), (326, 654))
        self.assertEqual(q.stage_five_point(Image.open(FIXTURES / "season-normal-list-exhausted-2304x1296.png").convert("RGB")), (326, 654))
        with self.assertRaises(RuntimeError):q.stage_five_point(image)
        image = Image.open(FIXTURES / "season-quick-reward-2304x1296.png").convert("RGB")
        self.assertTrue(recognize_business_reward(image)[0])
        self.assertEqual(q.recognize_quick(image)[0], "unknown")

    def test_wrong_currency_partial_cost_and_inconsistent_or_paid_source_rejected(self):
        image = Image.open(FIXTURES / "season-quick-dialog-max-2304x1296.png").convert("RGB")
        image.paste((0, 160, 220), (1257, 961, 1276, 990))
        self.assertEqual(q.recognize_quick(image)[0], "unknown")
        source = dict(ap=5, currency=100, count=5, cost=5, free_only=True)
        for change in ({"cost": 6}, {"ap": 6}, {"free_only": False}, {"count": 4}):
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                q.verify_source({**source, **change}, {**source, **change})
        with self.assertRaises(RuntimeError):q.verify_source(source, {**source, "currency": 101})

    def test_pending_and_completed_records_never_send_another_input(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch.object(q, "STATE_ROOT", root / "state"), patch.object(q, "_load", return_value={"status": "completed"}), \
                    patch.object(q, "find_game_window") as window, patch.object(q, "_click") as click:
                self.assertTrue(q.run_season_quick(dry_run=False, log_root=root / "same-day")[0])
                window.assert_not_called(); click.assert_not_called()
            path = root / "state/2026-12-03.json"; path.parent.mkdir()
            path.write_text(json.dumps(dict(version=1, game_day="2026-12-03", stage=5, status="action_pending")), encoding="utf-8")
            with patch.object(q, "STATE_ROOT", root / "state"), patch.object(q, "game_day_key", return_value="2026-12-03"), patch.object(q, "_click") as click:
                ok, reason = q.run_season_quick(dry_run=False, log_root=root / "pending")
                self.assertFalse(ok); self.assertIn("pending", reason); click.assert_not_called()

    def test_runner_one_dispatch_and_failed_reward_or_delta_never_replays(self):
        image = Image.new("RGB", (2304, 1296))
        for failure in (None, "reward", "delta", "home", "day", "reserve"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                initial = dict(ap=5, currency=100, stage=5, state="eligible")
                options = dict(ap=5, currency=100, count=1, cost=1, free_only=True, state="dialog")
                maximum = {**options, "count": 5, "cost": 5}
                after = dict(ap=0, currency=1101 if failure == "delta" else 1100, stage=5, state="eligible")
                if failure == "reserve":
                    reserved = root / "state/2026-12-04.json";reserved.parent.mkdir();reserved.write_text("{}", encoding="utf-8")
                days = ["2026-12-04", "2026-12-04", "2026-12-05"] if failure == "day" else None
                with patch.object(q, "STATE_ROOT", root / "state"), patch.object(q, "_load", return_value=None), \
                        patch.object(q, "game_day_key", side_effect=days, return_value="2026-12-04"), \
                        patch.object(q, "find_game_window", return_value=1), patch.object(q, "prepare_actionable_home", return_value=(True, image, "home")), \
                        patch.object(q, "recognize_season_home", side_effect=[(True, {"balances": (1, 2, 3)}), (True, {"balances": (1, 2, 4 if failure == "home" else 3)})]), \
                        patch.object(q, "_navigate_normal_five", return_value=(image, initial)), \
                        patch.object(q, "_wait", side_effect=[(image, options), (image, maximum), (image, maximum), (image, after), (image, after)]), \
                        patch.object(q, "_wait_for_season_recognition", return_value=(failure != "reward", image, {"kinds": 1})), \
                        patch.object(q, "_crop_text", return_value=re.fullmatch(r"1,000", "1,000")), \
                        patch.object(q, "return_from_season", return_value=(True, "home")), patch.object(q, "safe_capture_client", return_value=image), \
                        patch.object(q, "_click") as click:
                    ok, reason = q.run_season_quick(dry_run=False, log_root=root / "run")
                    self.assertEqual(ok, failure is None, reason)
                    self.assertEqual([c.args[3] for c in click.call_args_list].count("season_quick_once"), 0 if failure in {"day", "reserve"} else 1)
                    if failure != "reserve":
                        record = json.loads((root / "state/2026-12-04.json").read_text(encoding="utf-8"))
                        self.assertEqual(record["status"], "action_pending" if failure else "completed")
                if failure not in {None, "reserve"}:
                    with patch.object(q, "STATE_ROOT", root / "state"), \
                            patch.object(q, "game_day_key", return_value="2026-12-04"), \
                            patch.object(q, "find_game_window") as window, patch.object(q, "_click") as click:
                        self.assertFalse(q.run_season_quick(dry_run=False, log_root=root / "retry")[0])
                    window.assert_not_called()
                    click.assert_not_called()

    def test_explicit_locked_skips_and_scroll_unknown_prevents_stage_input(self):
        image = Image.new("RGB", (2304, 1296))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch.object(q, "STATE_ROOT", root / "state"), patch.object(q, "find_game_window", return_value=1), \
                    patch.object(q, "prepare_actionable_home", return_value=(True, image, "home")), \
                    patch.object(q, "recognize_season_home", return_value=(True, {"balances": (1, 2, 3)})), \
                    patch.object(q, "_navigate_normal_five", return_value=(image, {"state": "locked", "ap": 5, "stage": 5})), \
                    patch.object(q, "return_from_season", return_value=(True, "home")) as back, patch.object(q, "_click") as click:
                ok, reason = q.run_season_quick(dry_run=False, log_root=root / "locked")
                self.assertTrue(ok);self.assertTrue(reason.startswith("skipped:"));back.assert_called_once();click.assert_not_called()
                self.assertFalse((root / "state").exists())
            with patch.object(q, "_enter_season", return_value=(image, {})), patch.object(q, "_menu_target", return_value=(813, 1150)), \
                    patch.object(q, "_wait_for_season_recognition", side_effect=[(True, image, {}), (False, image, {})]), patch.object(q, "swipe_ratio_logged"), \
                    patch.object(q, "safe_capture_client", return_value=image), patch.object(q, "recognize_season_navigation", return_value=("unknown", {})), \
                    patch.object(q, "_click") as click:
                with self.assertRaisesRegex(RuntimeError, "after scroll"):
                    q._navigate_normal_five(1, image, {"balances": (1, 2, 3)}, q.RunLogger(root / "source"))
                self.assertEqual([c.args[3] for c in click.call_args_list], ["season_quick_normal"])


if __name__ == "__main__":unittest.main()
