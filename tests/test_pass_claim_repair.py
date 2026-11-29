"""Replay retained claim evidence and verify the bounded real-input fallback."""
from __future__ import annotations

import sys
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import pass_rewards as passes
import reward_flow
import win32_windowpos_click as mouse

FIXTURES = Path(__file__).parent / "fixtures/recognition"


def entry(x=720, y=400):
    return {"text": "全部获得", "score": .99,
            "box": [[x, y], [x+80, y], [x+80, y+30], [x, y+30]]}


class PassClaimEvidenceTests(unittest.TestCase):
    def test_latest_failure_remains_failure_and_crop_finds_native_button(self):
        with Image.open(FIXTURES / "pass-task-retry-unchanged-2304x1296.png") as image:
            self.assertTrue(passes._confirm_pass_reward_page(image)[0])
            self.assertTrue(passes._confirm_pass_task_page(image)[0])
            self.assertFalse(passes._confirm_claim_effect(image)[0])
            target = passes._claim_all_target(image)
            x, y = passes.target_center(target, image)
            self.assertTrue(1670 < x*image.width < 1780)
            self.assertTrue(895 < y*image.height < 945)
            self.assertGreaterEqual(target["score"], .90)

    def test_overview_is_not_task_page_and_settlement_confirms_success(self):
        with Image.open(FIXTURES / "pass-overview-2304x1296.png") as image:
            self.assertTrue(passes._confirm_selected_pass_panel(image)[0])
            self.assertFalse(passes._confirm_pass_task_page(image)[0])
        with Image.open(FIXTURES / "pass-claim-settlement-2304x1296.png") as image:
            found, details = passes._confirm_claim_effect(image)
            self.assertTrue(found)
            self.assertTrue(details["reward_overlay"])


class ClaimTargetTests(unittest.TestCase):
    def test_crop_reread_remaps_boxes_and_deduplicates_overlap(self):
        image = Image.new("RGB", (1000, 600))
        # Both existing ROIs see the same button, in their own crop coordinates.
        with patch.object(passes, "read_controls", side_effect=[
            ({"claim": []}, []),
            ({"claim": [entry(166, 19)]}, []),
            ({"claim": [entry(129, -9)]}, []),
        ]):
            target = passes._claim_all_target(image)
        self.assertTrue(target["crop_reread"])
        self.assertEqual(target["box"][0], [720, 420])

    def test_missing_ambiguous_and_low_confidence_targets_stop_without_coordinates(self):
        image = Image.new("RGB", (1000, 600))
        with patch.object(passes, "read_controls", return_value=({"claim": []}, [])):
            with self.assertRaisesRegex(ValueError, "found 0"):
                passes._claim_all_target(image)
        with patch.object(passes, "read_controls", return_value=({"claim": [entry(), entry(770)]}, [])):
            with self.assertRaisesRegex(ValueError, "found 2"):
                passes._claim_all_target(image)
        weak = SimpleNamespace(boxes=np.asarray([entry()["box"]]), txts=["全部获得"], scores=[.89])
        with patch("activity_targets._ocr_engine", return_value=lambda _: weak):
            with self.assertRaisesRegex(ValueError, "found 0"):
                passes._claim_all_target(image)

    def test_overview_crop_reread_prevents_false_task_state(self):
        with patch.object(passes, "LabelRecognitionSession") as session, \
                patch.object(passes, "_recognize_label_groups", return_value=(
                    {"level_log": ["LEVEL"]}, {"level_log": ["LEVEL"]}, None)):
            session.return_value.recognize.return_value = ({}, {}, None)
            found, details = passes._confirm_selected_pass_panel(Image.new("RGB", (1000, 600)))
        self.assertTrue(found)
        self.assertTrue(details["crop_reread"])

    def test_ocr_error_cannot_establish_absent_overview(self):
        with patch.object(passes, "_confirm_selected_pass_panel", return_value=(False, {"error": "OCR failed"})), \
                patch.object(passes, "_confirm_claim_all", return_value=(True, {"available": True})):
            self.assertFalse(passes._confirm_pass_task_page(Image.new("RGB", (1000, 600)))[0])

    def test_unknown_source_or_settlement_never_sends_claim_input(self):
        for page, task, overlay in [(False, True, False), (True, False, False), (True, True, True)]:
            with self.subTest(page=page, task=task, overlay=overlay), ExitStack() as stack:
                stack.enter_context(patch.object(passes, "_confirm_pass_reward_page", return_value=(page, {})))
                stack.enter_context(patch.object(passes, "_confirm_pass_task_page", return_value=(task, {})))
                stack.enter_context(patch.object(passes, "_is_reward_overlay", return_value=(overlay, {})))
                click = stack.enter_context(patch.object(passes, "_click_logged"))
                ok, _, _ = passes._claim_task_rewards(123, Image.new("RGB", (1000, 600)),
                                                      logger=MagicMock(), label="test")
            self.assertFalse(ok)
            click.assert_not_called()

    def test_both_unsuccessful_backends_stop_after_one_retry(self):
        image = Image.new("RGB", (1000, 600))
        with patch.object(passes, "_confirm_pass_reward_page", return_value=(True, {})), \
                patch.object(passes, "_confirm_pass_task_page", return_value=(True, {})), \
                patch.object(passes, "_is_reward_overlay", return_value=(False, {})), \
                patch.object(passes, "_claim_all_target", side_effect=[entry(), entry(730)]), \
                patch.object(passes, "_capture_until", return_value=(False, image, {})), \
                patch.object(passes, "_click_logged") as click:
            ok, _, _ = passes._claim_task_rewards(123, image, logger=MagicMock(), label="test")
        self.assertFalse(ok)
        self.assertEqual([c.kwargs["foreground"] for c in click.call_args_list], [False, True])
        self.assertNotEqual(click.call_args_list[0].args[2], click.call_args_list[1].args[2])


class ForegroundClickTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.api = stack.enter_context(patch.object(mouse, "user32"))
        stack.enter_context(patch.object(mouse, "get_client_size", return_value=(2304, 1296)))
        stack.enter_context(patch.object(mouse.time, "sleep"))
        self.origins = stack.enter_context(patch.object(mouse, "_set_window_origin"))
        self.api.GetWindowRect.return_value = 1
        self.api.GetCursorPos.return_value = 1
        self.api.ClientToScreen.return_value = 1
        self.api.GetForegroundWindow.return_value = 123
        self.api.WindowFromPoint.return_value = 123
        self.api.IsChild.return_value = 0

        def to_screen(_hwnd, point):
            # Simulate translating a client larger than the desktop.
            if len(self.origins.call_args_list):
                point._obj.x -= 1714
                point._obj.y -= 918
            return 1

        self.api.ClientToScreen.side_effect = to_screen

    def test_real_click_restores_window_and_does_not_post_messages(self):
        mouse.click_client_foreground(123, 1714, 918)
        self.assertEqual([c.args[0] for c in self.api.mouse_event.call_args_list],
                         [mouse.MOUSEEVENTF_LEFTDOWN, mouse.MOUSEEVENTF_LEFTUP])
        self.api.PostMessageW.assert_not_called()
        self.api.SetCursorPos.assert_not_called()
        self.assertEqual(self.origins.call_args_list[-1].args, (123, 0, 0))

    def test_obstruction_foreground_denial_or_alignment_error_blocks_input(self):
        for failure in ("obstructed", "foreground", "alignment", "cursor"):
            with self.subTest(failure=failure):
                self.api.mouse_event.reset_mock()
                self.origins.reset_mock()
                self.api.WindowFromPoint.return_value = 999 if failure == "obstructed" else 123
                self.api.GetForegroundWindow.return_value = 999 if failure == "foreground" else 123
                self.api.ClientToScreen.return_value = 1
                saved = self.api.ClientToScreen.side_effect
                if failure == "alignment":
                    self.api.ClientToScreen.side_effect = lambda *_: 1
                if failure == "cursor":
                    def moved(_point):
                        _point._obj.x = 20 if len(self.origins.call_args_list) else 0
                        return 1
                    self.api.GetCursorPos.side_effect = moved
                with self.assertRaises(RuntimeError):
                    mouse.click_client_foreground(123, 1714, 918)
                self.api.mouse_event.assert_not_called()
                self.assertEqual(self.origins.call_args_list[-1].args, (123, 0, 0))
                self.api.ClientToScreen.side_effect = saved
                self.api.GetCursorPos.side_effect = None

    def test_lost_foreground_releases_button_and_restores_window(self):
        self.api.GetForegroundWindow.side_effect = [123, 999]
        with self.assertRaisesRegex(RuntimeError, "lost foreground"):
            mouse.click_client_foreground(123, 1714, 918)
        self.assertEqual([c.args[0] for c in self.api.mouse_event.call_args_list],
                         [mouse.MOUSEEVENTF_LEFTDOWN, mouse.MOUSEEVENTF_LEFTUP])
        self.assertEqual(self.origins.call_args_list[-1].args, (123, 0, 0))

    def test_shared_logger_dispatches_foreground_and_dry_run_has_no_input(self):
        with patch.object(reward_flow, "click_client_foreground") as real, \
                patch.object(reward_flow, "click_client") as message:
            logger = MagicMock()
            logger.next_click_index.return_value = 1
            for dry_run in (True, False):
                reward_flow.click_ratio_logged(123, Image.new("RGB", (1000, 600)), (.75, .7),
                                               key="claim", logger=logger,
                                               foreground=True, dry_run=dry_run)
                self.assertEqual(real.call_count, 0 if dry_run else 1)
        real.assert_called_once_with(123, 750, 420)
        message.assert_not_called()


if __name__ == "__main__":
    unittest.main()
