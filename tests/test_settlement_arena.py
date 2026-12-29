import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import settlement_arena as a
import daily_automation as daily
from daily_settlement import recognize_settlement_page

FIXTURES = Path(__file__).parent / "fixtures/recognition"


class ArenaTests(unittest.TestCase):
    def test_arrival_requires_season_title_and_complete_footer_before_dismissal(self):
        with Image.open(FIXTURES / "arena-season-reward-overlay-2567x1446.png") as overlay:
            self.assertTrue(a._arena_arrival(overlay)[0])
        for header, footer in (("REWARD", "点击画面即可返回"), ("赛季奖", "点击画面即可返回"),
                               ("赛季奖励", "点击画面即可"), ("赛季奖励", "")):
            evidence = {"reward_overlay_text": {"texts": {"header": [header], "footer": [footer]}}}
            with self.subTest(header=header, footer=footer), patch.object(
                    a, "classify_state", return_value=("reward_overlay", evidence)):
                self.assertFalse(a._arena_arrival(None)[0])

    def test_rank_notice_needs_rank_context_and_a_complete_confirm_button(self):
        with Image.open(FIXTURES / "arena-rank-change-2567x1446.png") as source:
            rank = source.convert("RGB")
        self.assertTrue(a._arena_arrival(rank)[0])
        width, height = rank.size
        rank.paste("black", (round(.46 * width), round(.915 * height),
                             round(.54 * width), round(.952 * height)))
        # Even if the shared classifier still reports rank, the foreground
        # button must be readable on this frame.
        with patch.object(a, "classify_state", return_value=("arena_rank_change", {})):
            self.assertFalse(a._arena_arrival(rank)[0])

    def test_challenge_dismisses_each_notice_once_and_requires_a_verified_lobby(self):
        texts = {"header": ["赛季奖励"], "footer": ["点击画面即可返回。"]}
        states = {"home": ("real_home", {}), "loading": ("loading", {}),
                  "overlay": ("reward_overlay", {"reward_overlay_text": {"texts": texts}}),
                  "rank": ("arena_rank_change", {}),
                  "lobby": ("arena_lobby", {}), "lobby_low": ("arena_lobby", {}),
                  "controls_hidden": ("arena_lobby", {}),
                  "unknown": ("unknown", {})}
        rank_frame = Image.new("RGB", (2304, 1296))

        def wait(hwnd, *, logger, label, recognize, timeout):
            for name in frames:
                frame = rank_frame if name == "rank" else name
                found, details = recognize(frame)
                if found:
                    return True, frame, details
            raise RuntimeError("unverified")

        rank, reward = "arena_rank_confirm", "reward_overlay_dismiss"
        for sequence, expected in ((["lobby", "lobby"], []),
                                   (["lobby_low", "lobby", "lobby"], []),
                                   (["lobby", "lobby_low", "lobby"], []),
                                   (["loading", "rank", "rank", "unknown", "lobby", "lobby"], [rank]),
                                   (["rank", "overlay", "lobby", "lobby"], [rank, reward]),
                                   (["overlay", "controls_hidden", "rank", "lobby", "lobby"], [reward, rank]),
                                   (["overlay", "lobby", "rank", "lobby"], [reward, rank]),
                                   (["lobby", "unknown", "lobby"], []),
                                   (["controls_hidden", "controls_hidden"], []),
                                   (["rank", "rank"], [rank]), (["overlay", "unknown"], [reward]),
                                   (["unknown"], [])):
            frames = iter(sequence)
            with self.subTest(sequence=sequence), patch.object(a, "safe_capture_client", return_value="home"), \
                    patch.object(a, "classify_state", side_effect=lambda frame: states["rank" if frame is rank_frame else frame]), \
                    patch.object(a, "_crop_text", return_value=True), \
                    patch.object(a, "_open", return_value=("settlement", {})), \
                    patch.object(a, "_wait", return_value=("hub", {})), patch.object(a, "_click") as click, \
                    patch.object(a, "recognize_return_home_control", side_effect=lambda frame: (frame.startswith("lobby"), {})), \
                    patch.object(a, "read_lobby", side_effect=lambda frame, **_: {
                        "wine": 39 if frame == "lobby_low" else 40, "tokens": 100,
                    }), \
                    patch.object(a, "wait_for_recognition", side_effect=wait), \
                    patch.object(a, "_click_ratio") as dismiss:
                if sequence[-2:] == ["lobby", "lobby"]:
                    self.assertEqual(a._enter(1, MagicMock(), False), ("lobby", 40))
                else:
                    with self.assertRaisesRegex(RuntimeError, "unverified"):
                        a._enter(1, None, False)
                self.assertEqual([call.args[3] for call in click.call_args_list],
                                 ["arena_challenge_tab", "arena_challenge_entry"])
                self.assertEqual([call.args[2] for call in dismiss.call_args_list], expected)

    def test_arena_scene_without_visible_home_control_waits_for_ready_lobby(self):
        with Image.open(FIXTURES / "settlement-arena-lobby-2304x1296.png") as source:
            lobby = source.convert("RGB")
        before = lobby.copy()
        before.paste("black", (2120, 28, 2240, 150))
        self.assertEqual(a.classify_state(before)[0], "arena_lobby")
        self.assertFalse(a._arena_arrival(before)[0])
        self.assertTrue(a._arena_arrival(lobby)[0])

    def test_lobby_requires_complete_free_wine_but_tokens_are_diagnostic(self):
        with Image.open(FIXTURES / "arena-lobby-empty-2567x1446.png") as source:
            lobby = source.convert("RGB")
        self.assertEqual(a.read_lobby(lobby), {"wine": 0, "tokens": 14243})
        lobby.paste("black", (1380, 46, 1535, 105))
        self.assertEqual(a.read_lobby(lobby), {"wine": 0, "tokens": None})
        lobby.paste("black", (1090, 46, 1205, 105))
        with self.assertRaisesRegex(ValueError, "free wine balance missing"):
            a.read_lobby(lobby, state="arena_lobby")

    def test_enter_routes_leftover_season_reward_to_stable_lobby_wait(self):
        with (Image.open(FIXTURES / "arena-season-reward-overlay-2567x1446.png") as overlay,
              patch.object(a, "safe_capture_client", return_value=overlay),
              patch.object(a, "_balance", return_value=(overlay, 0)) as wait,
              patch.object(a, "_open") as open_settlement):
            logger = MagicMock()
            self.assertEqual(a._enter(1, logger, False), (overlay, 0))
        wait.assert_called_once_with(1, logger)
        open_settlement.assert_not_called()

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
                patch.object(a, "_click") as click, \
                patch.object(daily, "return_arena_home") as home:
            self.assertTrue(daily.ensure_home(timeout=60, log_root=Path(folder))[0])
            self.assertEqual([c.args[3] for c in click.call_args_list], ["arena_cancel_setup", "arena_leave_prep"])
            self.assertIs(home.call_args.args[1], lobby)
            prep.paste("black", (120, 40, 155, 95))
            click.reset_mock()
            home.reset_mock()
            self.assertFalse(daily.ensure_home(timeout=60, log_root=Path(folder))[0])
            self.assertEqual([c.args[3] for c in click.call_args_list], ["arena_cancel_setup"])
            home.assert_not_called()

    def test_wrong_currency_inconsistent_cost_or_excess_count_never_dispatch(self):
        image = Image.open(FIXTURES / "settlement-arena-dialog-on-2304x1296.png").convert("RGB")
        image.paste((0, 150, 220), (1280, 974, 1302, 1004))
        with self.assertRaises(ValueError):a.read_dialog(image)
        source = dict(free_only=True, count=1, cost=1, wine=46, multiplier=1)
        for change in ({"count": 0}, {"cost": 2}, {"count": 47}, {"wine": 0}, {"free_only": False}):
            with self.subTest(change=change), self.assertRaises(RuntimeError):a.verify_source({**source, **change}, {**source, **change})

    def test_empty_wine_returns_home_without_battle_or_journal(self):
        image = Image.new("RGB", (2304, 1296))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch.object(a, "find_game_window", return_value=1), \
                     patch.object(a, "_enter", return_value=(image, 0)), \
                    patch.object(a, "return_arena_home", return_value=image) as home, patch.object(a, "_click") as click:
                ok, reason = a.run_settlement_arena(dry_run=False, log_root=root / "empty")
                self.assertTrue(ok);self.assertIn("used=0, remaining=0", reason);home.assert_called_once();click.assert_not_called()
                self.assertFalse((root / "state").exists())

    def test_free_toggle_uses_detected_point_and_cannot_start_without_confirmation(self):
        image = Image.new("RGB", (2304, 1296))
        options = dict(free_only=False, count=1, cost=1, wine=46, multiplier=1,
                       free_point=(1565, 338), start_point=(1228, 976))
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(a, "find_game_window", return_value=1), patch.object(a, "_enter", return_value=(image, 46)), \
                patch.object(a, "safe_capture_client", return_value=image), \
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


    def test_live_balance_drives_batches_until_zero(self):
        image = Image.new("RGB", (100, 60))
        def options(wine, count):
            return dict(free_only=True, count=count, cost=1, wine=wine, multiplier=1,
                        free_point=(1565, 338), max_point=(1480, 778), start_point=(1228, 976))

        def wait(hwnd, logger, label, recognize):
            self.assertFalse(recognize(image)[0])
            found, details = recognize(image)
            self.assertTrue(found)
            return image, details

        for failure in (None, "day", "unstable", "paid", "stalled", "result"):
            remaining = [(image, 2), (image, 0)] if failure != "stalled" else [(image, 52)]
            dialogs = [options(52, 1), options(52, 1), options(52, 52), options(52, 52)] + [options(2, 2)] * 2
            if failure == "unstable":
                dialogs[3] = options(52, 51)
            if failure == "paid":
                dialogs[2]["free_only"] = dialogs[3]["free_only"] = False
            with (self.subTest(failure=failure), tempfile.TemporaryDirectory() as temporary,
                  patch.object(a, "game_day_key", side_effect=[1, 2 if failure == "day" else 1, 1]),
                  patch.object(a, "find_game_window", return_value=1),
                  patch.object(a, "_enter", return_value=(image, 52)),
                  patch.object(a, "safe_capture_client", return_value=image),
                  patch.object(a, "_balance", side_effect=remaining),
                  patch.object(a, "read_dialog", side_effect=dialogs),
                  patch.object(a, "_wait", side_effect=wait),
                  patch("daily_arena.enter_battle_prep", return_value=(True, "prepared")),
                  patch("daily_arena.open_auto_battle", return_value=(True, "dialog")),
                  patch("daily_arena.wait_and_close_repeat_result", return_value=(failure != "result", "result")),
                  patch("daily_arena.leave_arena_victory", return_value=(True, "left")),
                  patch.object(a, "return_arena_home") as home, patch.object(a, "_click") as click):
                ok, reason = a.run_settlement_arena(dry_run=False, log_root=Path(temporary))
                self.assertEqual(ok, failure is None, reason)
                starts = 2 if not failure else int(failure in {"result", "stalled"})
                self.assertEqual([c.args[2] for c in click.call_args_list], [(1480, 778)] + [(1228, 976)] * starts)
                self.assertEqual(home.called, failure is None)
                if ok:
                    self.assertIn("used=52, remaining=0", reason)


if __name__ == "__main__":unittest.main()
