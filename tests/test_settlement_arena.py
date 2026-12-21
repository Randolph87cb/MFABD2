import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import settlement_arena as a
import daily_automation as daily
from daily_settlement import recognize_settlement_page

FIXTURES = Path(__file__).parent / "fixtures/recognition"


class ArenaTests(unittest.TestCase):
    def test_arrival_requires_season_title_and_complete_footer_before_dismissal(self):
        with Image.open(FIXTURES / "arena-season-reward-overlay-2567x1446.png") as overlay:
            self.assertTrue(a._arena_arrival(overlay, allow_reward=True)[0])
        for header, footer in (("REWARD", "点击画面即可返回"), ("赛季奖", "点击画面即可返回"),
                               ("赛季奖励", "点击画面即可"), ("赛季奖励", "")):
            evidence = {"reward_overlay_text": {"texts": {"header": [header], "footer": [footer]}}}
            with self.subTest(header=header, footer=footer), patch.object(
                    a, "classify_state", return_value=("reward_overlay", evidence)):
                self.assertFalse(a._arena_arrival(None, allow_reward=True)[0])

    def test_challenge_dismisses_once_and_only_hands_off_a_verified_lobby(self):
        texts = {"header": ["赛季奖励"], "footer": ["点击画面即可返回。"]}
        states = {"home": ("real_home", {}), "loading": ("loading", {}),
                  "overlay": ("reward_overlay", {"reward_overlay_text": {"texts": texts}}),
                  "lobby": ("arena_lobby", {}), "unknown": ("unknown", {})}

        def wait(hwnd, logger, label, recognize):
            if label == "arena-challenge-hub":
                return "hub", {}
            for frame in frames:
                found, details = recognize(frame)
                if found:
                    return frame, details
            raise RuntimeError("unverified")

        for sequence in (["lobby"], ["loading", "overlay", "overlay", "unknown", "lobby"],
                         ["overlay", "unknown"], ["overlay", "overlay"]):
            frames = iter(sequence)
            with self.subTest(sequence=sequence), patch.object(a, "safe_capture_client", return_value="home"), \
                    patch.object(a, "classify_state", side_effect=states.__getitem__), \
                    patch.object(a, "_open", return_value=("settlement", {})), \
                    patch.object(a, "_wait", side_effect=wait), patch.object(a, "_click") as click, \
                    patch.object(a, "_click_ratio") as dismiss:
                if "lobby" in sequence:
                    self.assertEqual(a._enter(1, None, False), "lobby")
                else:
                    with self.assertRaisesRegex(RuntimeError, "unverified"):
                        a._enter(1, None, False)
                self.assertEqual([call.args[3] for call in click.call_args_list],
                                 ["arena_challenge_tab", "arena_challenge_entry"])
                if "overlay" in sequence:
                    dismiss.assert_called_once_with(1, "overlay", "reward_overlay_dismiss", dry_run=False, logger=None)
                else:
                    dismiss.assert_not_called()

    def test_native_new_free_toggle_is_separate_from_auto_skip(self):
        readings = []
        for name, free in (("dialog-on", True), ("dialog-off", False)):
            image = Image.open(FIXTURES / f"settlement-arena-{name}-2304x1296.png").convert("RGB")
            row = a.read_dialog(image); readings.append(row)
            self.assertEqual(row["free_point"], (1565, 326))
            self.assertAlmostEqual(row["start_point"][1], 986, delta=2)
            self.assertEqual((row["free_only"], row["count"], row["cost"], row["wine"], row["multiplier"]),
                             (free, 1, 1, 46, 1))
        a.verify_source(readings[0], readings[0])
        with self.assertRaises(RuntimeError):a.verify_source(readings[1], readings[1])
        image = Image.open(FIXTURES / "settlement-arena-lobby-2304x1296.png").convert("RGB")
        self.assertEqual(a.read_lobby(image), {"wine": 46, "tokens": 12462})
        image = Image.open(FIXTURES / "settlement-arena-challenge-2304x1296.png").convert("RGB")
        self.assertEqual(recognize_settlement_page(image)[0], "challenge")
        self.assertTrue(a.recognize_challenge_row(image)[0])

    def test_independent_row_and_footer_shifts_follow_controls_not_skip_toggle(self):
        for name, free in (("on", True), ("off", False)):
            with Image.open(FIXTURES / f"settlement-arena-dialog-{name}-2304x1296.png") as source:
                image = source.convert("RGB")
            for top, bottom, shift in ((270, 680, 12), (730, 1030, -10)):
                image.paste(image.crop((690, top, 1620, bottom)), (690, top + shift))
            row = a.read_dialog(image)
            self.assertEqual((row["free_only"], row["free_point"]), (free, (1565, 338)))
            self.assertAlmostEqual(row["start_point"][1], 976, delta=2)
            self.assertEqual((row["count"], row["cost"], row["multiplier"]), (1, 1, 1))
            if free:
                a.verify_source(row, row)
                with self.assertRaisesRegex(RuntimeError, "moved"):
                    a.verify_source(row, dict(row, start_point=(1228, 986)))
            else:
                with self.assertRaises(RuntimeError):
                    a.verify_source(row, row)

    def test_missing_free_switch_or_enabled_background_never_grant_battle(self):
        with Image.open(FIXTURES / "settlement-arena-dialog-on-2304x1296.png") as source:
            image = source.convert("RGB")
        unknown = image.copy()
        unknown.paste("black", (1534, 309, 1596, 343))
        with self.assertRaisesRegex(ValueError, "free wine switch"):
            a.read_dialog(unknown)
        image.paste(image.crop((1534, 309, 1596, 343)), (1534, 595))
        with self.assertRaisesRegex(ValueError, "foreground"):
            a.read_dialog(image)

    def test_recovery_cancels_even_with_unknown_switch_then_leaves_only_verified_prep(self):
        with Image.open(FIXTURES / "settlement-arena-dialog-on-2304x1296.png") as source:
            dialog = source.convert("RGB")
        dialog.paste("black", (1534, 309, 1596, 343))
        with Image.open(FIXTURES / "settlement-arena-prep-2304x1296.png") as source:
            prep = source.convert("RGB")
        lobby = Image.new("RGB", (2304, 1296))

        def wait(hwnd, logger, label, recognize):
            frame = prep if label == "arena-cancelled" else lobby
            self.assertFalse(recognize(dialog)[0])
            found, details = recognize(frame)
            self.assertTrue(found)
            return frame, details

        def classify(frame):
            return ("arena_battle_prep" if frame is prep else "arena_lobby" if frame is lobby else "unknown"), {}

        with tempfile.TemporaryDirectory() as folder, patch("open_game.find_game_window", return_value=1), \
                patch.object(daily, "safe_capture_client", return_value=dialog), \
                patch.object(daily, "classify_state", return_value=("arena_auto_battle_dialog", {})), \
                patch.object(a, "classify_state", side_effect=classify), patch.object(a, "_wait", side_effect=wait), \
                patch.object(a, "_click") as click, patch.object(a, "_write_record") as write, \
                patch.object(daily, "return_arena_home") as home:
            self.assertTrue(daily.ensure_home(timeout=60, log_root=Path(folder))[0])
            self.assertEqual([c.args[3] for c in click.call_args_list], ["arena_cancel_setup", "arena_leave_prep"])
            self.assertIs(home.call_args.args[1], lobby)
            write.assert_not_called()
            prep.paste("black", (120, 40, 155, 95))
            click.reset_mock()
            home.reset_mock()
            self.assertFalse(daily.ensure_home(timeout=60, log_root=Path(folder))[0])
            self.assertEqual([c.args[3] for c in click.call_args_list], ["arena_cancel_setup"])
            home.assert_not_called()
            write.assert_not_called()

    def test_wrong_currency_multiple_battles_and_unresolved_never_dispatch(self):
        image = Image.open(FIXTURES / "settlement-arena-dialog-on-2304x1296.png").convert("RGB")
        image.paste((0, 150, 220), (1280, 974, 1302, 1004))
        with self.assertRaises(ValueError):a.read_dialog(image)
        source = dict(free_only=True, count=1, cost=1, wine=46, multiplier=1)
        for change in ({"count": 2}, {"cost": 2}, {"wine": 0}, {"free_only": False}):
            with self.subTest(change=change), self.assertRaises(RuntimeError):a.verify_source({**source, **change}, {**source, **change})
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); path = root / "state/2026-12-03.json";path.parent.mkdir()
            path.write_text(json.dumps(dict(version=1, game_day="2026-12-03", status="action_pending")), encoding="utf-8")
            with patch.object(a, "STATE_ROOT", root / "state"), patch.object(a, "game_day_key", return_value="2026-12-03"), patch.object(a, "_click") as click, patch.object(a, "_enter") as entry:
                ok, reason = a.run_settlement_arena(dry_run=False, log_root=root / "pending")
                self.assertFalse(ok);self.assertIn("pending", reason);click.assert_not_called();entry.assert_not_called()
            with patch.object(a, "_load", return_value={"status": "completed"}), patch.object(a, "_enter") as entry:
                self.assertTrue(a.run_settlement_arena(dry_run=False, log_root=root / "completed")[0]);entry.assert_not_called()

    def test_empty_wine_returns_home_without_battle_or_journal(self):
        image = Image.new("RGB", (2304, 1296))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch.object(a, "STATE_ROOT", root / "state"), patch.object(a, "find_game_window", return_value=1), \
                    patch.object(a, "_enter", return_value=image), patch.object(a, "safe_capture_client", return_value=image), \
                    patch.object(a, "read_lobby", return_value={"wine": 0, "tokens": 10}), \
                    patch.object(a, "return_arena_home", return_value=image) as home, patch.object(a, "_click") as click:
                ok, reason = a.run_settlement_arena(dry_run=False, log_root=root / "empty")
                self.assertTrue(ok);self.assertTrue(reason.startswith("skipped:"));home.assert_called_once();click.assert_not_called()
                self.assertFalse((root / "state").exists())

    def test_free_toggle_uses_detected_point_and_cannot_start_without_confirmation(self):
        image = Image.new("RGB", (2304, 1296))
        options = dict(free_only=False, count=1, cost=1, wine=46, multiplier=1,
                       free_point=(1565, 338), start_point=(1228, 976))
        with tempfile.TemporaryDirectory() as folder, patch.object(a, "STATE_ROOT", Path(folder) / "state"), \
                patch.object(a, "find_game_window", return_value=1), patch.object(a, "_enter", return_value=image), \
                patch.object(a, "safe_capture_client", return_value=image), \
                patch.object(a, "read_lobby", return_value={"wine": 46, "tokens": 10}), \
                patch("daily_arena.enter_battle_prep", return_value=(True, "prepared")), \
                patch("daily_arena.open_auto_battle", return_value=(True, "dialog")), \
                patch.object(a, "read_dialog", return_value=options), patch.object(a, "_click") as click, \
                patch.object(a, "_wait", side_effect=RuntimeError("toggle unverified")) as wait:
            ok, reason = a.run_settlement_arena(dry_run=False, log_root=Path(folder) / "log")
            self.assertFalse(ok)
            self.assertEqual(reason, "toggle unverified")
            self.assertFalse(wait.call_args.args[3](image)[0])
            click.assert_called_once()
            self.assertEqual(click.call_args.args[2:4], (options["free_point"], "arena_new_free_only"))
            self.assertFalse(a.STATE_ROOT.exists())

    def test_one_battle_journal_and_missing_result_or_wrong_deduction_never_replays(self):
        image = Image.new("RGB", (2304, 1296))
        for failure in (None, "result", "deduction", "day", "reserve"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                if failure == "reserve":
                    path = root / "state/2026-12-04.json";path.parent.mkdir();path.write_text("{}", encoding="utf-8")
                before = {"wine": 46, "tokens": 12462};after = {"wine": 44 if failure == "deduction" else 45, "tokens": 12471}
                days = ["2026-12-04", "2026-12-04", "2026-12-05"] if failure == "day" else None
                with patch.object(a, "STATE_ROOT", root / "state"), patch.object(a, "_load", return_value=None), \
                        patch.object(a, "game_day_key", side_effect=days, return_value="2026-12-04"), patch.object(a, "find_game_window", return_value=1), \
                        patch.object(a, "_enter", return_value=image), patch.object(a, "safe_capture_client", return_value=image), \
                        patch.object(a, "read_lobby", side_effect=[before, before, after, after]), \
                        patch.object(a, "read_dialog", return_value=dict(free_only=True, count=1, cost=1, wine=46,
                                     multiplier=1, free_point=(1565, 338), start_point=(1228, 976))), \
                        patch("daily_arena.enter_battle_prep", return_value=(True, "prepared")), patch("daily_arena.open_auto_battle", return_value=(True, "dialog")), \
                        patch("daily_arena.wait_and_close_repeat_result", return_value=(True, "result")), \
                        patch.object(a, "_wait", side_effect=RuntimeError("actual result missing") if failure == "result" else None, return_value=(image, {})), \
                        patch("daily_arena.leave_arena_victory", return_value=(True, "left")), patch("daily_arena.confirm_optional_rank_change", return_value=(True, "lobby")), \
                        patch.object(a, "classify_state", return_value=("unknown" if failure == "result" else "arena_victory_result", {})), \
                        patch.object(a, "return_arena_home", return_value=image), patch.object(a, "_click") as click:
                    ok, reason = a.run_settlement_arena(dry_run=False, log_root=root / "first")
                    self.assertEqual(ok, failure is None, reason)
                    self.assertEqual([c.args[3] for c in click.call_args_list].count("arena_one_free_battle"), 0 if failure in {"day", "reserve"} else 1)
                    if click.called:
                        self.assertEqual(click.call_args.args[2], (1228, 976))
                    if failure != "reserve":
                        value = json.loads((root / "state/2026-12-04.json").read_text(encoding="utf-8"))
                        self.assertEqual(value["status"], "action_pending" if failure else "completed")
                if failure not in {None, "reserve"}:
                    with patch.object(a, "STATE_ROOT", root / "state"), \
                            patch.object(a, "game_day_key", return_value="2026-12-04"), \
                            patch.object(a, "find_game_window") as window, patch.object(a, "_click") as click:
                        self.assertFalse(a.run_settlement_arena(dry_run=False, log_root=root / "retry")[0])
                    window.assert_not_called()
                    click.assert_not_called()


if __name__ == "__main__":unittest.main()
