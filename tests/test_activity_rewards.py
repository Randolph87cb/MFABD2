from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, call, patch

from PIL import Image, ImageDraw


TOOLS_DIR = Path(__file__).resolve().parents[1] / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import activity_rewards


def _bottom_activity_view(background="black", *, offset=0):
    image = Image.new("RGB", (2304, 1296), background)
    draw = ImageDraw.Draw(image)
    for top in (748, 875):
        draw.rectangle((386, top + offset, 627, min(979, top + 104 + offset)), fill="#4194bc")
    return image


def _roulette_controls(size):
    # Simulate a current OCR box; handler tests verify input/settlement behavior.
    w,h=size
    entry={"text":"旋转1次", "box":[[w*.64,h*.69],[w*.68,h*.69],[w*.68,h*.73],[w*.64,h*.73]]}
    return {"free_roulette":["1次免费"],"token_roulette":["旋转1次"]}, {
        "available":True,"anchors":{"free_roulette":[entry],"token_roulette":[entry]}}


class ActivityDispatchTests(unittest.TestCase):
    def test_activity_list_end_requires_unique_complete_bottom_caption(self) -> None:
        image = _bottom_activity_view()
        for labels, expected in (
            ([(.62, "登录活动")], False),
            ([(.62, "登录活动"), (.75, "D-3")], False),
            ([(.743, "登录活动1+1")], False),
            ([(.743, "登录活动"), (.746, "其他活动")], False),
            ([(.743, "登录活动")], True),
            ([(.744, "登录加成")], True),
            ([(.743, "Pickup活动任务")], True),
            ([(.743, "Pickup活动任务1+1")], False),
        ):
            with self.subTest(labels=labels):
                def read_texts(frame, region):
                    _, top, _, height = region
                    return [text for y, text in labels if top <= y <= top + height], {}

                with patch.object(activity_rewards, "_read_texts_at", side_effect=read_texts):
                    self.assertFalse(activity_rewards._activity_list_at_end(image)[0])
                    self.assertEqual(activity_rewards._activity_list_at_end(image, unchanged_from=image)[0], expected)

    def test_bottom_caption_cannot_complete_a_clipped_card(self) -> None:
        bottom = _bottom_activity_view()
        clipped = _bottom_activity_view(offset=55)
        with patch.object(activity_rewards, "_read_texts_at", return_value=(["Pickup活动任务"], {})):
            self.assertFalse(activity_rewards._activity_list_at_end(clipped, unchanged_from=clipped)[0])
            self.assertFalse(activity_rewards._activity_list_at_end(bottom, unchanged_from=clipped)[0])
            self.assertTrue(activity_rewards._activity_list_at_end(bottom, unchanged_from=bottom)[0])

    def test_clipped_marked_card_is_scrolled_before_selection(self) -> None:
        path = Path(__file__).parent / "fixtures/recognition/activity-clipped-marked-card-2304x1296.png"
        with Image.open(path) as image:
            badges = activity_rewards.find_red_exclamation_badges(image, activity_rewards.ACTIVITY_LIST_BADGE_REGION)
            self.assertEqual(len(badges), 1)
            self.assertEqual(activity_rewards._visible_activity_badges(badges), [])
        self.assertEqual(len(activity_rewards._visible_activity_badges([{"center": (.266, .344)}])), 1)

    def test_activity_badge_region_covers_current_list_edge(self) -> None:
        image = Image.new("RGB", (1000, 600))
        draw = ImageDraw.Draw(image)
        center_x, center_y = 266, 401
        radius = 7
        draw.polygon(
            (
                (center_x, center_y - radius),
                (center_x + radius, center_y),
                (center_x, center_y + radius),
                (center_x - radius, center_y),
            ),
            fill=(220, 25, 45),
        )
        draw.rectangle((center_x, center_y - 3, center_x, center_y), fill="white")
        draw.point((center_x, center_y + 3), fill="white")

        badges = activity_rewards.find_red_exclamation_badges(
            image,
            activity_rewards.ACTIVITY_LIST_BADGE_REGION,
        )

        self.assertEqual(len(badges), 1)

    def test_unselected_activity_badge_accepts_antialiased_flat_tip(self) -> None:
        image = Image.new("RGB", (1000, 600), color=(18, 20, 24))
        draw = ImageDraw.Draw(image)
        center_x, center_y = 266, 401
        draw.polygon(
            (
                (center_x, center_y - 10),
                (center_x + 10, center_y),
                (center_x + 4, center_y + 10),
                (center_x - 3, center_y + 10),
                (center_x - 10, center_y),
            ),
            fill=(220, 25, 45),
        )
        draw.rectangle((center_x, center_y - 4, center_x, center_y + 1), fill="white")
        draw.point((center_x, center_y + 4), fill="white")

        badges = activity_rewards.find_red_exclamation_badges(
            image,
            activity_rewards.ACTIVITY_LIST_BADGE_REGION,
        )

        self.assertEqual(len(badges), 1)

    def test_fixed_coordinates_use_reference_canvas_and_calibrated_scroll(self) -> None:
        self.assertEqual(activity_rewards.HOME_ACTIVITY_POINT, (0.467, 0.925))
        self.assertEqual(
            activity_rewards.ACTIVITY_PAGE_REGION,
            (108 / 1280, 110 / 720, 529 / 1280, 483 / 720),
        )
        self.assertEqual(
            activity_rewards.TOKEN_CONFIRM_POINT,
            ((665 + 85 / 2) / 1280, (403 + 29 / 2) / 720),
        )
        self.assertEqual(
            activity_rewards.TOKEN_EXCHANGE_REGION,
            (0.290, 0.660, 0.115, 0.100),
        )
        self.assertEqual(
            activity_rewards.PUZZLE_UNLOCK_REGION,
            (930 / 1280, 475 / 720, 120 / 1280, 49 / 720),
        )
        self.assertEqual(
            activity_rewards.PUZZLE_UNLOCK_POINT,
            ((930 + 120 / 2) / 1280, (475 + 49 / 2) / 720),
        )
        self.assertAlmostEqual(activity_rewards.TOKEN_EXCHANGE_POINT[0], 0.3475)
        self.assertAlmostEqual(activity_rewards.TOKEN_EXCHANGE_POINT[1], 0.7100)
        self.assertAlmostEqual(activity_rewards.TOKEN_EXCHANGE_BATCH_POINT[0], 0.4625)
        self.assertAlmostEqual(activity_rewards.TOKEN_EXCHANGE_BATCH_POINT[1], 0.7100)
        self.assertLessEqual(
            activity_rewards.TOKEN_EXCHANGE_REGION[0]
            + activity_rewards.TOKEN_EXCHANGE_REGION[2],
            0.405,
        )
        self.assertEqual(
            activity_rewards.SCROLL_BEGIN,
            (0.175, 0.700),
        )
        self.assertEqual(activity_rewards.SCROLL_END, (0.175, 0.280))
        self.assertEqual(
            activity_rewards.CLOTHING_OPEN_POINT,
            (1047 / 1280, 204 / 720),
        )
        self.assertEqual(activity_rewards.REGULAR_CLAIM_POINT, (0.773, 0.717))
        claim_x, claim_y = activity_rewards.REGULAR_CLAIM_POINT
        region_x, region_y, region_width, region_height = (
            activity_rewards.REGULAR_CLAIM_REGION
        )
        self.assertLessEqual(region_x, claim_x)
        self.assertLessEqual(claim_x, region_x + region_width)
        self.assertLessEqual(region_y, claim_y)
        self.assertLessEqual(claim_y, region_y + region_height)
        expected_switch = (
            (1076 + 11 / 2 + 10) / 1280,
            (534 + 13 / 2 + 4) / 720,
        )
        for actual, expected in zip(activity_rewards.DICE_SWITCH_POINT, expected_switch):
            self.assertAlmostEqual(actual, expected)

    def test_dispatches_every_supported_activity_layout(self) -> None:
        cases = {
            "regular_claim": "regular",
            "token_exchange": "token_exchange",
            "dice_auto": "dice_auto",
            "puzzle_unlock": "puzzle",
            "bingo_unlock": "bingo",
            "free_roulette": "free_roulette",
            "token_roulette": "token_roulette",
            "clothing_offer": "free_clothing",
            "clothing_claim_now": "free_clothing_style_1",
            "clothing_button": "free_clothing_style_2",
            "paid_free": "paid_diamonds",
        }
        for group, expected in cases.items():
            with self.subTest(group=group):
                self.assertEqual(
                    activity_rewards.classify_activity_from_matches({group: ["matched"]}),
                    expected,
                )

    def test_regular_claim_beats_broad_free_clothing_copy(self) -> None:
        self.assertEqual(
            activity_rewards.classify_activity_from_matches(
                {
                    "regular_claim": ["全部领取"],
                    "clothing_offer": ["+5强化"],
                }
            ),
            "regular",
        )

    def test_purchase_without_free_offer_is_unsafe_not_unknown(self) -> None:
        kind = activity_rewards.classify_activity_from_matches(
            {"paid_purchase": ["购买"]}
        )
        self.assertEqual(kind, "unsafe_paid")

    def test_paid_confirmation_requires_exact_labels_from_one_ocr_frame(self) -> None:
        exact_details = {
            "texts": {"paid_free": ["免费1次"], "paid_purchase": ["购买"]}
        }
        self.assertTrue(
            activity_rewards.paid_confirmation_is_safe(
                {"paid_free": ["免费1次"], "paid_purchase": ["购买"]},
                exact_details,
            )
        )
        for matches in (
            {},
            {"paid_free": ["免费1次"]},
            {"paid_purchase": ["购买"]},
        ):
            with self.subTest(matches=matches):
                self.assertFalse(
                    activity_rewards.paid_confirmation_is_safe(matches, exact_details)
                )
        self.assertFalse(
            activity_rewards.paid_confirmation_is_safe(
                {"paid_free": ["免费1次"], "paid_purchase": ["购买"]},
                {"texts": {"paid_free": ["付费1次"], "paid_purchase": ["购买"]}},
            )
        )

    def test_paid_offer_requires_exact_free_text_before_opening(self) -> None:
        self.assertTrue(
            activity_rewards.paid_free_offer_is_safe(
                {"paid_free": ["免费1次"]},
                {"texts": {"paid_free": ["免费1次"]}},
            )
        )
        self.assertFalse(
            activity_rewards.paid_free_offer_is_safe(
                {"paid_free": ["付费1次"]},
                {"texts": {"paid_free": ["付费1次"]}},
            )
        )


class ActivityPaidSafetyTests(unittest.TestCase):
    @patch("activity_rewards.click_ratio_logged")
    @patch("activity_rewards.recognize_activity_controls")
    def test_fuzzy_paid_offer_match_does_not_click_the_opener(
        self,
        recognize: MagicMock,
        click: MagicMock,
    ) -> None:
        image = Image.new("RGB", (1200, 675))
        recognize.return_value = (
            {"paid_free": ["免费1次"]},
            {"available": True, "texts": {"paid_free": ["付费1次"]}},
        )

        ok, _image, reason = activity_rewards._handle_paid_diamonds(
            123,
            image,
            logger=MagicMock(),
            dry_run=False,
        )

        self.assertFalse(ok)
        self.assertIn("offer was not clicked", reason)
        click.assert_not_called()

    @patch("activity_rewards._click_then_return")
    @patch("activity_rewards.recognize_activity_controls")
    @patch("activity_rewards._wait_for_image")
    @patch("activity_rewards.click_ratio_logged")
    def test_safe_paid_confirmation_clicks_purchase(
        self,
        click: MagicMock,
        wait: MagicMock,
        recognize: MagicMock,
        click_then_return: MagicMock,
    ) -> None:
        image = Image.new("RGB", (1200, 675))
        wait.return_value = (True, image)
        recognize.return_value = (
            {"paid_free": ["免费1次"], "paid_purchase": ["购买"]},
            {
                "available": True,
                "texts": {"paid_free": ["免费1次"], "paid_purchase": ["购买"]},
            },
        )
        click_then_return.return_value = (True, image, "closed")

        ok, _image, _reason = activity_rewards._handle_paid_diamonds(
            123,
            image,
            logger=MagicMock(),
            dry_run=False,
        )

        self.assertTrue(ok)
        click.assert_not_called()
        click_then_return.assert_called_once()
        self.assertEqual(
            click_then_return.call_args.kwargs["key"],
            "activity_paid_free_confirm",
        )

    @patch("activity_rewards._click_then_return")
    @patch("activity_rewards.recognize_activity_controls")
    @patch("activity_rewards._wait_for_image")
    @patch("activity_rewards.click_ratio_logged")
    def test_ambiguous_paid_confirmation_never_clicks_purchase(
        self,
        click: MagicMock,
        wait: MagicMock,
        recognize: MagicMock,
        click_then_return: MagicMock,
    ) -> None:
        image = Image.new("RGB", (1200, 675))
        wait.return_value = (True, image)
        recognize.side_effect = [
            (
                {"paid_free": ["免费1次"]},
                {"available": True, "texts": {"paid_free": ["免费1次"]}},
            ),
            (
                {"paid_purchase": ["购买"]},
                {"available": True, "texts": {"paid_purchase": ["购买"]}},
            ),
        ]

        ok, _image, reason = activity_rewards._handle_paid_diamonds(
            123,
            image,
            logger=MagicMock(),
            dry_run=False,
        )

        self.assertFalse(ok)
        self.assertIn("purchase was not clicked", reason)
        # The only click is the harmless free-offer opener; the purchase helper
        # is never reached when the same-frame proof is incomplete.
        click.assert_called_once()
        click_then_return.assert_not_called()

    @patch("activity_rewards.click_ratio_logged")
    def test_ordinary_paid_state_stops_without_any_click(self, click: MagicMock) -> None:
        image = Image.new("RGB", (1200, 675))
        ok, _image, reason = activity_rewards._handle_activity(
            "unsafe_paid",
            123,
            image,
            logger=MagicMock(),
            dry_run=False,
        )
        self.assertFalse(ok)
        self.assertIn("purchase was not clicked", reason)
        click.assert_not_called()


class ActivitySettlementTests(unittest.TestCase):
    def test_single_roulette_click_hits_recorded_button_interior(self) -> None:
        # Native 2304x1296 failure capture: the old (1521, 960) click hit the
        # lower price strip. Keep the input in the central button interior.
        for kind in ("free_roulette", "token_roulette"):
            for size in ((2304, 1296), (3421, 1927)):
                with (
                    self.subTest(kind=kind, size=size),
                    patch("reward_flow.click_client") as click,
                    patch("activity_rewards.recognize_activity_controls", return_value=_roulette_controls(size)),
                    patch("activity_rewards._activity_token_balance", return_value=(1, {})),
                    patch("activity_rewards._wait_for_image", return_value=(True, Image.new("RGB", size))),
                    patch("activity_rewards._return_to_activity_index", return_value=(True, None, "returned")),
                ):
                    image = Image.new("RGB", size)
                    ok, _image, reason = activity_rewards._handle_activity(
                        kind, 123, image,
                        logger=MagicMock(next_click_index=MagicMock(return_value=1)),
                        dry_run=False,
                    )
                    self.assertTrue(ok, reason)
                    click.assert_called_once()
                    hwnd, x, y = click.call_args.args
                    self.assertEqual(hwnd, 123)
                    scale_x, scale_y = size[0] / 2304, size[1] / 1296
                    self.assertTrue(1440 * scale_x <= x <= 1610 * scale_x, (x, y))
                    self.assertTrue(900 * scale_y <= y <= 940 * scale_y, (x, y))

    def test_free_roulette_timeout_does_not_replay_the_spin(self) -> None:
        image = Image.new("RGB", (2304, 1296))
        with (
            patch("reward_flow.click_client") as click,
            patch("activity_rewards.recognize_activity_controls", return_value=_roulette_controls(image.size)),
            patch("activity_rewards._wait_for_image", return_value=(False, image)),
            patch("activity_rewards._return_to_activity_index") as return_index,
        ):
            ok, _image, reason = activity_rewards._handle_activity(
                "free_roulette", 123, image,
                logger=MagicMock(next_click_index=MagicMock(return_value=1)),
                dry_run=False,
            )
        self.assertFalse(ok)
        self.assertIn("点击未确认生效", reason)
        click.assert_called_once()
        return_index.assert_not_called()

    def test_free_roulette_dry_run_does_not_send_input_or_wait(self) -> None:
        image = Image.new("RGB", (2304, 1296))
        with (
            patch("reward_flow.click_client") as click,
            patch("activity_rewards.recognize_activity_controls", return_value=_roulette_controls(image.size)),
            patch("activity_rewards._wait_for_image") as wait,
        ):
            ok, _image, reason = activity_rewards._handle_activity(
                "free_roulette", 123, image,
                logger=MagicMock(next_click_index=MagicMock(return_value=1)),
                dry_run=True,
            )
        self.assertTrue(ok, reason)
        click.assert_not_called()
        wait.assert_not_called()

    def test_bingo_direct_exchange_has_verified_cost_and_never_retries(self) -> None:
        fixture = Path(__file__).parent / "fixtures/recognition/activity-bingo-exchange-unchanged-2304x1296.png"
        with Image.open(fixture) as source, tempfile.TemporaryDirectory() as temporary:
            image = source.convert("RGB")
            root = Path(temporary)
            logger = activity_rewards.RunLogger(root / "log")
            offer = activity_rewards._exchange_cost(image, "token_exchange_batch", require_stock=True)
            self.assertEqual(offer[:2], (15, 15))
            with (
                patch.object(activity_rewards, "EXCHANGE_STATE_ROOT", root / "state"),
                patch.object(activity_rewards, "safe_capture_client", return_value=image),
                patch.object(activity_rewards, "_wait_for_image", return_value=(False, image)),
                patch.object(activity_rewards, "click_ratio_logged") as click,
            ):
                ok, _, reason = activity_rewards._handle_token_exchange(123, image, logger=logger, dry_run=False)
                self.assertFalse(ok, reason)
                self.assertTrue(reason.startswith(activity_rewards.ReceiptBlocked.prefix))
                self.assertFalse(activity_rewards._handle_token_exchange(123, image, logger=logger, dry_run=False)[0])
                click.assert_called_once()

    def test_conflicting_source_price_and_unknown_balance_send_no_input(self) -> None:
        image = Image.new("RGB", (1280, 720))
        for balance, readings in ((None, []), (0, []), (15, [(10, 15, (100, 195), (.4, .7)),
                                                         (11, 15, (100, 195), (.4, .7))])):
            with (
                self.subTest(balance=balance),
                patch.object(activity_rewards, "_pending_exchange", return_value=(None, None)),
                patch.object(activity_rewards, "_exchange_remaining", return_value=((100, 195), {})),
                patch.object(activity_rewards, "_activity_token_balance", return_value=(balance, {})),
                patch.object(activity_rewards, "_exchange_cost", side_effect=readings),
                patch.object(activity_rewards, "safe_capture_client", return_value=image),
                patch.object(activity_rewards, "click_ratio_logged") as click,
            ):
                self.assertFalse(activity_rewards._handle_token_exchange(123, image, logger=MagicMock(), dry_run=False)[0])
                click.assert_not_called()

    def test_direct_reward_and_dialog_share_the_original_reservation(self) -> None:
        image = Image.new("RGB", (1280, 720))
        for reward in (False, True):
            with self.subTest(reward=reward), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                logger = activity_rewards.RunLogger(root / "log")
                with (
                    patch.object(activity_rewards, "EXCHANGE_STATE_ROOT", root / "state"),
                    patch.object(activity_rewards, "_exchange_remaining", return_value=((100, 195), {})),
                    patch.object(activity_rewards, "_activity_token_balance", return_value=(10, {})),
                    patch.object(activity_rewards, "_exchange_cost", return_value=(10, 10, (100, 195), (.46, .69))),
                    patch.object(activity_rewards, "_exchange_end_day", return_value=None),
                    patch.object(activity_rewards, "safe_capture_client", return_value=image),
                    patch.object(activity_rewards, "_wait_for_image", return_value=(True, image)),
                    patch.object(activity_rewards, "recognize_reward_overlay_labels", return_value=(reward, {})),
                    patch.object(activity_rewards, "click_ratio_logged") as click,
                    patch.object(activity_rewards, "_confirm_token_exchange", return_value=(True, image, "confirmed")) as confirm,
                    patch.object(activity_rewards, "_accept_exchange_reward", return_value=(True, image, "reward")) as direct,
                ):
                    ok, _, reason = activity_rewards._handle_token_exchange(123, image, logger=logger, dry_run=False)
                self.assertTrue(ok, reason)
                click.assert_called_once()
                pending = root / "state" / "pending.json"
                self.assertTrue(pending.is_file())
                target = direct if reward else confirm
                self.assertIn(pending, target.call_args.args)
                self.assertEqual(confirm.called, not reward)
                self.assertEqual(direct.called, reward)

    @patch("activity_rewards._click_then_return")
    @patch("activity_rewards._read_texts_at", return_value=(["25"], {"available": True}))
    def test_roulette_uses_ten_spin_when_balance_allows_it(
        self,
        _read: MagicMock,
        click_then_return: MagicMock,
    ) -> None:
        image = Image.new("RGB", (1280, 720))
        click_then_return.return_value = (True, image, "done")
        ok, _image, _reason = activity_rewards._handle_token_roulette(
            123, image, logger=MagicMock(), dry_run=False
        )
        self.assertTrue(ok)
        self.assertEqual(
            click_then_return.call_args.args[2],
            activity_rewards.TOKEN_ROULETTE_TEN_POINT,
        )

    @patch("activity_rewards._click_then_return")
    @patch("activity_rewards._read_texts_at", return_value=(["1"], {"available": True}))
    def test_roulette_uses_single_spin_for_remaining_tokens(
        self,
        _read: MagicMock,
        click_then_return: MagicMock,
    ) -> None:
        image = Image.new("RGB", (1280, 720))
        click_then_return.return_value = (True, image, "done")
        ok, _image, _reason = activity_rewards._handle_token_roulette(
            123, image, logger=MagicMock(), dry_run=False
        )
        self.assertTrue(ok)
        self.assertEqual(
            click_then_return.call_args.args[2],
            activity_rewards.TOKEN_ROULETTE_POINT,
        )

    @patch("activity_rewards._click_then_return")
    @patch("activity_rewards._read_texts_at", return_value=([], {"available": True}))
    def test_roulette_unreadable_balance_only_attempts_single_spin(
        self,
        _read: MagicMock,
        click_then_return: MagicMock,
    ) -> None:
        image = Image.new("RGB", (1280, 720))
        click_then_return.return_value = (True, image, "done")
        ok, _image, _reason = activity_rewards._handle_token_roulette(
            123, image, logger=MagicMock(), dry_run=False
        )
        self.assertTrue(ok)
        self.assertEqual(
            click_then_return.call_args.args[2],
            activity_rewards.TOKEN_ROULETTE_POINT,
        )
        self.assertIn("balance_unreadable", click_then_return.call_args.kwargs["key"])

    @patch("activity_rewards._wait_for_image")
    @patch("activity_rewards.click_ratio_logged")
    @patch("activity_rewards.recognize_reward_overlay_labels")
    def test_reward_settlement_is_closed_and_bounded(
        self,
        recognize_overlay: MagicMock,
        click: MagicMock,
        wait: MagicMock,
    ) -> None:
        image = Image.new("RGB", (1200, 675))
        recognize_overlay.side_effect = [
            (True, {"header": "reward"}),
            (False, {}),
        ]
        wait.return_value = (True, image)

        ok, _image, reason = activity_rewards._dismiss_settlements(
            123,
            image,
            logger=MagicMock(),
            dry_run=False,
        )

        self.assertTrue(ok)
        self.assertEqual(reason, "closed 1 settlements")
        click.assert_called_once()

    @patch("activity_rewards._wait_for_image", return_value=(False, Image.new("RGB", (1200, 675))))
    @patch("activity_rewards.click_ratio_logged")
    @patch("activity_rewards.recognize_reward_overlay_labels", return_value=(True, {}))
    def test_reward_settlement_has_single_step_timeout(
        self,
        _recognize_overlay: MagicMock,
        _click: MagicMock,
        _wait: MagicMock,
    ) -> None:
        ok, _image, reason = activity_rewards._dismiss_settlements(
            123,
            Image.new("RGB", (1200, 675)),
            logger=MagicMock(),
            dry_run=False,
        )
        self.assertFalse(ok)
        self.assertIn("timeout", reason)

    @patch("activity_rewards._wait_for_image")
    @patch("activity_rewards.click_ratio_logged")
    @patch("activity_rewards.recognize_reward_overlay_labels")
    def test_reward_settlement_retries_one_dropped_click(
        self,
        recognize_overlay: MagicMock,
        click: MagicMock,
        wait: MagicMock,
    ) -> None:
        image = Image.new("RGB", (1200, 675))
        recognize_overlay.side_effect = [
            (True, {"header": "reward"}),
            (True, {"header": "reward"}),
            (False, {}),
        ]
        wait.side_effect = [(False, image), (True, image)]

        ok, _image, reason = activity_rewards._dismiss_settlements(
            123,
            image,
            logger=MagicMock(),
            dry_run=False,
        )

        self.assertTrue(ok, reason)
        self.assertEqual(click.call_count, 2)


class ActivityDiceTests(unittest.TestCase):
    @patch("activity_rewards._wait_for_image")
    @patch("activity_rewards.click_ratio_logged")
    def test_unknown_dice_switch_stops_without_clicking_switch(
        self,
        click: MagicMock,
        wait: MagicMock,
    ) -> None:
        image = Image.new("RGB", (1280, 720))
        wait.return_value = (False, image)

        ok, _image, reason = activity_rewards._handle_dice_auto(
            123, image, logger=MagicMock(), dry_run=False
        )

        self.assertFalse(ok)
        self.assertIn("switch was not clicked", reason)
        self.assertEqual(click.call_count, 1)
        self.assertEqual(click.call_args.kwargs["key"], "activity_dice_auto")

    @patch("activity_rewards._return_to_activity_index")
    @patch("activity_rewards._dice_switch_state", return_value=("off", {}))
    @patch("activity_rewards._wait_for_image")
    @patch("activity_rewards.click_ratio_logged")
    @patch("activity_rewards.time.sleep")
    def test_ocr_confirmed_off_dice_switch_is_enabled_then_waited(
        self,
        _sleep: MagicMock,
        click: MagicMock,
        wait: MagicMock,
        _switch_state: MagicMock,
        return_index: MagicMock,
    ) -> None:
        image = Image.new("RGB", (1280, 720))
        wait.side_effect = [(True, image), (True, image), (True, image)]
        return_index.return_value = (True, image, "returned")

        ok, _image, _reason = activity_rewards._handle_dice_auto(
            123, image, logger=MagicMock(), dry_run=False
        )

        self.assertTrue(ok)
        self.assertEqual(
            [entry.kwargs["key"] for entry in click.call_args_list],
            ["activity_dice_auto", "activity_dice_switch_on"],
        )
        self.assertEqual(wait.call_count, 3)
        return_index.assert_called_once()


class ActivityOcrTransitionTests(unittest.TestCase):
    def test_stylized_harvest_title_uses_detail_progress_fallback(self) -> None:
        before = [
            "强化信实之翼服装2／3",
            "请强化Pickup服装3次。",
            "强化信实之翼服装2／4",
        ]
        after = [
            "每日登录1 / 1",
            "请每天登录游戏。",
            "Hanest",
            "结算格鲁菲餐厅营业额1 / 1",
        ]

        self.assertFalse(
            activity_rewards._activity_identity_matches(
                ["Moon", "活动任务"],
                after,
            )
        )
        self.assertTrue(activity_rewards._activity_detail_progressed(before, after))
        self.assertFalse(activity_rewards._activity_detail_progressed(before, before))

    def test_generic_pickup_task_identity_matches_specific_task_copy(self) -> None:
        self.assertTrue(
            activity_rewards._activity_identity_matches(
                ["Pickup活动任务"],
                [
                    "进行无限宇宙之全一·山城恋Pickup抽抽乐1/1",
                    "请获取Pickup服装。",
                ],
            )
        )

    def test_known_short_roulette_identity_matches_detail_title(self) -> None:
        self.assertTrue(
            activity_rewards._activity_identity_matches(
                ["转盘"],
                ["魔防队七番组特别转盘活动"],
            )
        )

    @patch("activity_rewards._read_texts_at", return_value=(["转盘"], {"available": True}))
    def test_card_identity_is_read_below_top_right_badge(self, read: MagicMock) -> None:
        badge = {"center": (0.266, 0.669)}
        texts, _details = activity_rewards._read_activity_card_identity(
            Image.new("RGB", (1280, 720)),
            badge,
        )
        region = read.call_args.args[1]
        self.assertEqual(texts, ["转盘"])
        self.assertGreater(region[1], badge["center"][1])

    @patch("activity_rewards._read_activity_card_identity", return_value=(["EVENTNAME"], {"available": True}))
    @patch(
        "activity_rewards._read_texts_at",
        side_effect=[
            (["1234"], {"available": True}),
            (["EVENTNAME"], {"available": True}),
        ],
    )
    @patch("activity_rewards.recognize_activity_kind", return_value=("regular", {}))
    @patch("activity_rewards._is_activity_page", return_value=(True, {}))
    @patch("activity_rewards.click_ratio_logged")
    def test_list_selection_requires_matching_identity_page_and_type_ocr(
        self,
        _click: MagicMock,
        _page: MagicMock,
        _kind: MagicMock,
        _detail_identity: MagicMock,
        _card_identity: MagicMock,
    ) -> None:
        image = Image.new("RGB", (1280, 720))
        badge = {"center": (0.2, 0.3)}

        def evaluate(_hwnd: int, **kwargs: object) -> tuple[bool, Image.Image]:
            predicate = kwargs["predicate"]
            return bool(predicate(image)), image  # type: ignore[operator]

        with patch("activity_rewards._wait_for_image", side_effect=evaluate):
            ok, _image, _reason = activity_rewards._click_marked_activity(
                123,
                image,
                badge,
                logger=MagicMock(),
                dry_run=False,
            )
        self.assertTrue(ok)

    @patch(
        "activity_rewards._read_activity_card_identity",
        return_value=(["Moon", "活动任务"], {"available": True}),
    )
    @patch("activity_rewards.recognize_activity_kind", return_value=("regular", {}))
    @patch("activity_rewards._is_activity_page", return_value=(True, {}))
    @patch("activity_rewards.click_ratio_logged")
    def test_list_selection_accepts_confirmed_detail_progress(
        self,
        _click: MagicMock,
        _page: MagicMock,
        _kind: MagicMock,
        _card_identity: MagicMock,
    ) -> None:
        image = Image.new("RGB", (1280, 720))
        badge = {"center": (0.2, 0.3)}
        before = ["强化信实之翼服装2／3", "请强化Pickup服装3次。"]
        after = ["每日登录1 / 1", "请每天登录游戏。", "Hanest"]

        def evaluate(_hwnd: int, **kwargs: object) -> tuple[bool, Image.Image]:
            predicate = kwargs["predicate"]
            return bool(predicate(image)), image  # type: ignore[operator]

        with (
            patch(
                "activity_rewards._read_texts_at",
                side_effect=[
                    (before, {"available": True}),
                    (after, {"available": True}),
                ],
            ),
            patch("activity_rewards._wait_for_image", side_effect=evaluate),
        ):
            ok, _image, _reason = activity_rewards._click_marked_activity(
                123,
                image,
                badge,
                logger=MagicMock(),
                dry_run=False,
            )

        self.assertTrue(ok)

    @patch(
        "activity_rewards._read_activity_card_identity",
        return_value=(["Haestst", "活动兑换所"], {"available": True}),
    )
    @patch(
        "activity_rewards.recognize_activity_kind",
        side_effect=[
            ("regular", {}),
            ("regular", {}),
            ("token_exchange", {}),
        ],
    )
    @patch("activity_rewards._is_activity_page", return_value=(True, {}))
    @patch("activity_rewards.click_ratio_logged")
    def test_list_selection_rejects_stale_detail_that_already_matches_identity(
        self,
        _click: MagicMock,
        _page: MagicMock,
        _kind: MagicMock,
        _card_identity: MagicMock,
    ) -> None:
        image = Image.new("RGB", (1280, 720))
        badge = {"center": (0.2, 0.3)}
        stale_detail = [
            "每日登录11",
            "请每天登录游戏。",
            "Hanest",
            "结算格鲁菲餐厅营业额11",
            "兑换所硬币获取",
            "助力任务",
        ]
        selected_detail = [
            "Harvest Moon",
            "非饶之月",
            "兑换所活动",
            "兑换1次",
            "兑换35次",
        ]
        predicate_results: list[bool] = []

        def evaluate(_hwnd: int, **kwargs: object) -> tuple[bool, Image.Image]:
            predicate = kwargs["predicate"]
            predicate_results.append(bool(predicate(image)))  # type: ignore[operator]
            predicate_results.append(bool(predicate(image)))  # type: ignore[operator]
            return predicate_results[-1], image

        with (
            patch(
                "activity_rewards._read_texts_at",
                side_effect=[
                    (stale_detail, {"available": True}),
                    (stale_detail, {"available": True}),
                    (selected_detail, {"available": True}),
                ],
            ),
            patch("activity_rewards._wait_for_image", side_effect=evaluate),
        ):
            ok, _image, _reason = activity_rewards._click_marked_activity(
                123,
                image,
                badge,
                logger=MagicMock(),
                dry_run=False,
            )

        self.assertTrue(ok)
        self.assertEqual(predicate_results, [False, True])

    @patch(
        "activity_rewards._read_activity_card_identity",
        return_value=(["Moon", "活动兑换所"], {"available": True}),
    )
    @patch(
        "activity_rewards.recognize_activity_kind",
        side_effect=[("token_exchange", {}), ("token_exchange", {})],
    )
    @patch("activity_rewards._is_activity_page", return_value=(True, {}))
    @patch("activity_rewards.click_ratio_logged")
    def test_selected_token_exchange_can_be_processed_again_without_page_change(
        self,
        _click: MagicMock,
        _page: MagicMock,
        _kind: MagicMock,
        _card_identity: MagicMock,
    ) -> None:
        image = Image.new("RGB", (1280, 720))
        badge = {"center": (0.2, 0.3)}
        detail = [
            "第6次",
            "帮助",
            "剩余数量：100/195",
            "即刻刷新",
            "Havest",
            "Moon",
            "兑换所活动",
            "兑换95次",
        ]

        def evaluate(_hwnd: int, **kwargs: object) -> tuple[bool, Image.Image]:
            predicate = kwargs["predicate"]
            return bool(predicate(image)), image  # type: ignore[operator]

        with (
            patch(
                "activity_rewards._read_texts_at",
                side_effect=[
                    (detail, {"available": True}),
                    (detail, {"available": True}),
                ],
            ),
            patch("activity_rewards._wait_for_image", side_effect=evaluate),
        ):
            ok, _image, _reason = activity_rewards._click_marked_activity(
                123,
                image,
                badge,
                logger=MagicMock(),
                dry_run=False,
            )

        self.assertTrue(ok)

    @patch(
        "activity_rewards._read_activity_card_identity",
        return_value=(["Pickup活动任务"], {"available": True}),
    )
    @patch(
        "activity_rewards.recognize_activity_kind",
        side_effect=[("regular", {}), ("regular", {})],
    )
    @patch("activity_rewards._is_activity_page", return_value=(True, {}))
    @patch("activity_rewards.click_ratio_logged")
    def test_selected_pickup_task_can_be_claimed_without_page_change(
        self,
        _click: MagicMock,
        _page: MagicMock,
        _kind: MagicMock,
        _card_identity: MagicMock,
    ) -> None:
        image = Image.new("RGB", (1280, 720))
        badge = {"center": (0.266, 0.266)}
        detail = [
            "进行白缕轻缠木乃伊内肯达莉亚Pickup抽抽乐1/1",
            "请抽取Pickup抽抽乐。",
            "全部领取",
        ]

        def evaluate(_hwnd: int, **kwargs: object) -> tuple[bool, Image.Image]:
            predicate = kwargs["predicate"]
            return bool(predicate(image)), image  # type: ignore[operator]

        with (
            patch(
                "activity_rewards._read_texts_at",
                side_effect=[
                    (detail, {"available": True}),
                    (detail, {"available": True}),
                ],
            ),
            patch("activity_rewards._wait_for_image", side_effect=evaluate),
        ):
            ok, _image, _reason = activity_rewards._click_marked_activity(
                123,
                image,
                badge,
                logger=MagicMock(),
                dry_run=False,
            )

        self.assertTrue(ok)

    @patch(
        "activity_rewards._read_activity_card_identity",
        return_value=(["NIGHT", "拼图活动"], {"available": True}),
    )
    @patch(
        "activity_rewards.recognize_activity_kind",
        side_effect=[("puzzle", {}), ("puzzle", {})],
    )
    @patch("activity_rewards._is_activity_page", return_value=(True, {}))
    @patch("activity_rewards.click_ratio_logged")
    def test_selected_puzzle_can_unlock_again_without_page_change(
        self,
        _click: MagicMock,
        _page: MagicMock,
        _kind: MagicMock,
        _card_identity: MagicMock,
    ) -> None:
        image = Image.new("RGB", (1280, 720))
        badge = {"center": (0.266, 0.475)}
        detail = ["SPOOK-TACULAR", "NIGHT", "拼图活动", "全部解锁", "4"]

        def evaluate(_hwnd: int, **kwargs: object) -> tuple[bool, Image.Image]:
            predicate = kwargs["predicate"]
            return bool(predicate(image)), image  # type: ignore[operator]

        with (
            patch(
                "activity_rewards._read_texts_at",
                side_effect=[
                    (detail, {"available": True}),
                    (detail, {"available": True}),
                ],
            ),
            patch("activity_rewards._wait_for_image", side_effect=evaluate),
        ):
            ok, _image, _reason = activity_rewards._click_marked_activity(
                123,
                image,
                badge,
                logger=MagicMock(),
                dry_run=False,
            )

        self.assertTrue(ok)

    def test_selected_bingo_can_continue_after_reward_without_page_change(self) -> None:
        image = Image.new("RGB", (1280, 720))
        badge = {"center": (0.266, 0.277)}
        card = ["NIGHT", "BINGO", "宾果"]
        # OCR from the failed run: settlement leaves the same Bingo selected,
        # then the completed board resets while 15 tokens remain available.
        before = [
            "SpOOK-TACULAR", "BINGO!", "25", "NIGHT", "完成宾果3盘", "30",
        ]
        reset_board = [
            "SPOOK-TACULAR", "25", "20", "100K", "NIGHT", "2", "?", "BINGO",
        ]
        cases = (
            ("same_board", card, before, before, "token_exchange", True, True),
            ("reset_board", card, before, reset_board, "token_exchange", True, True),
            ("stale_login", card, before, before, "regular", True, False),
            ("unknown_controls", card, before, before, "unknown", True, False),
            ("missing_page", card, before, before, "token_exchange", False, False),
            ("wrong_event", card, ["Harvest Moon"], ["Harvest Moon"], "token_exchange", True, False),
            ("sibling_card", ["NIGHT", "BINGOChip", "登录活动"], before, before, "token_exchange", True, False),
        )

        def evaluate(_hwnd: int, **kwargs: object) -> tuple[bool, Image.Image]:
            predicate = kwargs["predicate"]
            return bool(predicate(image)), image  # type: ignore[operator]

        for name, card_texts, before_texts, after_texts, kind, is_page, expected in cases:
            with (
                self.subTest(name=name),
                patch("activity_rewards._read_activity_card_identity", return_value=(card_texts, {})),
                patch(
                    "activity_rewards._read_texts_at",
                    side_effect=[(before_texts, {}), (after_texts, {})],
                ),
                patch("activity_rewards.recognize_activity_kind", return_value=(kind, {})),
                patch("activity_rewards._is_activity_page", return_value=(is_page, {})),
                patch("activity_rewards.click_ratio_logged"),
                patch("activity_rewards._wait_for_image", side_effect=evaluate),
            ):
                ok, _image, _reason = activity_rewards._click_marked_activity(
                    123, image, badge, logger=MagicMock(), dry_run=False,
                )

                self.assertEqual(ok, expected)

    def test_selected_token_roulette_can_continue_after_free_reward(self) -> None:
        image = Image.new("RGB", (1280, 720))
        badge = {"center": (0.266, 0.463)}
        card = ["CASINO", "转盘"]
        # 2026-11-14: the free spin was settled, leaving this same marked
        # roulette selected with 19 tokens and unchanged detail OCR.
        detail = [
            "累计参与6次", "帮助", "TOIRE", "精炼粉末", "精炼水晶",
            "CASINO", "远古水晶", "3,000", "约书", "金币", "转盘活动", "普通招募契",
        ]
        cases = (
            ("same_roulette", card, detail, "token_roulette", "token_roulette", True, True),
            ("wrong_before_kind", card, detail, "regular", "token_roulette", True, False),
            ("wrong_after_kind", card, detail, "token_roulette", "regular", True, False),
            ("unknown_controls", card, detail, "unknown", "unknown", True, False),
            ("free_offer", card, detail, "free_roulette", "free_roulette", True, False),
            ("paid_offer", card, detail, "paid_diamonds", "paid_diamonds", True, False),
            ("missing_page", card, detail, "token_roulette", "token_roulette", False, False),
            ("wrong_identity", card, ["Harvest Moon"], "token_roulette", "token_roulette", True, False),
            ("sibling_card", ["CASINO", "助力任务"], detail, "token_roulette", "token_roulette", True, False),
        )

        def evaluate(_hwnd: int, **kwargs: object) -> tuple[bool, Image.Image]:
            predicate = kwargs["predicate"]
            return bool(predicate(image)), image  # type: ignore[operator]

        for name, card_texts, texts, before_kind, after_kind, is_page, expected in cases:
            with (
                self.subTest(name=name),
                patch("activity_rewards._read_activity_card_identity", return_value=(card_texts, {})),
                patch("activity_rewards._read_texts_at", return_value=(texts, {})),
                patch("activity_rewards.recognize_activity_kind", side_effect=[
                    (before_kind, {}), (after_kind, {}),
                ]),
                patch("activity_rewards._is_activity_page", return_value=(is_page, {})),
                patch("activity_rewards.click_ratio_logged"),
                patch("activity_rewards._wait_for_image", side_effect=evaluate),
            ):
                ok, _image, _reason = activity_rewards._click_marked_activity(
                    123, image, badge, logger=MagicMock(), dry_run=False,
                )

                self.assertEqual(ok, expected)

    def test_paid_exchange_card_is_not_repeatable_as_token_exchange(self) -> None:
        self.assertIsNone(
            activity_rewards._repeatable_selected_activity_kind(
                ["满月付费钻石兑换所活动"],
            )
        )

    @patch("activity_rewards._return_to_activity_index")
    @patch("activity_rewards.recognize_reward_overlay_labels", return_value=(True, {}))
    @patch("activity_rewards.click_ratio_logged")
    def test_action_effect_requires_positive_reward_overlay_ocr(
        self,
        _click: MagicMock,
        _overlay: MagicMock,
        return_index: MagicMock,
    ) -> None:
        image = Image.new("RGB", (1280, 720))
        return_index.return_value = (True, image, "returned")

        def evaluate(_hwnd: int, **kwargs: object) -> tuple[bool, Image.Image]:
            predicate = kwargs["predicate"]
            return bool(predicate(image)), image  # type: ignore[operator]

        with patch("activity_rewards._wait_for_image", side_effect=evaluate):
            ok, _image, _reason = activity_rewards._click_then_return(
                123,
                image,
                activity_rewards.REGULAR_CLAIM_POINT,
                key="activity_regular_claim_all",
                logger=MagicMock(),
                dry_run=False,
            )
        self.assertTrue(ok)
        return_index.assert_called_once()

    def test_only_unchanged_regular_claim_gets_one_foreground_retry(self) -> None:
        before, current = Image.new("RGB", (1280, 720)), Image.new("RGB", (1280, 720))
        for key, unchanged, attempts in (("activity_regular_claim_all", True, 2),
                                         ("activity_regular_claim_all", False, 1),
                                         ("activity_puzzle_unlock_all", True, 1)):
            with self.subTest(key=key, unchanged=unchanged), \
                    patch.object(activity_rewards, "_same_regular_claim", return_value=unchanged), \
                    patch.object(activity_rewards, "_wait_for_image", return_value=(False, current)) as wait, \
                    patch.object(activity_rewards, "click_ratio_logged") as click:
                ok, _, _ = activity_rewards._click_then_return(
                    123, before, (.5, .5), key=key, logger=MagicMock(), dry_run=False)
                self.assertFalse(ok)
                self.assertEqual((click.call_count, wait.call_count), (attempts, attempts))
                if attempts == 2:
                    self.assertIs(click.call_args.args[1], current)
                    self.assertTrue(click.call_args.kwargs["foreground"])
                    self.assertNotEqual(*(call.kwargs["label"] for call in wait.call_args_list))
                    self.assertEqual(*(call.kwargs["step_limit"] for call in wait.call_args_list))

    def test_regular_claim_does_not_retry_after_loading_exhausts_limit(self) -> None:
        frame = Image.new("RGB", (1280, 720))
        with patch.object(activity_rewards.time, "monotonic", side_effect=[0, 600]), \
                patch.object(activity_rewards, "_wait_for_image", return_value=(False, frame)), \
                patch.object(activity_rewards, "_same_regular_claim", return_value=True), \
                patch.object(activity_rewards, "click_ratio_logged") as click:
            ok, _, _ = activity_rewards._click_then_return(
                123, frame, (.5, .5), key="activity_regular_claim_all", logger=MagicMock(), dry_run=False)
        self.assertFalse(ok)
        click.assert_called_once()

    def test_pixel_difference_helpers_are_not_part_of_activity_flow(self) -> None:
        self.assertFalse(hasattr(activity_rewards, "_content_difference"))
        self.assertFalse(hasattr(activity_rewards, "_detail_difference"))


class ActivityFlowTests(unittest.TestCase):
    def test_footer_alignment_cannot_hide_reward_below_it_when_list_can_still_scroll(self) -> None:
        middle, marked, bottom = [_bottom_activity_view() for _ in range(3)]
        badge = {"center": (.266, .344)}
        actions = []
        moved = (True, {})
        stationary = (False, {"mean_difference": 0, "changed_fraction": 0})

        def read_texts(frame, region):
            return (["登录活动"] if frame is not marked else []), {}

        with tempfile.TemporaryDirectory() as temporary, \
                patch.object(activity_rewards, "find_game_window", return_value=1), \
                patch.object(activity_rewards, "safe_capture_client", side_effect=[middle, middle, marked, bottom, bottom]), \
                patch.object(activity_rewards, "recognize_home_labels", return_value=(False, {})), \
                patch.object(activity_rewards, "_is_activity_page", return_value=(True, {})), \
                patch.object(activity_rewards, "_read_texts_at", side_effect=read_texts), \
                patch.object(activity_rewards, "find_red_exclamation_badges",
                             side_effect=[[], [], [badge], [badge], [], [], [], []]), \
                patch.object(activity_rewards, "_activity_list_visual_progress",
                             side_effect=[stationary, moved, stationary, stationary]), \
                patch.object(activity_rewards, "swipe_ratio_logged", side_effect=lambda *a, **k: actions.append("scroll")), \
                patch.object(activity_rewards, "_click_marked_activity", return_value=(True, marked, "selected")) as select, \
                patch.object(activity_rewards, "recognize_activity_kind", return_value=("regular", {})), \
                patch.object(activity_rewards, "_handle_activity", return_value=(True, bottom, "claimed")), \
                patch.object(activity_rewards, "_pending_exchange", return_value=(None, None)), \
                patch.object(activity_rewards, "return_to_home", side_effect=lambda *a, **k: (actions.append("home") or True, "home")), \
                patch.object(activity_rewards.time, "sleep"):
            ok, reason = activity_rewards.run_activity_rewards(dry_run=False, log_root=Path(temporary))

        self.assertTrue(ok, reason)
        self.assertTrue(reason.startswith("completed:"))
        self.assertEqual(actions, ["scroll", "scroll", "scroll", "scroll", "home"])
        self.assertIs(select.call_args.args[1], marked)

    def test_stationary_end_swipe_keeps_checked_empty_card_in_same_viewport(self) -> None:
        bottom = _bottom_activity_view()
        badge = {"center": (.266, .344)}
        unchanged = (False, {"mean_difference": 0, "changed_fraction": 0})
        with tempfile.TemporaryDirectory() as temporary, \
                patch.object(activity_rewards, "find_game_window", return_value=1), \
                patch.object(activity_rewards, "safe_capture_client", return_value=bottom), \
                patch.object(activity_rewards, "recognize_home_labels", return_value=(False, {})), \
                patch.object(activity_rewards, "_is_activity_page", return_value=(True, {})), \
                patch.object(activity_rewards, "_read_texts_at", return_value=(["登录活动"], {})), \
                patch.object(activity_rewards, "find_red_exclamation_badges", return_value=[badge]), \
                patch.object(activity_rewards, "_activity_list_visual_progress", return_value=unchanged), \
                patch.object(activity_rewards, "swipe_ratio_logged") as swipe, \
                patch.object(activity_rewards, "_click_marked_activity", return_value=(True, bottom, "selected")) as select, \
                patch.object(activity_rewards, "recognize_activity_kind", return_value=("token_exchange", {})), \
                patch.object(activity_rewards, "_handle_activity", return_value=(False, bottom, "deferred: empty")), \
                patch.object(activity_rewards, "_verify_inactive_exchange", return_value=(True, bottom)) as verify, \
                patch.object(activity_rewards, "_pending_exchange", return_value=(None, None)), \
                patch.object(activity_rewards, "return_to_home", return_value=(True, "home")) as return_home, \
                patch.object(activity_rewards.time, "sleep"):
            ok, reason = activity_rewards.run_activity_rewards(dry_run=False, log_root=Path(temporary))

        self.assertTrue(ok, reason)
        self.assertIn("1 empty exchanges", reason)
        select.assert_called_once()
        verify.assert_called_once()
        self.assertEqual(swipe.call_count, 2)
        self.assertNotEqual(swipe.call_args_list[0].args[2][0], swipe.call_args_list[1].args[2][0])
        self.assertNotIn("notification_target", return_home.call_args.kwargs)

    def test_end_swipe_retry_compares_against_the_latest_viewport(self) -> None:
        before = Image.new("RGB", (2304, 1296), "black")
        bottom = _bottom_activity_view("white")

        def measure(source, current):
            if source.getpixel((0, 0)) == current.getpixel((0, 0)):
                return False, {"mean_difference": 0, "changed_fraction": 0}
            return False, {"mean_difference": 7, "changed_fraction": .13}

        with tempfile.TemporaryDirectory() as temporary, \
                patch.object(activity_rewards, "find_game_window", return_value=1), \
                patch.object(activity_rewards, "safe_capture_client", side_effect=[before, bottom, bottom, bottom]), \
                patch.object(activity_rewards, "recognize_home_labels", return_value=(False, {})), \
                patch.object(activity_rewards, "_is_activity_page", return_value=(True, {})), \
                patch.object(activity_rewards, "_read_texts_at", return_value=(["登录活动"], {})), \
                patch.object(activity_rewards, "find_red_exclamation_badges", return_value=[]), \
                patch.object(activity_rewards, "_activity_list_visual_progress", side_effect=measure), \
                patch.object(activity_rewards, "swipe_ratio_logged") as swipe, \
                patch.object(activity_rewards, "_pending_exchange", return_value=(None, None)), \
                patch.object(activity_rewards, "return_to_home", return_value=(True, "home")) as return_home, \
                patch.object(activity_rewards.time, "sleep"):
            ok, reason = activity_rewards.run_activity_rewards(dry_run=False, log_root=Path(temporary))

        self.assertTrue(ok, reason)
        self.assertEqual(swipe.call_count, 3)
        return_home.assert_called_once()

    def test_only_clipped_badge_scrolls_before_any_card_selection(self) -> None:
        image = Image.new("RGB", (2304, 1296))
        clipped = {"center": (.266, .747)}; visible = {"center": (.266, .344)}
        actions = []
        with tempfile.TemporaryDirectory() as temporary, \
                patch("activity_rewards.find_game_window", return_value=1), \
                patch("activity_rewards.safe_capture_client", return_value=image), \
                patch("activity_rewards.recognize_home_labels", return_value=(False, {})), \
                patch("activity_rewards._is_activity_page", return_value=(True, {})), \
                patch("activity_rewards.find_red_exclamation_badges", side_effect=[[clipped], [visible], [visible], []]), \
                patch("activity_rewards._activity_list_at_end", side_effect=[(True, {}), (False, {}), (True, {})]), \
                patch("activity_rewards._activity_list_identity", return_value=()), \
                patch("activity_rewards._activity_list_visual_progress", return_value=(True, {})), \
                patch("activity_rewards.swipe_ratio_logged", side_effect=lambda *a, **k: actions.append("scroll")), \
                patch("activity_rewards._click_marked_activity", side_effect=lambda *a, **k: (actions.append("select") or True, image, "selected")), \
                patch("activity_rewards.recognize_activity_kind", return_value=("regular", {})), \
                patch("activity_rewards._handle_activity", return_value=(True, image, "claimed")), \
                patch("activity_rewards.return_to_home", return_value=(True, "home")), \
                patch("activity_rewards.time.sleep"):
            self.assertTrue(activity_rewards.run_activity_rewards(dry_run=False, log_root=Path(temporary))[0])
        self.assertEqual(actions, ["scroll", "select"])

    def setUp(self) -> None:
        def prepare_home(
            hwnd: int, *, logger: object, dry_run: bool = False, timeout: float = 30.0
        ) -> tuple[bool, Image.Image, str]:
            image = activity_rewards.safe_capture_client(hwnd, logger=logger)
            is_home, _details = activity_rewards.recognize_home_labels(image)
            reason = (
                "actionable home"
                if is_home
                else "activity entry requires fixed-position home or activity-page OCR"
            )
            return is_home, image, reason

        prepare_home_patch = patch(
            "activity_rewards.prepare_actionable_home", side_effect=prepare_home
        )
        self.prepare_home = prepare_home_patch.start()
        self.addCleanup(prepare_home_patch.stop)

        # Keep the existing scripted captures for action and navigation waits;
        # the navigation retry/source gate itself remains the production code.
        def navigation_wait(hwnd, *, logger, label, recognize, timeout):
            found, image = activity_rewards._wait_for_image(
                hwnd, logger=logger, label=label,
                predicate=lambda frame: recognize(frame)[0], timeout=timeout,
            )
            return found, image, {}

        wait_patch = patch("reward_flow.wait_for_recognition", side_effect=navigation_wait)
        wait_patch.start()
        self.addCleanup(wait_patch.stop)

    @patch("activity_rewards.safe_capture_client", side_effect=RuntimeError("boom"))
    @patch("activity_rewards.find_game_window", return_value=123)
    def test_direct_entry_exception_is_persisted(
        self,
        _window: MagicMock,
        _capture: MagicMock,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            log_root = Path(temporary)
            ok, reason = activity_rewards.run_activity_rewards(
                dry_run=False,
                log_root=log_root,
            )
            failure = (log_root / "failure.txt").read_text(encoding="utf-8")

        self.assertFalse(ok)
        self.assertIn("boom", reason)
        self.assertIn("boom", failure)

    def _run(self, **patches: object) -> tuple[bool, str, MagicMock]:
        image = Image.new("RGB", (1200, 675))
        click = MagicMock()
        defaults = {
            "find_game_window": MagicMock(return_value=123),
            "safe_capture_client": MagicMock(return_value=image),
            "recognize_home_labels": MagicMock(return_value=(True, {})),
            "detect_home_reward_notification": MagicMock(return_value=(True, {})),
            "_wait_for_image": MagicMock(return_value=(True, image)),
            "_is_activity_page": MagicMock(return_value=(True, {})),
            "find_red_exclamation_badges": MagicMock(return_value=[]),
            "click_ratio_logged": click,
            "swipe_ratio_logged": MagicMock(),
            "return_to_home": MagicMock(return_value=(True, "returned home")),
        }
        defaults.update(patches)
        with tempfile.TemporaryDirectory() as temporary:
            with patch.multiple(activity_rewards, **defaults):
                ok, reason = activity_rewards.run_activity_rewards(
                    dry_run=False,
                    log_root=Path(temporary),
                )
        return ok, reason, click

    def test_home_without_red_exclamation_is_skipped_without_click(self) -> None:
        notification = MagicMock(return_value=(False, {}))
        ok, reason, click = self._run(detect_home_reward_notification=notification)
        self.assertTrue(ok)
        self.assertTrue(reason.startswith("skipped:"))
        click.assert_not_called()

    def test_blocking_overlay_cannot_be_skipped_as_no_reward(self) -> None:
        self.prepare_home.side_effect = None
        self.prepare_home.return_value = (
            False,
            Image.new("RGB", (1200, 675)),
            "blocking ad overlay remains",
        )
        badge = MagicMock(return_value=(False, {}))
        ok, reason, click = self._run(detect_home_reward_notification=badge)
        self.assertFalse(ok)
        self.assertIn("blocking ad overlay", reason)
        badge.assert_not_called()
        click.assert_not_called()

    def test_non_home_screen_is_rejected_before_badge_detection(self) -> None:
        badge = MagicMock(return_value=(True, {}))
        ok, reason, click = self._run(
            recognize_home_labels=MagicMock(return_value=(False, {})),
            detect_home_reward_notification=badge,
            _is_activity_page=MagicMock(return_value=(False, {})),
        )
        self.assertFalse(ok)
        self.assertIn("home or activity-page OCR", reason)
        badge.assert_not_called()
        click.assert_not_called()

    def test_already_open_activity_page_resumes_without_home_click(self) -> None:
        activity_page = MagicMock(return_value=(True, {"title": ["活动"]}))
        ok, reason, click = self._run(
            recognize_home_labels=MagicMock(return_value=(False, {})),
            _is_activity_page=activity_page,
            _activity_list_at_end=MagicMock(return_value=(True, {})),
        )
        self.assertTrue(ok, reason)
        click.assert_not_called()

    def test_dry_run_on_open_activity_page_never_clicks(self) -> None:
        image = Image.new("RGB", (1200, 675))
        click = MagicMock()
        with tempfile.TemporaryDirectory() as temporary:
            with (
                patch("activity_rewards.find_game_window", return_value=123),
                patch("activity_rewards.safe_capture_client", return_value=image),
                patch("activity_rewards.recognize_home_labels", return_value=(False, {})),
                patch("activity_rewards._is_activity_page", return_value=(True, {})),
                patch("activity_rewards.click_ratio_logged", click),
            ):
                ok, reason = activity_rewards.run_activity_rewards(
                    dry_run=True,
                    log_root=Path(temporary),
                )
        self.assertTrue(ok, reason)
        self.assertIn("without clicking", reason)
        click.assert_not_called()

    def test_activity_entry_retries_when_badge_is_occluded_but_home_remains(self) -> None:
        image = Image.new("RGB", (1200, 675))
        click = MagicMock()
        wait = MagicMock(side_effect=[(False, image), (True, image)])
        with tempfile.TemporaryDirectory() as temporary:
            with (
                patch("activity_rewards.find_game_window", return_value=123),
                patch("activity_rewards.safe_capture_client", return_value=image),
                patch("activity_rewards.recognize_home_labels", return_value=(True, {})),
                patch(
                    "activity_rewards.detect_home_reward_notification",
                    side_effect=[(True, {}), (False, {"reason": "temporarily occluded"})],
                ),
                patch("activity_rewards._wait_for_image", wait),
                patch("activity_rewards._is_activity_page", side_effect=[(False, {}), (True, {})]),
                patch("reward_flow.safe_capture_client", return_value=image),
                patch("reward_flow._recognize_actionable_home", return_value=(True, {})),
                patch("activity_rewards.find_red_exclamation_badges", return_value=[]),
                patch("activity_rewards._activity_list_at_end", return_value=(True, {})),
                patch("activity_rewards.click_ratio_logged", click),
                patch("activity_rewards.return_to_home", return_value=(True, "returned home")),
            ):
                ok, reason = activity_rewards.run_activity_rewards(
                    dry_run=False,
                    log_root=Path(temporary),
                )
        self.assertTrue(ok, reason)
        self.assertEqual(
            [entry.kwargs["key"] for entry in click.call_args_list],
            ["home_activity", "home_activity"],
        )

    def test_unchanged_list_after_swipe_is_failure_not_success(self) -> None:
        swipe = MagicMock()
        return_home = MagicMock(return_value=(True, "returned home"))
        image = Image.new("RGB", (1200, 675))
        with tempfile.TemporaryDirectory() as temporary:
            with (
                patch("activity_rewards.find_game_window", return_value=123),
                patch("activity_rewards.safe_capture_client", return_value=image),
                patch("activity_rewards.recognize_home_labels", return_value=(True, {})),
                patch("activity_rewards.detect_home_reward_notification", return_value=(True, {})),
                patch("activity_rewards._wait_for_image", return_value=(True, image)),
                patch("activity_rewards._is_activity_page", return_value=(True, {})),
                patch("activity_rewards.find_red_exclamation_badges", return_value=[]),
                patch("activity_rewards._activity_list_at_end", return_value=(False, {})),
                patch("activity_rewards._activity_list_identity", return_value=("EVENTA", "EVENTB")),
                patch("activity_rewards.click_ratio_logged"),
                patch("activity_rewards.swipe_ratio_logged", swipe),
                patch("activity_rewards.return_to_home", return_home),
                patch("activity_rewards.time.sleep"),
            ):
                ok, reason = activity_rewards.run_activity_rewards(
                    dry_run=False,
                    log_root=Path(temporary),
                )
        self.assertFalse(ok)
        self.assertIn("卡片区域图像未确认变化", reason)
        self.assertEqual(swipe.call_count, 2)
        return_home.assert_not_called()

    def test_bottom_marker_finishes_scan_without_extra_swipe(self) -> None:
        swipe = MagicMock()
        return_home = MagicMock(return_value=(True, "returned home"))
        image = Image.new("RGB", (1200, 675))
        with tempfile.TemporaryDirectory() as temporary:
            with (
                patch("activity_rewards.find_game_window", return_value=123),
                patch("activity_rewards.safe_capture_client", return_value=image),
                patch("activity_rewards.recognize_home_labels", return_value=(True, {})),
                patch("activity_rewards.detect_home_reward_notification", return_value=(True, {})),
                patch("activity_rewards._wait_for_image", return_value=(True, image)),
                patch("activity_rewards._is_activity_page", return_value=(True, {})),
                patch("activity_rewards.find_red_exclamation_badges", return_value=[]),
                patch("activity_rewards._activity_list_at_end", return_value=(True, {"texts": ["登录活动"]})),
                patch("activity_rewards.click_ratio_logged"),
                patch("activity_rewards.swipe_ratio_logged", swipe),
                patch("activity_rewards.return_to_home", return_home),
            ):
                ok, reason = activity_rewards.run_activity_rewards(
                    dry_run=False,
                    log_root=Path(temporary),
                )
        self.assertTrue(ok, reason)
        self.assertTrue(reason.startswith("skipped:"))
        swipe.assert_not_called()
        return_home.assert_called_once()

    def test_empty_scan_fails_when_home_ocr_is_not_confirmed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            logger = activity_rewards.RunLogger(Path(temporary))
            with patch(
                "activity_rewards.return_to_home",
                return_value=(False, "home text was not recognized"),
            ):
                ok, reason = activity_rewards._finish_at_home(
                    123,
                    logger=logger,
                    completed=0,
                )
        self.assertFalse(ok)
        self.assertEqual(reason, "home text was not recognized")

    def test_remaining_home_badge_reopens_activity_and_rescans(self) -> None:
        image = Image.new("RGB", (1200, 675))
        click = MagicMock()
        return_home = MagicMock(
            side_effect=[
                (False, "已返回主页，但活动红点仍存在，不能判定该环节完成"),
                (True, "已确认主页活动红点消失"),
            ]
        )
        with tempfile.TemporaryDirectory() as temporary:
            with (
                patch("activity_rewards.find_game_window", return_value=123),
                patch("activity_rewards.safe_capture_client", return_value=image),
                patch("activity_rewards.recognize_home_labels", return_value=(True, {})),
                patch("activity_rewards.detect_home_reward_notification", return_value=(True, {})),
                patch("activity_rewards._wait_for_image", return_value=(True, image)),
                patch("activity_rewards._is_activity_page", return_value=(True, {})),
                patch("activity_rewards.find_red_exclamation_badges", return_value=[]),
                patch("activity_rewards._activity_list_at_end", return_value=(True, {})),
                patch("activity_rewards.click_ratio_logged", click),
                patch("activity_rewards.return_to_home", return_home),
            ):
                ok, reason = activity_rewards.run_activity_rewards(
                    dry_run=False,
                    log_root=Path(temporary),
                )

        self.assertTrue(ok, reason)
        self.assertEqual(return_home.call_count, 2)
        self.assertEqual(
            [entry.kwargs["key"] for entry in click.call_args_list],
            ["home_activity", "home_activity_reentry"],
        )

    def test_remaining_home_badge_reentry_has_hard_limit(self) -> None:
        image = Image.new("RGB", (1200, 675))
        click = MagicMock()
        with tempfile.TemporaryDirectory() as temporary:
            with (
                patch("activity_rewards.MAX_ACTIVITY_REENTRIES", 1),
                patch("activity_rewards.find_game_window", return_value=123),
                patch("activity_rewards.safe_capture_client", return_value=image),
                patch("activity_rewards.recognize_home_labels", return_value=(True, {})),
                patch("activity_rewards.detect_home_reward_notification", return_value=(True, {})),
                patch("activity_rewards._wait_for_image", return_value=(True, image)),
                patch("activity_rewards._is_activity_page", return_value=(True, {})),
                patch("activity_rewards.find_red_exclamation_badges", return_value=[]),
                patch("activity_rewards._activity_list_at_end", return_value=(True, {})),
                patch("activity_rewards.click_ratio_logged", click),
                patch(
                    "activity_rewards.return_to_home",
                    return_value=(
                        False,
                        "已返回主页，但活动红点仍存在，不能判定该环节完成",
                    ),
                ),
            ):
                ok, reason = activity_rewards.run_activity_rewards(
                    dry_run=False,
                    log_root=Path(temporary),
                )

        self.assertFalse(ok)
        self.assertIn("重新扫描 1 次后仍存在", reason)
        self.assertEqual(
            [entry.kwargs["key"] for entry in click.call_args_list],
            ["home_activity", "home_activity_reentry"],
        )

    def test_dropped_reentry_retries_then_rescans_before_completion(self) -> None:
        image = Image.new("RGB", (1200, 675))
        return_home = MagicMock(side_effect=[(False, "activity badge remains"), (True, "cleared")])
        with patch("reward_flow.safe_capture_client", return_value=image), \
                patch("reward_flow._recognize_actionable_home", return_value=(True, {})):
            ok, reason, click = self._run(
                _wait_for_image=MagicMock(side_effect=[(True, image), (False, image), (True, image)]),
                _is_activity_page=MagicMock(side_effect=[(True, {}), (False, {}), (True, {})]),
                _activity_list_at_end=MagicMock(return_value=(True, {})),
                return_to_home=return_home,
            )
        self.assertTrue(ok, reason)
        self.assertEqual(return_home.call_count, 2)
        self.assertEqual([entry.kwargs["key"] for entry in click.call_args_list],
                         ["home_activity", "home_activity_reentry", "home_activity_reentry"])

    def test_processed_activity_uses_completed_prefix(self) -> None:
        image = Image.new("RGB", (1200, 675))
        badge = {"center": (0.2, 0.3)}
        badge_results = [[badge]] + [[]] * 20
        with tempfile.TemporaryDirectory() as temporary:
            with (
                patch("activity_rewards.find_game_window", return_value=123),
                patch("activity_rewards.safe_capture_client", return_value=image),
                patch("activity_rewards.recognize_home_labels", return_value=(True, {})),
                patch("activity_rewards.detect_home_reward_notification", return_value=(True, {})),
                patch("activity_rewards._wait_for_image", return_value=(True, image)),
                patch("activity_rewards._is_activity_page", return_value=(True, {})),
                patch("activity_rewards.find_red_exclamation_badges", side_effect=badge_results),
                patch("activity_rewards._activity_list_at_end", return_value=(True, {})),
                patch("activity_rewards._click_marked_activity", return_value=(True, image, "selected")),
                patch("activity_rewards.recognize_activity_kind", return_value=("regular", {})),
                patch("activity_rewards._handle_activity", return_value=(True, image, "claimed")),
                patch("activity_rewards.click_ratio_logged"),
                patch("activity_rewards.swipe_ratio_logged"),
                patch("activity_rewards.return_to_home", return_value=(True, "returned home")),
                patch("activity_rewards.time.sleep"),
            ):
                ok, reason = activity_rewards.run_activity_rewards(
                    dry_run=False,
                    log_root=Path(temporary),
                )
        self.assertTrue(ok)
        self.assertTrue(reason.startswith("completed:"))

    def test_repeating_one_action_hits_its_own_hard_limit(self) -> None:
        image = Image.new("RGB", (1200, 675))
        badge = {"center": (0.2, 0.3)}
        with tempfile.TemporaryDirectory() as temporary:
            with (
                patch("activity_rewards.MAX_ACTION_REPEATS", 1),
                patch("activity_rewards.find_game_window", return_value=123),
                patch("activity_rewards.safe_capture_client", return_value=image),
                patch("activity_rewards.recognize_home_labels", return_value=(True, {})),
                patch("activity_rewards.detect_home_reward_notification", return_value=(True, {})),
                patch("activity_rewards._wait_for_image", return_value=(True, image)),
                patch("activity_rewards._is_activity_page", return_value=(True, {})),
                patch("activity_rewards.find_red_exclamation_badges", return_value=[badge]),
                patch("activity_rewards._click_marked_activity", return_value=(True, image, "selected")),
                patch("activity_rewards.recognize_activity_kind", return_value=("regular", {})),
                patch("activity_rewards._handle_activity", return_value=(True, image, "claimed")),
                patch("activity_rewards.click_ratio_logged"),
            ):
                ok, reason = activity_rewards.run_activity_rewards(
                    dry_run=False,
                    log_root=Path(temporary),
                )
        self.assertFalse(ok)
        self.assertIn("per-action hard limit 1", reason)

    def test_token_exchange_uses_the_outer_scan_limit(self) -> None:
        image = Image.new("RGB", (1200, 675))
        badge = {"center": (0.2, 0.3)}
        with tempfile.TemporaryDirectory() as temporary:
            with (
                patch("activity_rewards.MAX_ACTION_REPEATS", 1),
                patch("activity_rewards.MAX_SCAN_CYCLES", 3),
                patch("activity_rewards.find_game_window", return_value=123),
                patch("activity_rewards.safe_capture_client", return_value=image),
                patch("activity_rewards.recognize_home_labels", return_value=(True, {})),
                patch("activity_rewards.detect_home_reward_notification", return_value=(True, {})),
                patch("activity_rewards._wait_for_image", return_value=(True, image)),
                patch("activity_rewards._is_activity_page", return_value=(True, {})),
                patch("activity_rewards.find_red_exclamation_badges", return_value=[badge]),
                patch("activity_rewards._click_marked_activity", return_value=(True, image, "selected")),
                patch("activity_rewards.recognize_activity_kind", return_value=("token_exchange", {})),
                patch("activity_rewards._handle_activity", return_value=(True, image, "claimed")),
                patch("activity_rewards.click_ratio_logged"),
            ):
                ok, reason = activity_rewards.run_activity_rewards(
                    dry_run=False,
                    log_root=Path(temporary),
                )
        self.assertFalse(ok)
        self.assertIn("activity scan exceeded hard limit 3", reason)

    def test_hard_scan_limit_is_failure(self) -> None:
        image = Image.new("RGB", (1200, 675))
        badge = {"center": (0.2, 0.3)}
        # Each cycle sees no badge before scrolling but a badge afterwards, so
        # the idle streak never reaches its normal stopping condition.
        badge_results = [[], [badge], [], [badge]]
        with tempfile.TemporaryDirectory() as temporary:
            with (
                patch("activity_rewards.MAX_SCAN_CYCLES", 2),
                patch("activity_rewards.find_game_window", return_value=123),
                patch("activity_rewards.safe_capture_client", return_value=image),
                patch("activity_rewards.recognize_home_labels", return_value=(True, {})),
                patch("activity_rewards.detect_home_reward_notification", return_value=(True, {})),
                patch("activity_rewards._wait_for_image", return_value=(True, image)),
                patch("activity_rewards._is_activity_page", return_value=(True, {})),
                patch("activity_rewards.find_red_exclamation_badges", side_effect=badge_results),
                patch("activity_rewards.click_ratio_logged"),
                patch("activity_rewards.swipe_ratio_logged"),
                patch("activity_rewards.time.sleep"),
            ):
                ok, reason = activity_rewards.run_activity_rewards(
                    dry_run=False,
                    log_root=Path(temporary),
                )
        self.assertFalse(ok)
        self.assertIn("hard limit 2", reason)
        self.assertFalse(reason.startswith(("skipped:", "completed:")))


if __name__ == "__main__":
    unittest.main()
