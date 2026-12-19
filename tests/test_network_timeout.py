from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import daily_automation as daily
import daily_settlement as settlement
import free_gacha as gacha
import game_text_recognition as text
import reward_flow as flow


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

    def test_settlement_entry_loading_then_timeout_stops_without_navigation_retry(self):
        image = Image.new("RGB", (160, 90))
        logger = MagicMock()
        notice = {"network_timeout_text": {"confirm": (.5, .56)}}
        with (patch.object(settlement, "safe_capture_client", return_value=image),
              patch.object(settlement, "recognize_settlement_page",
                           return_value=("unknown", {"error": "settlement title missing"})),
              patch.object(settlement, "prepare_actionable_home", return_value=(True, image, "home")),
              patch.object(settlement, "_crop_text", return_value="每日结算"),
              patch.object(flow, "safe_capture_client", side_effect=[image, image]) as capture,
              patch.object(flow, "classify_state", side_effect=[("loading", {}), ("network_timeout", notice)]),
              patch.object(flow, "click_ratio_logged") as click, patch("time.sleep")):
            with self.assertRaisesRegex(RuntimeError, "daily-settlement entry.*network_timeout"):
                settlement._open(1, logger)
            click.assert_called_once()
            self.assertEqual(click.call_args.kwargs["key"], "daily_settlement_entry")
            self.assertEqual(capture.call_count, 2)
            self.assertEqual(logger.event.call_args.kwargs["details"]["network_timeout_text"],
                             notice["network_timeout_text"])

    def test_restaurant_timeout_does_not_retry_the_arrow(self):
        image = Image.new("RGB", (160, 90))
        details = {"resources": ("100", "0/180", "0/60")}
        with (tempfile.TemporaryDirectory() as root,
              patch.object(settlement, "find_game_window", return_value=1),
              patch.object(settlement, "_open", return_value=(image, details)),
              patch.object(settlement, "_restaurant_link", return_value=(image, details, 735)),
              patch.object(settlement, "_click") as click,
              patch.object(settlement, "safe_capture_client") as retry,
              patch("restaurant_decor.recognize_decor_balance", return_value=(None, {})),
              patch.object(flow, "safe_capture_client", side_effect=[image]),
              patch.object(flow, "classify_state", return_value=("network_timeout", {"network_timeout_text": {}}))):
            ok, reason = settlement.enter_settlement_restaurant(dry_run=False, log_root=Path(root))
            self.assertFalse(ok)
            self.assertIn("network_timeout", reason)
            click.assert_called_once()
            retry.assert_not_called()

    def test_timeout_on_fresh_retry_source_is_preserved(self):
        image = Image.new("RGB", (160, 90))
        click = MagicMock()
        with (patch.object(flow, "safe_capture_client", return_value=image),
              patch.object(flow, "_recognize_actionable_home", return_value=(False, {"state": "network_timeout"}))):
            ok, _, details = flow.navigate_from_home(
                1, image, (.1, .2), key="entry", label="destination", logger=MagicMock(),
                recognize=lambda _: (False, {}), click=click, wait=MagicMock(return_value=(False, image, {})))
        self.assertFalse(ok)
        self.assertEqual(details["state"], "network_timeout")
        click.assert_called_once()

    def test_recovery_observes_fade_then_returns_from_verified_settlement_only(self):
        image = Image.new("RGB", (160, 90))
        notice = ("network_timeout", {"network_timeout_text": {"confirm": (.5, .56)}})
        fading = ("network_timeout", {"network_timeout_text": {}})
        with (tempfile.TemporaryDirectory() as root, patch("open_game.find_game_window", return_value=1),
              patch.object(daily, "safe_capture_client", return_value=image),
              patch.object(daily, "classify_state", side_effect=[notice, notice, fading, ("loading", {}), ("unknown", {})]),
              patch.object(daily, "recognize_settlement_page", side_effect=[("unknown", {}), ("daily", {})]),
              patch.object(daily, "recognize_activity_navigation", return_value=(False, {})),
              patch.object(daily, "return_from_settlement", return_value=(True, "home")) as back,
              patch.object(daily, "click_client") as click, patch("time.sleep")):
            self.assertTrue(daily.ensure_home(timeout=60, log_root=Path(root))[0])
            click.assert_called_once()
            back.assert_called_once()

    def test_recovery_acknowledges_once_and_requires_a_fresh_home(self):
        image = Image.new("RGB", (1000, 500))
        notice = ("network_timeout", {"network_timeout_text": {"confirm": (.503, .564)}})
        for states, expected, count in (
            ([notice, ("loading", {}), ("gacha_page", {}), ("real_home", {})], True, 1),
            ([notice] * 7, False, 1),
            ([("network_timeout", {"network_timeout_text": {}})], False, 0),
        ):
            clock = [0.0]
            with (self.subTest(states=states), tempfile.TemporaryDirectory() as root,
                  patch("open_game.find_game_window", return_value=1),
                  patch.object(daily, "safe_capture_client", return_value=image),
                  patch.object(daily, "classify_state", side_effect=states),
                  patch.object(daily, "recognize_settlement_page", return_value=("unknown", {})),
                  patch.object(daily, "recognize_activity_navigation", return_value=(False, {})),
                  patch.object(daily, "_confirm_pass_reward_page", return_value=(False, {})),
                  patch.object(daily, "click_with_fixed_retry",
                               return_value=(True, "real_home", image, "back")) as back,
                  patch.object(daily, "click_client") as click,
                  patch("time.monotonic", side_effect=lambda: clock[0]),
                  patch("time.sleep", side_effect=lambda delay: clock.__setitem__(0, clock[0] + delay))):
                ok, reason = daily.ensure_home(timeout=60, log_root=Path(root))
                self.assertEqual(ok, expected, reason)
                self.assertEqual(click.call_count, count)
                if count:
                    click.assert_called_once_with(1, 503, 282)
                if expected:
                    self.assertEqual(back.call_args.args[2], "result_back")
                else:
                    back.assert_not_called()
                    if count:
                        self.assertIn("persisted after acknowledgement", reason)
                        self.assertEqual(clock[0], 20)
