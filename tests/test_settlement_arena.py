import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import settlement_arena as a
from daily_settlement import recognize_settlement_page

FIXTURES = Path(__file__).parent / "fixtures/recognition"


class ArenaTests(unittest.TestCase):
    def test_native_new_free_toggle_is_separate_from_auto_skip(self):
        readings = []
        for name, free in (("dialog-on", True), ("dialog-off", False)):
            image = Image.open(FIXTURES / f"settlement-arena-{name}-2304x1296.png").convert("RGB")
            row = a.read_dialog(image); readings.append(row)
            self.assertEqual(row, dict(free_only=free, count=1, cost=1, wine=46, multiplier=1))
        a.verify_source(readings[0], readings[0])
        with self.assertRaises(RuntimeError):a.verify_source(readings[1], readings[1])
        image = Image.open(FIXTURES / "settlement-arena-lobby-2304x1296.png").convert("RGB")
        self.assertEqual(a.read_lobby(image), {"wine": 46, "tokens": 12462})
        image = Image.open(FIXTURES / "settlement-arena-challenge-2304x1296.png").convert("RGB")
        self.assertEqual(recognize_settlement_page(image)[0], "challenge")
        self.assertTrue(a.recognize_challenge_row(image)[0])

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
                        patch.object(a, "read_dialog", return_value=dict(free_only=True, count=1, cost=1, wine=46, multiplier=1)), \
                        patch("daily_arena.enter_battle_prep", return_value=(True, "prepared")), patch("daily_arena.open_auto_battle", return_value=(True, "dialog")), \
                        patch("daily_arena.wait_and_close_repeat_result", return_value=(True, "result")), \
                        patch.object(a, "_wait", side_effect=RuntimeError("actual result missing") if failure == "result" else None, return_value=(image, {})), \
                        patch("daily_arena.leave_arena_victory", return_value=(True, "left")), patch("daily_arena.confirm_optional_rank_change", return_value=(True, "lobby")), \
                        patch.object(a, "classify_state", return_value=("unknown" if failure == "result" else "arena_victory_result", {})), \
                        patch.object(a, "return_arena_home", return_value=image), patch.object(a, "_click") as click:
                    ok, reason = a.run_settlement_arena(dry_run=False, log_root=root / "first")
                    self.assertEqual(ok, failure is None, reason)
                    self.assertEqual([c.args[3] for c in click.call_args_list].count("arena_one_free_battle"), 0 if failure in {"day", "reserve"} else 1)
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
