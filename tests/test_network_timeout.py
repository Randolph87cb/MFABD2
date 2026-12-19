from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import daily_automation as daily
import free_gacha as gacha
import game_text_recognition as text


class NetworkTimeoutTests(unittest.TestCase):
    def test_crop_must_resolve_the_notice_and_one_centered_high_confidence_button(self):
        image = Image.new("RGB", (1280, 720))
        session = text.LabelRecognitionSession(image)
        message = "连线请求超时，请检查网络连接状态。"
        header = [(.5, .24, "说明", .99), (.5, .47, message, .99)]
        confirm = (.52, .78, "确认", .99)

        def engine(frame):
            h, w = frame.shape[:2]
            boxes = [np.array([[x*w-5, y*h-5], [x*w+5, y*h-5],
                               [x*w+5, y*h+5], [x*w-5, y*h+5]]) for x, y, _, _ in rows]
            return SimpleNamespace(boxes=boxes, txts=[r[2] for r in rows], scores=[r[3] for r in rows])

        for rows, matched, actionable in (
            (header + [confirm], True, True),
            (header + [(.5, .78, "确认", .65)], True, False),
            (header + [(.7, .78, "确认", .99)], True, False),
            (header + [(.3, .78, "取消", .99), confirm], True, False),
            (header + [(.3, .78, "取消", .65), confirm], True, False),
            (header + [confirm, (.68, .78, "确认", .50)], True, False),
            (header + [confirm, confirm], True, False),
            (header[1:] + [confirm], True, False),
            ([header[0], (.5, .47, "是否继续？", .99), confirm], False, False),
        ):
            with (self.subTest(rows=rows), patch.object(session, "_load",
                       return_value=([(.5, .49, "说明连线请求超时")], None)),
                  patch.object(text, "_ocr_engine", return_value=engine)):
                found, details = text.recognize_network_timeout(image, session=session)
                self.assertEqual(found, matched)
                self.assertEqual("confirm" in details, actionable)
                if actionable:
                    self.assertAlmostEqual(details["confirm"][0], .505, delta=1 / image.width)
                    self.assertAlmostEqual(details["confirm"][1], .562, delta=1 / image.height)

    def test_confirmed_draw_never_replays_after_interruption(self):
        image = Image.new("RGB", (160, 90))
        for transition in (["network_timeout"], ["gacha_page", "network_timeout"],
                           ["loading", "network_timeout"], ["loading", "gacha_page"],
                           ["loading", "confirm_free_gacha"]):
            # The click helper also classifies its source before dispatch.
            states = ["confirm_free_gacha", "confirm_free_gacha", *transition]
            with (self.subTest(transition=transition), tempfile.TemporaryDirectory() as root,
                  patch("daily_settlement.batch_covers", return_value=False),
                  patch.object(gacha, "find_game_window", return_value=1),
                  patch.object(gacha, "safe_capture_client", return_value=image),
                  patch.object(gacha, "classify_state", side_effect=[(s, {}) for s in states]),
                  patch.object(gacha, "click_client") as click, patch("time.sleep")):
                result = gacha.run_free_gacha(targets=["costume"], timeout=60, interval=0,
                                              dry_run=False, test_mode=False, log_root=Path(root))
                self.assertEqual(result.state, transition[-1])
                self.assertIn(transition[-1], (Path(root) / "failure.txt").read_text("utf-8"))
                click.assert_called_once()

    def test_recovery_acknowledges_once_and_requires_a_fresh_home(self):
        image = Image.new("RGB", (1000, 500))
        notice = ("network_timeout", {"network_timeout_text": {"confirm": (.503, .564)}})
        for states, expected, count in (
            ([notice, ("loading", {}), ("gacha_page", {}), ("real_home", {})], True, 1),
            ([notice, notice], False, 1),
            ([("network_timeout", {"network_timeout_text": {}})], False, 0),
        ):
            with (self.subTest(states=states), tempfile.TemporaryDirectory() as root,
                  patch("open_game.find_game_window", return_value=1),
                  patch.object(daily, "safe_capture_client", return_value=image),
                  patch.object(daily, "classify_state", side_effect=states),
                  patch.object(daily, "recognize_settlement_page", return_value=("unknown", {})),
                  patch.object(daily, "recognize_activity_navigation", return_value=(False, {})),
                  patch.object(daily, "_confirm_pass_reward_page", return_value=(False, {})),
                  patch.object(daily, "click_with_fixed_retry",
                               return_value=(True, "real_home", image, "back")) as back,
                  patch.object(daily, "click_client") as click, patch("time.sleep")):
                ok, reason = daily.ensure_home(timeout=60, log_root=Path(root))
                self.assertEqual(ok, expected, reason)
                self.assertEqual(click.call_count, count)
                if count:
                    click.assert_called_once_with(1, 503, 282)
                if expected:
                    self.assertEqual(back.call_args.args[2], "result_back")
                else:
                    back.assert_not_called()
