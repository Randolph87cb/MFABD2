"""December 5 retained frames and delayed arena settlement transitions."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import daily_arena as arena
import daily_automation as daily
import free_gacha as flow

FIXTURES = Path(__file__).parent / "fixtures/recognition"


class SettlementRepairTests(unittest.TestCase):
    def test_retained_and_cross_day_arena_pages_remain_distinct(self):
        for name, expected in (
            ("settlement-arena-early-victory-2304x1296.png", "arena_victory_result"),
            ("settlement-arena-repeat-result-2304x1296.png", "arena_repeat_battle_result"),
            ("arena-repeat-battle-result-2567x1446.png", "arena_repeat_battle_result"),
            ("arena-victory-result-2567x1446.png", "arena_victory_result"),
            ("settlement-arena-dialog-on-2304x1296.png", "arena_auto_battle_dialog"),
        ):
            with self.subTest(name=name), Image.open(FIXTURES / name) as image:
                self.assertEqual(flow.classify_state(image)[0], expected)

    def test_first_victory_waits_for_delayed_repeat_and_known_destination(self):
        image = Image.new("RGB", (100, 60))
        with tempfile.TemporaryDirectory() as temporary, \
                patch.object(arena, "find_game_window", return_value=123), \
                patch.object(arena, "safe_capture_client", return_value=image), \
                patch.object(arena.time, "sleep"), \
                patch.object(arena, "classify_state", side_effect=[
                    ("arena_victory_result", {}), ("loading", {}),
                    ("arena_repeat_battle_result", {})]), \
                patch.object(arena, "click_with_fixed_retry", return_value=(True, "arena_victory_result", image, "closed")) as click:
            ok, reason = arena.wait_and_close_repeat_result(
                dry_run=False, log_root=Path(temporary), require_repeat=True)
        self.assertTrue(ok, reason)
        self.assertEqual(click.call_count, 1)
        self.assertEqual(click.call_args.args[2], "arena_repeat_result_close")
        verify = click.call_args.kwargs["verify"]
        for state in ("unknown", "loading", "arena_battle_prep"):
            self.assertFalse(verify(state, image))
        self.assertTrue(verify("arena_victory_result", image))

    def test_network_loading_extends_repeat_wait_without_battle_input(self):
        image = Image.new("RGB", (100, 60))
        clock = [0.0]
        def capture(*args, **kwargs):
            clock[0] += 100
            return image
        with tempfile.TemporaryDirectory() as temporary, \
                patch.object(arena, "find_game_window", return_value=123), \
                patch.object(arena, "safe_capture_client", side_effect=capture), \
                patch.object(arena.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(arena.time, "sleep", side_effect=lambda delay: clock.__setitem__(0, clock[0] + delay)), \
                patch.object(arena, "classify_state", side_effect=[("loading", {})] * 3 + [("arena_repeat_battle_result", {})]), \
                patch.object(arena, "click_with_fixed_retry", return_value=(True, "arena_victory_result", image, "closed")) as click:
            self.assertTrue(arena.wait_and_close_repeat_result(
                dry_run=False, log_root=Path(temporary), timeout=5, require_repeat=True)[0])
        self.assertGreater(clock[0], 300)
        self.assertEqual(click.call_args.args[2], "arena_repeat_result_close")

    def test_lobby_or_rank_without_repeat_hands_off_without_input(self):
        for state in ("arena_lobby", "arena_rank_change"):
            with self.subTest(state=state), tempfile.TemporaryDirectory() as temporary, \
                    patch.object(arena, "find_game_window", return_value=123), \
                    patch.object(arena, "safe_capture_client", return_value=Image.new("RGB", (100, 60))), \
                    patch.object(arena, "classify_state", return_value=(state, {})), \
                    patch.object(arena, "click_with_fixed_retry") as click:
                ok, reason = arena.wait_and_close_repeat_result(
                    dry_run=False, log_root=Path(temporary), require_repeat=True)
            self.assertTrue(ok, reason)
            self.assertIn(state, reason)
            click.assert_not_called()

    def test_repeat_and_victory_hand_off_only_verified_season_rewards(self):
        with Image.open(FIXTURES / "arena-season-reward-overlay-2567x1446.png") as source:
            overlay = source.convert("RGB")
        with Image.open(FIXTURES / "business-management-reward-2567x1446.png") as source:
            ordinary_reward = source.convert("RGB")
        self.assertEqual(flow.classify_state(ordinary_reward)[0], "reward_overlay")
        for operation, source, key, options in (
            (arena.wait_and_close_repeat_result, "arena_repeat_battle_result",
             "arena_repeat_result_close", {"require_repeat": True}),
            (arena.leave_arena_victory, "arena_victory_result", "arena_victory_leave", {}),
        ):
            for already_left in (True, False):
                with (self.subTest(source=source, already_left=already_left),
                      tempfile.TemporaryDirectory() as temporary,
                      patch.object(arena, "find_game_window", return_value=123),
                      patch.object(arena, "safe_capture_client", return_value=overlay),
                      patch.object(arena, "click_with_fixed_retry") as click):
                    if not already_left:
                        def close(hwnd, frame, point, *, verify, **kwargs):
                            self.assertEqual(point, key)
                            self.assertFalse(verify("reward_overlay", ordinary_reward))
                            self.assertTrue(verify("reward_overlay", overlay))
                            return True, "reward_overlay", overlay, "closed"

                        click.side_effect = close
                        with patch.object(arena, "classify_state", return_value=(source, {})):
                            ok, reason = operation(dry_run=False, log_root=Path(temporary), **options)
                    else:
                        ok, reason = operation(dry_run=False, log_root=Path(temporary), **options)
                    self.assertTrue(ok, reason)
                    self.assertEqual(click.call_count, int(not already_left))

    def test_only_advancing_battles_extend_the_step_deadline(self):
        for progress, expected in (([1, 2, 3], True), ([1, 1, 1], False)):
            clock = [0.]
            def capture(*args, **kwargs):
                clock[0] += 320
                return Image.new("RGB", (100, 60))
            with (self.subTest(progress=progress), tempfile.TemporaryDirectory() as temporary,
                  patch.object(arena, "find_game_window", return_value=123),
                  patch.object(arena, "safe_capture_client", side_effect=capture),
                  patch.object(arena.time, "monotonic", side_effect=lambda: clock[0]),
                  patch.object(arena.time, "sleep"),
                  patch.object(arena, "_battle_number", side_effect=progress),
                  patch.object(arena, "classify_state", side_effect=[("unknown", {})] * 3 + [("arena_lobby", {})])):
                ok, reason = arena.wait_and_close_repeat_result(
                    dry_run=False, log_root=Path(temporary), require_repeat=True, battle_count=3)
                self.assertEqual(ok, expected, reason)

    def test_recovery_closes_result_leaves_and_returns_home_without_battle(self):
        image = Image.new("RGB", (100, 60))
        for summary, leave in (([], "arena_victory_leave"), (["DEFEAT"], "arena_defeat_leave")):
            with self.subTest(summary=summary), tempfile.TemporaryDirectory() as temporary, \
                    patch("open_game.find_game_window", return_value=123), \
                    patch.object(daily, "safe_capture_client", return_value=image), \
                    patch.object(daily, "classify_state", side_effect=[
                        ("arena_repeat_battle_result", {}),
                        ("arena_victory_result", {"arena_victory_text": {"matches": {"summary": summary}}}),
                        ("arena_rank_change", {}), ("arena_lobby", {}), ("real_home", {})]), \
                    patch.object(daily, "recognize_return_home_control", return_value=(True, {})), \
                    patch.object(daily, "recognize_arena_rank_confirm", return_value=True), \
                    patch.object(daily, "click_with_fixed_retry") as click:
                destinations = iter(["arena_victory_result", "arena_rank_change", "arena_lobby", "real_home"])
                def close(hwnd, source, key, **kwargs):
                    state = next(destinations)
                    self.assertTrue(kwargs["verify"](state, image))
                    self.assertFalse(kwargs["verify"]("arena_battle_prep", image))
                    return True, state, image, "verified"
                click.side_effect = close
                self.assertTrue(daily.ensure_home(timeout=5, log_root=Path(temporary))[0])
                self.assertEqual([c.args[2] for c in click.call_args_list],
                                 ["arena_repeat_result_close", leave, "arena_rank_confirm", "arena_home"])

    def test_unknown_at_end_of_close_verification_never_retries(self):
        image = Image.new("RGB", (100, 60))
        clock = [0.0]
        with patch.object(flow, "classify_state", side_effect=[("arena_repeat_battle_result", {}), ("unknown", {})]), \
                patch.object(flow, "safe_capture_client", return_value=image), \
                patch.object(flow, "_click_ratio") as click, \
                patch.object(flow.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(flow.time, "sleep", side_effect=lambda delay: clock.__setitem__(0, clock[0] + delay)):
            ok, state, _, reason = flow.click_with_fixed_retry(
                123, image, "arena_repeat_result_close", verify=lambda state, _: state == "arena_victory_result",
                description="close result", dry_run=False, logger=MagicMock(),
                verify_timeout=1, wait_on_unknown_transition=True)
        self.assertFalse(ok)
        self.assertEqual(state, "unknown")
        self.assertIn("retry cancelled", reason)
        click.assert_called_once()


if __name__ == "__main__":
    unittest.main()
