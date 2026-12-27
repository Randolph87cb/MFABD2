"""Source-gated season entry recovery, using retained native failure frames."""
from __future__ import annotations

import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import reward_flow as flow
import season_activity as season

FIXTURES = Path(__file__).parent / "fixtures/recognition"


class SeasonEntryRepairTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        names = ("season-entry-home-before-20261202", "season-entry-unchanged-home-20261202",
                 "season-main", "season-normal-selection", "mamono-menu-no-practice-20261127",
                 "mamono-active-20261029", "season-loading", "home-ad-visible-menu-20261126",
                 "pass-task-claim-unchanged-2304x1296")
        cls.frames = {name: Image.open(FIXTURES / (name + ".png")).convert("RGB") for name in names}
        cls.before = cls.frames[names[0]]
        cls.after = cls.frames[names[1]]
        cls.entries = {id(im): season._entries(im) for im in cls.frames.values()}
        cls.homes = {id(im): season.recognize_season_home(im, entry=True)
                     for im in (cls.before, cls.after)}

    def test_retained_before_and_after_are_the_same_actionable_source(self):
        for image in (self.before, self.after):
            found, details = self.homes[id(image)]
            self.assertTrue(found, details)
            self.assertEqual(details["balances"], (185166, 120446695, 1233423))
            self.assertEqual(season.recognize_season_page(image)[0], "unknown")
        # Older artwork and bright/black backgrounds remain valid entry sources.
        for name in ("season-home-before", "season-home-cheer", "season-home-blood-low-confidence"):
            with self.subTest(name=name), Image.open(FIXTURES / (name + ".png")) as image:
                self.assertTrue(season.recognize_season_home(image, entry=True)[0])

    def test_both_flows_retry_on_fresh_home_then_finish_readonly_navigation(self):
        for mamono in (False, True):
            menu = self.frames["mamono-menu-no-practice-20261127" if mamono else "season-main"]
            selection = self.frames["mamono-active-20261029" if mamono else "season-normal-selection"]
            entry_label = "mamono-practice-menu" if mamono else "season-main"
            def wait(*args, label, recognize, **kwargs):
                if label == entry_label + "-attempt-1":
                    return False, self.before, {}  # The extra capture must replace this stale frame.
                image = (menu if label in {entry_label + "-attempt-2", "season-main-return", "mamono-menu-return"}
                         else selection)
                found, details = recognize(image)
                return found, image, details

            with self.subTest(mamono=mamono), tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
                stack.enter_context(patch.object(season, "find_game_window", return_value=123))
                stack.enter_context(patch.object(season, "prepare_actionable_home", return_value=(True, self.before, "home")))
                stack.enter_context(patch.object(season, "_entries", side_effect=lambda im: self.entries[id(im)]))
                home_check = stack.enter_context(patch.object(
                    season, "recognize_season_home", side_effect=lambda im, **k: self.homes[id(im)]))
                capture = stack.enter_context(patch.object(flow, "safe_capture_client",
                                                           side_effect=[self.after, self.before]))
                stack.enter_context(patch.object(season, "wait_for_recognition", side_effect=wait))
                stack.enter_context(patch.object(season.time, "sleep"))
                click = stack.enter_context(patch.object(season, "click_ratio_logged"))
                runner = season.run_mamono_preparation_recheck if mamono else season.run_season_battle_recheck
                ok, reason = runner(dry_run=False, log_root=Path(directory))
            self.assertTrue(ok, reason)
            self.assertTrue(reason.startswith("skipped:"), reason)
            self.assertEqual(capture.call_count, 2)
            self.assertIs(home_check.call_args.args[0], self.before)
            self.assertEqual(len(click.call_args_list), 5)
            self.assertIs(click.call_args_list[1].args[1], self.after)
            self.assertEqual(click.call_args_list[0].kwargs["key"], click.call_args_list[1].kwargs["key"])
            text = "魔兽追踪者" if mamono else "普通战斗"
            x, y, _, _ = next(e for e in self.entries[id(menu)] if e[2] == text)
            self.assertEqual(click.call_args_list[2].args[2], (x / 2304, y / 1296))

    def test_retry_limit_unknown_overlay_adjacent_and_late_destination(self):
        for name, count, success in (("season-entry-unchanged-home-20261202", 2, False),
                                     ("home-ad-visible-menu-20261126", 1, False),
                                     ("pass-task-claim-unchanged-2304x1296", 1, False),
                                     ("season-loading", 1, False), ("season-main", 1, True)):
            fresh = self.frames[name]
            logger = MagicMock()
            with self.subTest(name=name), patch.object(flow, "safe_capture_client", return_value=fresh), \
                    patch.object(season, "recognize_season_home", return_value=self.homes[id(self.before)]), \
                    patch.object(season, "click_ratio_logged") as click, \
                    patch.object(season, "wait_for_recognition", return_value=(False, self.before, {})):
                def enter():
                    return season._enter_season(
                        123, self.before, logger=logger, key="season_entry", label="main",
                        recognize=lambda im: (season.recognize_season_page(im)[0] == "main", {}),
                        balances=self.homes[id(self.before)][1]["balances"])
                if success:
                    self.assertIs(enter()[0], fresh)
                else:
                    with self.assertRaises(RuntimeError):
                        enter()
                self.assertEqual(click.call_count, count)
                if not success:
                    failure = next(c.kwargs for c in logger.event.call_args_list
                                   if c.kwargs["action"] == "season_entry_failed")
                    self.assertEqual(failure["outcome"], "source_unchanged" if count == 2 else "destination_unverified")

    def test_entry_network_loading_waits_without_another_input(self):
        with patch.object(season, "recognize_season_home", return_value=self.homes[id(self.before)]), \
                patch.object(flow, "safe_capture_client", return_value=self.after), \
                patch.object(flow, "classify_state", return_value=("loading", {})), \
                patch.object(flow.time, "monotonic", side_effect=[0, 1000]), \
                patch.object(flow.time, "sleep"), patch.object(season, "click_ratio_logged") as click:
            season._enter_season(
                123, self.before, logger=MagicMock(), key="entry", label="main",
                recognize=MagicMock(side_effect=[(False, {}), (True, {})]),
                balances=self.homes[id(self.before)][1]["balances"])
        click.assert_called_once()

    def test_fresh_home_still_requires_entry_and_unchanged_balances(self):
        valid = self.homes[id(self.before)]
        for fresh in ((False, {"error": "entry badge unverified"}),
                      (True, {"balances": (0, 120446695, 1233423)})):
            with patch.object(flow, "safe_capture_client", return_value=self.after), \
                    patch.object(season, "recognize_season_home", side_effect=[valid, fresh]), \
                    patch.object(season, "wait_for_recognition", return_value=(False, self.before, {})), \
                    patch.object(season, "click_ratio_logged") as click, \
                    self.assertRaises(RuntimeError):
                season._enter_season(123, self.before, logger=MagicMock(), key="entry", label="main",
                                     recognize=lambda _: (False, {}), balances=valid[1]["balances"])
            click.assert_called_once()

    def test_menu_click_requires_unique_current_text_inside_its_roi(self):
        box = (748, 1120, 878, 1180)
        for entries in ([], [(813, 1149, "普通战斗", .94)], [(813, 1149, "普通战斗", float("nan"))],
                        [(813, 1149, "普通战斗", .99)] * 2, [(813, 600, "普通战斗", .99)]):
            with self.assertRaises(RuntimeError):
                season._menu_target({"texts": entries}, "普通战斗", box)


if __name__ == "__main__":
    unittest.main()
