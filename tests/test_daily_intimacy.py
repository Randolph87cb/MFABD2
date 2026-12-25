import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import daily_automation as daily
import daily_intimacy as intimacy
from daily_plan import get_daily_plan


DAY = "2026-12-23"
BALANCES = (196716, 129543271, 1250303)
BEFORE = dict(daily=3, available=1, record_count=0, bond_level=1, bond_xp=0, enabled=True)
AFTER = dict(daily=2, available=0, record_count=1, bond_level=2, bond_xp=50, enabled=True)


class DailyIntimacyTests(unittest.TestCase):
    def test_confirmation_requires_exact_costume_count_and_no_extra_fee(self):
        frame = Image.new("RGB", intimacy.SIZE)
        with Image.open(intimacy.CONFIRM_TEMPLATE) as panel:
            frame.paste(panel, intimacy.CONFIRM_PANEL[:2])
        entries = [
            (400, 61, "亲密度", .99), (1154, 135, "露比雅", .99), (1163, 174, "沙漠之刺", .99),
            (1151, 477, "谈心", .99), (1144, 577, "将与沙漠之刺进行谈心。", .99),
            (1145, 623, "已完成的谈心可在谈心记录中再次查看。", .99),
            (1163, 703, "今日剩余谈心次数|3", .99), (1020, 788, "取消", .99), (1283, 786, "确认", .99),
        ]
        with patch.object(intimacy, "_entries", return_value=entries):
            self.assertEqual(intimacy.recognize_intimacy(frame), ("confirm", {"daily": 3}))
        for changed in (
            [*entries, (1150, 663, "20", .99)],
            [*entries[:4], (1144, 577, "将与剑后进行谈心。", .99), *entries[5:]],
            [*entries[:6], (1163, 703, "今日剩余谈心次数|3", .93), *entries[7:]],
        ):
            with patch.object(intimacy, "_entries", return_value=changed):
                self.assertEqual(intimacy.recognize_intimacy(frame)[0], "unknown")
        # Graphical costs are rejected even when OCR omits them entirely.
        for x, y in ((1344, 791), (1382, 702)):
            paid = frame.copy()
            ImageDraw.Draw(paid).polygon([(x - 11, y), (x, y - 8), (x + 11, y), (x, y + 8)], fill="gold")
            with patch.object(intimacy, "_entries", return_value=entries):
                self.assertEqual(intimacy.recognize_intimacy(paid)[0], "unknown")

    def test_catalogue_slot_tracks_both_labels(self):
        entries = [(1085, 389, "沙漠之刺", .99), (1089, 418, "露比雅", .99)]
        self.assertEqual(intimacy._card_point(entries), (1114, 346))
        self.assertIsNone(intimacy._card_point([entries[0], (1227, 418, "露比雅", .99)]))
        self.assertIsNone(intimacy._card_point([*entries, (1114, 325, "未拥有", .99)]))

    def _run_script(self, root, *, changed_confirm=False, changed_after=False, exhausted=False,
                    changed_home=False, dry_run=False, collision=False, stale_detail=False):
        frame = Image.new("RGB", (4, 4))
        initial = {"balances": BALANCES, "texts": [(432, 360, "亲密度", .99)]}
        returned = {"balances": (196715, *BALANCES[1:]) if changed_home else BALANCES}
        initial_count = 0 if exhausted else 3
        sequence = iter([
            ("catalogue", {"daily": initial_count, "point": (1114, 346)}),
            *([] if exhausted else [
                ("detail", BEFORE), ("detail", BEFORE),
                ("confirm", {"daily": 3}), ("confirm", {"daily": 2 if changed_confirm else 3}),
                *([("detail", BEFORE)] if stale_detail else []),
                ("dialogue", {}),
                *([("detail", BEFORE)] if stale_detail else []),
                ("choice", {}),
                *([("detail", BEFORE)] if stale_detail else []),
                ("dialogue", {}),
                ("detail", AFTER), ("detail", {**AFTER, "daily": 1} if changed_after else AFTER),
                ("catalogue", {"daily": 2, "point": (1114, 346)}),
            ]),
        ])
        clicks = []
        path = root / f"{DAY}.json"

        def wait(_hwnd, *, label, recognize, **kwargs):
            if label == "intimacy-return-home":
                if collision:
                    self.fail("reservation conflict reached the return step")
                return True, frame, returned
            if stale_detail and label in {"intimacy-started", "intimacy-response", "intimacy-after-choice"}:
                found, stale = recognize(frame)
                self.assertFalse(found)
                self.assertEqual(stale["state"], "detail")
                self.assertFalse(stale["result_verified"])
            found, result = recognize(frame)
            if collision and label == "intimacy-confirm-2":
                path.write_text("{}", encoding="utf-8")
            return found, frame, result

        def click(_hwnd, _frame, _point, *, key, **kwargs):
            if key == "intimacy_confirm_once":
                receipt = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(receipt["status"], "action_pending")
            clicks.append(key)

        with (patch.object(intimacy, "STATE_ROOT", root),
              patch.object(intimacy, "game_day_key", return_value=DAY),
              patch.object(intimacy, "find_game_window", return_value=123) as find,
              patch.object(intimacy, "prepare_actionable_home", return_value=(True, frame, "")),
              patch.object(intimacy, "recognize_season_home", return_value=(True, initial)),
              patch.object(intimacy, "recognize_intimacy", side_effect=lambda _: next(sequence)),
              patch.object(intimacy, "wait_for_recognition", side_effect=wait),
              patch.object(intimacy, "click_ratio_logged", side_effect=click)):
            outcome = intimacy.run_daily_intimacy(dry_run=dry_run, log_root=root / "logs")
        return outcome, clicks, path, find.call_count

    def test_one_conversation_verified_and_same_day_resume_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (ok, reason), clicks, path, _ = self._run_script(root, stale_detail=True)
            self.assertTrue(ok, reason)
            self.assertEqual(clicks, [
                "intimacy_catalogue", "intimacy_costume", "intimacy_preview", "intimacy_confirm_once",
                "intimacy_skip_intro", "intimacy_first_response", "intimacy_skip_outro",
                "intimacy_back_to_catalogue", "intimacy_back_to_home",
            ])
            receipt = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(receipt["status"], "completed")
            self.assertEqual(receipt["after"]["daily"], 2)
            self.assertTrue(receipt["returned_home"])
            (ok, reason), clicks, _, find_calls = self._run_script(root)
            self.assertTrue(ok)
            self.assertTrue(reason.startswith("skipped:"))
            self.assertEqual((clicks, find_calls), ([], 0))

    def test_navigation_requires_the_title_controls_and_an_unobstructed_arrow(self):
        frame = Image.new("RGB", intimacy.SIZE)
        frame.paste("white", (203, 50, 211, 73))
        frame.paste("white", (1110, 98, 1947, 113))
        labels = {"亲密度", "谈心", "快速谈心"}
        with (patch.object(intimacy, "_crop_text", side_effect=lambda _, box, text, **kwargs: text in labels),
              patch.object(intimacy, "_entries", return_value=[]) as panel):
            self.assertEqual(intimacy.recognize_intimacy_navigation(frame), "detail")
            labels.remove("快速谈心")
            self.assertEqual(intimacy.recognize_intimacy_navigation(frame), "blocked")
            labels.add("快速谈心")
            labels.remove("亲密度")
            self.assertEqual(intimacy.recognize_intimacy_navigation(frame), "unknown")
            labels.add("亲密度")
            covered = frame.copy()
            covered.paste("black", (193, 38, 222, 82))
            self.assertEqual(intimacy.recognize_intimacy_navigation(covered), "blocked")
            panel.return_value = [(200, 344, "取消", .99)]
            self.assertEqual(intimacy.recognize_intimacy_navigation(frame), "blocked")
            covered.paste("white", intimacy.CONFIRM_PANEL)
            labels.remove("亲密度")
            panel.return_value += [(358, 33, "谈心", .99), (490, 344, "确认", .99)]
            self.assertEqual(intimacy.recognize_intimacy_navigation(covered), "blocked")

    def test_intimacy_confirmation_blocks_generic_overlay_dismissal(self):
        frame = Image.new("RGB", intimacy.SIZE)
        with (tempfile.TemporaryDirectory() as tmp,
              patch("open_game.find_game_window", return_value=123),
              patch.object(daily, "safe_capture_client", return_value=frame),
              patch.object(daily, "classify_state", side_effect=[
                  ("blocking_ad_overlay", {"classification_rule": "blocking_overlay_brightness"}),
                  ("real_home", {}),
              ]),
              patch.object(daily, "recognize_settlement_page", return_value=("unknown", {})),
              patch.object(daily, "recognize_intimacy_navigation", return_value="blocked"),
              patch.object(daily, "_confirm_pass_reward_page", return_value=(False, {})),
              patch.object(daily, "recognize_activity_navigation", return_value=(False, {})),
              patch.object(daily, "return_from_intimacy") as back,
              patch.object(daily, "click_with_fixed_retry") as dismiss,
              patch.object(daily.time, "sleep")):
            self.assertEqual(daily.ensure_home(timeout=5, log_root=Path(tmp)), (True, "returned to real_home"))
            back.assert_not_called()
            dismiss.assert_not_called()

    def test_detail_recovery_must_verify_catalogue_before_returning_home(self):
        frame = Image.new("RGB", intimacy.SIZE)
        for catalogue in (False, True):
            with (self.subTest(catalogue=catalogue),
                  patch.object(intimacy, "click_ratio_logged") as click,
                  patch.object(intimacy, "wait_for_recognition", return_value=(catalogue, frame, {})),
                  patch.object(intimacy, "return_to_home", return_value=(True, "home")) as home):
                ok, _ = intimacy.return_from_intimacy(123, frame, "detail", logger=MagicMock())
            self.assertEqual(ok, catalogue)
            self.assertEqual(home.call_count, int(catalogue))
            click.assert_called_once()
            self.assertEqual(click.call_args.kwargs["key"], "intimacy_recovery_detail_back")

    def test_unknown_confirm_or_reservation_collision_sends_no_confirmation(self):
        for options in (dict(changed_confirm=True), dict(collision=True)):
            with self.subTest(**options), tempfile.TemporaryDirectory() as tmp:
                (ok, _), clicks, path, _ = self._run_script(Path(tmp), **options)
                self.assertFalse(ok)
                self.assertEqual(clicks, ["intimacy_catalogue", "intimacy_costume", "intimacy_preview"])
                self.assertEqual(path.exists(), bool(options.get("collision")))

    def test_unverified_result_or_home_blocks_same_day_retry(self):
        for options in (dict(changed_after=True), dict(changed_home=True)):
            with self.subTest(**options), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (ok, reason), clicks, path, _ = self._run_script(root, **options)
                self.assertFalse(ok)
                self.assertTrue(reason.startswith(intimacy.ReceiptBlocked.prefix))
                self.assertEqual(clicks.count("intimacy_confirm_once"), 1)
                self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["status"], "action_pending")
                (ok, _), clicks, _, find_calls = self._run_script(root)
                self.assertFalse(ok)
                self.assertEqual((clicks, find_calls), ([], 0))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / f"{DAY}.json").write_text("{", encoding="utf-8")
            (ok, reason), clicks, _, find_calls = self._run_script(root)
            self.assertFalse(ok)
            self.assertTrue(reason.startswith(intimacy.ReceiptBlocked.prefix))
            self.assertEqual((clicks, find_calls), ([], 0))

    def test_exhausted_and_dry_run_never_create_receipt(self):
        cases = ((dict(exhausted=True), ["intimacy_catalogue", "intimacy_back_to_home"]), (dict(dry_run=True), []))
        for options, expected in cases:
            with self.subTest(**options), tempfile.TemporaryDirectory() as tmp:
                (ok, reason), clicks, path, _ = self._run_script(Path(tmp), **options)
                self.assertTrue(ok, reason)
                self.assertEqual(clicks, expected)
                self.assertFalse(path.exists())

    def test_both_plans_add_only_one_runner_to_partial_claims(self):
        for preset in ("fast", "detailed"):
            stage = next(item for item in get_daily_plan(preset) if item.id == "daily_claims")
            self.assertEqual(stage.availability, "partial")
            self.assertEqual(stage.current_runners[-1], "daily_intimacy.run_daily_intimacy")
            self.assertTrue(stage.current_runnable)

    def test_parent_claims_skips_only_when_all_children_skip(self):
        for talk_reason in ("talk verified", "skipped:talk already verified"):
            with (self.subTest(talk_reason=talk_reason), tempfile.TemporaryDirectory() as tmp,
                  patch.object(daily, "ensure_home", return_value=(True, "home")),
                  patch.object(daily, "run_business_management", return_value=(True, "skipped:batch covered")),
                  patch.object(daily, "run_restaurant_decor_recheck", return_value=(True, "skipped:cap reached")),
                  patch.object(daily, "run_plaza_prayer", return_value=(True, "skipped:already prayed")),
                  patch.object(daily, "run_daily_intimacy", return_value=(True, talk_reason))):
                root = Path(tmp)
                reason = daily._execute_daily_phase("daily_claims", master=daily.MasterLogger(root), run_root=root)
                self.assertEqual(reason.startswith("skipped:"), talk_reason.startswith("skipped:"))
                self.assertIn(talk_reason, reason)

    def test_pending_intimacy_blocks_automatic_repair_after_other_failure(self):
        with (tempfile.TemporaryDirectory() as tmp,
              patch.object(daily, "ensure_home", return_value=(True, "home")),
              patch.object(daily, "run_business_management", return_value=(True, "business verified")),
              patch.object(daily, "run_restaurant_decor_recheck", return_value=(False, "restaurant unreadable")),
              patch.object(daily, "run_plaza_prayer", return_value=(True, "skipped:already prayed")),
              patch.object(daily, "run_daily_intimacy",
                           return_value=(False, str(intimacy.ReceiptBlocked("pending intimacy"))))):
            root = Path(tmp)
            with self.assertRaisesRegex(daily.DailyRunError, "restaurant unreadable.*pending intimacy") as caught:
                daily._execute_daily_phase("daily_claims", master=daily.MasterLogger(root), run_root=root)
            self.assertFalse(caught.exception.repairable)
