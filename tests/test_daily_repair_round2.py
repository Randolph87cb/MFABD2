"""Retained December 5 round-two sources and their adjacent transitions."""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import daily_settlement as settlement
import settlement_batch as batch
import pass_rewards as passes
import plaza_prayer as prayer

FIXTURES = Path(__file__).parent / "fixtures/recognition"


class SettlementSourceTests(unittest.TestCase):
    def test_title_jitter_aligns_free_button_art_without_relaxing_template_threshold(self):
        with Image.open(FIXTURES / "settlement-income-jitter-1-2304x1296.png") as image:
            _, details = settlement.recognize_settlement_page(image)
            original = settlement.read_business_item(image, "restaurant_income", details)
            for shift in (-3, 3):
                jittered = {**details, "texts": [
                    (x, y + shift if "餐馆营业额现状" in text else y, text, score)
                    for x, y, text, score in details["texts"]]}
                row = settlement.read_business_item(image, "restaurant_income", jittered)
                self.assertEqual(row["status"], "ready")
                self.assertLess(row["button_error"], 12)
                self.assertTrue(settlement.same_business_source(original, row))
            image.paste("black", (2070, 710, 2170, 805))
            with self.assertRaisesRegex(ValueError, "free hand button not verified"):
                settlement.read_business_item(image, "restaurant_income", details)

    def test_retained_claims_tolerate_jitter_but_reject_changed_work_or_scroll(self):
        rows = []
        for index in (1, 2):
            with Image.open(FIXTURES / f"settlement-claims-jitter-{index}-2304x1296.png") as image:
                state, details = settlement.recognize_settlement_page(image)
                self.assertEqual(state, "daily", details)
                rows.append(batch.read_claims(image, details))
                # The next transition still requires a proven zero-price footer.
                batch.verify_footer(image, details, {})
        self.assertNotEqual(rows[0], rows[1])
        self.assertTrue(batch.same_claim_source(*rows))
        for field, value in (("y", rows[1]["gear"]["y"] + 15), ("action", "完成")):
            changed = copy.deepcopy(rows[1])
            changed["gear"][field] = value
            self.assertFalse(batch.same_claim_source(rows[0], changed))
        for change in ("counts", "ready"):
            changed = copy.deepcopy(rows[1])
            if change == "counts":
                changed["counts"][-1] = 0
            else:
                changed["tasks"]["ready"] = False
            self.assertFalse(batch.same_claim_source(rows[0], changed))

    def test_retained_income_jitter_allows_one_claim_with_fresh_target_and_journal(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            samples = []
            for index in (1, 2):
                path = FIXTURES / f"settlement-income-jitter-{index}-2304x1296.png"
                image = Image.open(path).convert("RGB")
                state, details = settlement.recognize_settlement_page(image)
                self.assertEqual(state, "daily", details)
                row = settlement.read_business_item(image, "restaurant_income", details)
                samples.append((image, details, row, str(path.resolve())))
            self.assertNotEqual(samples[0][2]["point"], samples[1][2]["point"])
            self.assertTrue(settlement.same_business_source(samples[0][2], samples[1][2]))
            image, details, row, path = samples[-1]
            post = (image, details, {**row, "seconds": 40}, path)
            record_path = root / "income.json"
            with patch.object(settlement, "_sample", side_effect=[*samples, post, post]), \
                    patch.object(settlement, "_wait", return_value=(image, {"kinds": 3})), \
                    patch.object(settlement, "game_day_key", return_value="2026-12-05"), \
                    patch.object(settlement, "_click") as click:
                self.assertTrue(settlement._claim_item(
                    123, settlement.RunLogger(root), "restaurant_income", record_path, "2026-12-05"))
            self.assertEqual(click.call_args_list[0].args[2], row["point"])
            self.assertEqual([c.args[3] for c in click.call_args_list].count("single_restaurant_income"), 1)
            self.assertEqual(json.loads(record_path.read_text(encoding="utf-8"))["status"], "completed")

    def test_changed_resource_status_or_position_never_reserves_or_claims(self):
        image = Image.new("RGB", (2304, 1296))
        first = {"status": "ready", "point": (2117, 764), "title_y": 736, "seconds": 45000}
        for resource, changes in (("11", {}), ("10", {"status": "empty"}),
                                  ("10", {"point": (2117, 780)}), ("10", {"title_y": 752})):
            with self.subTest(resource=resource, changes=changes), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                before = image, {"resources": ("10", "0/180", "0/60")}, first, "before.png"
                after = image, {"resources": (resource, "0/180", "0/60")}, {**first, **changes}, "after.png"
                with patch.object(settlement, "_sample", side_effect=[before, after]), \
                        patch.object(settlement, "_click") as click:
                    with self.assertRaisesRegex(RuntimeError, "inconsistent source"):
                        settlement._claim_item(123, settlement.RunLogger(root), "restaurant_income",
                                               root / "record.json", "2026-12-05")
                click.assert_not_called()
                self.assertFalse((root / "record.json").exists())


class PrayerBottomTests(unittest.TestCase):
    def test_bottom_card_is_visible_without_more_scrolling(self):
        with Image.open(FIXTURES / "plaza-life-bottom-2304x1296.png") as image:
            state, details = prayer.recognize_prayer_page(image)
        self.assertEqual(state, "square_card", details)
        x, y = details["card_point"]
        self.assertTrue(.24 < x < .33 and .77 < y < .84)

    def test_missing_or_merged_title_and_caption_use_isolated_rereads(self):
        original = prayer._ocr_engine()
        with Image.open(FIXTURES / "plaza-life-bottom-2304x1296.png") as image:
            def engine(pixels):
                result = original(pixels)
                if pixels.shape[:2] == (1296, 2304):
                    # Simulate a full-frame miss; crops retain real OCR.
                    keep = [i for i, text in enumerate(result.txts)
                            if "奇幻广场" not in text and "游戏卡珍藏集" not in text]
                    from types import SimpleNamespace
                    return SimpleNamespace(boxes=[result.boxes[i] for i in keep],
                                           txts=[result.txts[i] for i in keep],
                                           scores=[result.scores[i] for i in keep])
                return result
            with patch.object(prayer, "_ocr_engine", return_value=engine):
                state, details = prayer.recognize_prayer_page(image)
        self.assertEqual(state, "square_card", details)
        self.assertIn("游戏卡珍藏集", details["crop_texts"])
        self.assertIn("奇幻广场", details["crop_texts"])


class PassSelectionTests(unittest.TestCase):
    def test_retained_old_task_is_not_new_selection_or_claim_success(self):
        with Image.open(FIXTURES / "pass-selection-stale-task-2304x1296.png") as stale, \
                Image.open(FIXTURES / "pass-selection-arrived-overview-2304x1296.png") as overview:
            self.assertTrue(passes._confirm_pass_task_page(stale)[0])
            self.assertFalse(passes._confirm_claim_effect(stale)[0])
            self.assertTrue(passes._confirm_selected_pass_panel(overview)[0])
            # An overview arriving after a premature claim is navigation, not a receipt.
            self.assertFalse(passes._confirm_claim_effect(overview)[0])
            with patch.object(passes, "safe_capture_client", side_effect=[stale, overview, overview]), \
                    patch.object(passes.time, "sleep"), patch.object(passes, "_click_logged") as click:
                found, after, details = passes._wait_for_pass_selection(
                    123, {"center": (.266, .366)},
                    expected_identity=["3.5th", "Anniversary", "3.5周年纪念赛季通行证"],
                    previous_state="task_page", logger=MagicMock(), step=2)
            self.assertTrue(found, details)
            self.assertIs(after, overview)
            self.assertEqual(details["state"], "overview")
            click.assert_not_called()

    def test_shared_brand_on_stalled_task_cannot_confirm_selection(self):
        image = Image.new("RGB", (1000, 600))
        with patch.object(passes, "_confirm_pass_reward_page", return_value=(True, {})), \
                patch.object(passes, "_confirm_selected_pass_panel", return_value=(False, {})), \
                patch.object(passes, "_confirm_pass_task_page", return_value=(True, {})), \
                patch.object(passes, "_read_texts_at", return_value=(["Shared Anniversary"], {})), \
                patch.object(passes, "safe_capture_client", return_value=image), \
                patch.object(passes.time, "sleep"):
            found, _, details = passes._wait_for_pass_selection(
                123, {}, expected_identity=["Shared Anniversary"], previous_state="task_page",
                logger=MagicMock(), step=2)
        self.assertFalse(found)
        self.assertTrue(details["identity_matches"])
        self.assertTrue(details["stale_task_page"])

    def test_stale_task_retry_uses_same_card_row_even_with_shared_branding(self):
        image = Image.new("RGB", (1000, 600))
        target = {"center": (.266, .366)}
        other = {"center": (.266, .266)}
        with patch.object(passes, "_wait_for_pass_selection", side_effect=[
                (False, image, {"state": "task_page", "identity_matches": True, "stale_task_page": True}),
                (True, image, {"state": "overview", "state_transition_matches": True})]), \
                patch.object(passes, "_find_pass_badges", return_value=[other, target]), \
                patch.object(passes, "_read_pass_card_identity", return_value=(["Shared Anniversary"], {})) as read, \
                patch.object(passes, "_click_logged") as click:
            found, _, _ = passes._select_pass_card(
                123, image, target, expected_identity=["Shared Anniversary"],
                previous_state="task_page", logger=MagicMock(), step=2)
        self.assertTrue(found)
        self.assertEqual([c.args[2] for c in click.call_args_list],
                         [passes._pass_card_click_point(target)] * 2)
        read.assert_called_once_with(image, target)


if __name__ == "__main__":
    unittest.main()
