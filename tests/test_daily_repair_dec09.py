"""Retained list rebound, isolated fields, and accounting without reward replay."""
import json
import sys
import tempfile
import unittest
from contextlib import ExitStack
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import daily_automation as daily
import daily_settlement as settlement
import settlement_batch as batch

FIXTURES = Path(__file__).parent / "fixtures/recognition"
DAY = "2026-12-09"


class ListRecognitionTests(unittest.TestCase):
    def test_retained_stable_rows_and_rebound_have_different_input_permissions(self):
        for name, stable in (("settlement-list-stable-dec09.png", True),
                             ("settlement-list-rebound-dec09.png", False)):
            with self.subTest(name=name), Image.open(FIXTURES / name) as image:
                state, details = settlement.recognize_settlement_page(image)
                self.assertEqual(state, "daily")
                if stable:
                    rows = {item: settlement.read_business_item(image, item, details)
                            for item in settlement.ITEMS}
                    self.assertEqual([rows[item]["status"] for item in settlement.ITEMS],
                                     ["empty", "absent", "empty"])
                    self.assertEqual(rows["restaurant_income"]["seconds"], 159)
                    self.assertEqual(rows["fishing_basket"]["seconds"], 390)
                else:
                    with self.assertRaisesRegex(ValueError, "verified top"):
                        settlement.read_business_item(image, "restaurant_income", details)

    def test_isolated_complete_fields_survive_merged_ocr_but_not_real_obstruction(self):
        with Image.open(FIXTURES / "settlement-list-stable-dec09.png") as image:
            original = settlement._entries
            entries = original(image)
            # Simulate a whole-frame caption merging the resource and grey
            # actions; crops must reread pixels, not extract its digits.
            merged = [(x, y, "奖励合并" if (1450 < x < 1980 and 35 < y < 90)
                       or (2070 < x < 2165 and 750 < y < 960) else text, score)
                      for x, y, text, score in entries]
            with patch.object(settlement, "_entries", side_effect=lambda frame:
                              merged if frame.size == image.size else original(frame)):
                state, details = settlement.recognize_settlement_page(image)
                self.assertEqual(state, "daily")
                self.assertEqual(details["resources"], ("1,238,863", "0/180", "0/60"))
                self.assertEqual(settlement.read_business_item(image, "restaurant_income", details)["status"], "empty")
                covered = image.copy()
                covered.paste("black", (2070, 760, 2165, 805))
                with self.assertRaisesRegex(ValueError, "action missing"):
                    settlement.read_business_item(covered, "restaurant_income", details)
        # A real completion toast hides the top resources. It is not an OCR
        # omission and cannot be used for navigation or accounting.
        with Image.open(FIXTURES / "settlement-header-ocr-dec09.png") as image:
            state, details = settlement.recognize_settlement_page(image)
            self.assertEqual(state, "unknown")
            self.assertEqual(details["error"], "resource counters unverified")

    def test_numeric_reread_keeps_confidence_grammar_and_uniqueness(self):
        image = Image.new("RGB", (100, 60))
        for entries in ([(10, 10, "1", .949)], [(10, 10, "奖励1", .999)],
                        [(10, 10, "1", .999)] * 2):
            with self.subTest(entries=entries), patch.object(settlement, "_entries", return_value=entries):
                self.assertIsNone(settlement._field(image, [], settlement.NUMBER, (0, 0, 70, 40)))

    def test_page_identity_during_rebound_waits_for_two_matching_layouts(self):
        image = Image.new("RGB", (2304, 1296))
        observed = []
        def wait(hwnd, logger, label, recognize):
            for offset, state in ((0, "daily"), (267, "daily"), (0, "unknown"),
                                  (0, "daily"), (1, "daily")):
                entries = [(400, 160 + offset, "狩猎场", .99),
                           (430, 592 + offset, "圣石洞穴", .99)]
                with patch.object(batch, "recognize_settlement_page", return_value=(state, {"texts": entries})):
                    ok, details = recognize(image)
                observed.append(ok)
            return image, details
        with patch.object(batch, "_wait", side_effect=wait), patch.object(batch, "swipe_ratio_logged") as swipe:
            batch._settled_list(1, MagicMock(), "post-scroll")
        self.assertEqual(observed, [False, False, False, False, True])
        swipe.assert_not_called()

    def test_unreadable_field_at_verified_top_does_not_trigger_another_swipe(self):
        image = Image.new("RGB", (2304, 1296))
        with patch.object(batch, "_settled_list", return_value=(image, {"texts": []})), \
                patch.object(batch, "read_business_item", side_effect=ValueError("timer missing")), \
                patch.object(batch, "business_at_top", return_value=True), \
                patch.object(batch, "swipe_ratio_logged") as swipe:
            logger = MagicMock()
            with self.assertRaisesRegex(RuntimeError, "timer missing"):
                batch._top(1, logger)
        swipe.assert_not_called()
        self.assertEqual(logger.event.call_args.kwargs["reason"], "timer missing")


class PendingAccountingTests(unittest.TestCase):
    def test_original_home_price_rows_business_and_reward_all_require_reverification(self):
        for failure in (None, "home", "price", "rows", "business", "reward"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as temporary, ExitStack() as stack:
                root = Path(temporary)
                evidence = root / "source.png"
                Image.new("RGB", (2304, 1296)).save(evidence)
                original = evidence.read_bytes()
                rows = {key: {"action": "完成", "y": 500} for key in ("costume", "gear", "content", "tasks")}
                rows["counts"] = [0, 0, 0, 0]
                business = {item: {"status": "ready", "seconds": 4000} for item in settlement.ITEMS}
                record = dict(mode="zero_price_claims", fee=0, reserved_at=(
                    datetime.now(settlement.GAME_ZONE) - timedelta(minutes=10)).isoformat(),
                    home_before=str(evidence), home_balances=[100, 200, 300], before=str(evidence),
                    business_before=str(evidence), reward=str(evidence), rows=rows, business=business, reward_kinds=3)
                stack.enter_context(patch.object(batch, "game_day_key", return_value=DAY))
                stack.enter_context(patch.object(batch, "recognize_season_home", return_value=(
                    True, {"balances": (100, 200, 299 if failure == "home" else 300)})))
                stack.enter_context(patch.object(batch, "recognize_settlement_page", return_value=(
                    "daily", {"resources": ("300", "0/180", "0/60")})))
                stack.enter_context(patch.object(batch, "verify_footer",
                    side_effect=RuntimeError("price unknown") if failure == "price" else None))
                actual_rows = {**rows, "counts": [0, 0, 0, 1]} if failure == "rows" else rows
                stack.enter_context(patch.object(batch, "read_claims", return_value=actual_rows))
                stack.enter_context(patch.object(batch, "_no_hunts"))
                stack.enter_context(patch.object(batch, "read_business_item", side_effect=lambda image, item, details:
                    {**business[item], "seconds": 3999} if failure == "business" else business[item]))
                stack.enter_context(patch.object(batch, "recognize_business_reward", return_value=(
                    failure != "reward", {"kinds": 3})))
                if failure:
                    with self.assertRaises(RuntimeError):
                        batch._pending_sources(record, DAY)
                else:
                    self.assertEqual(batch._pending_sources(record, DAY)[0], (100, 200, 300))
                self.assertEqual(evidence.read_bytes(), original)

    def run_resume(self, root, *, failure=None, growth=0, timer=100):
        image = Image.new("RGB", (2304, 1296))
        evidence = root / "evidence.png"
        image.save(evidence)
        day = "2026-12-08" if failure == "old-day" else DAY
        path = root / "state" / day / "batch.json"
        path.parent.mkdir(parents=True)
        reserved = datetime.now(settlement.GAME_ZONE) - timedelta(minutes=10)
        before = {item: {"status": "ready", "seconds": 4000} for item in settlement.ITEMS}
        before["regular_customers"] = {"status": "ready"}
        record = dict(version=1, item="batch", game_day=day, status="action_pending",
                      mode="zero_price_claims", fee=0, business=before,
                      home_balances=[100, 200, 300], reserved_at=reserved.isoformat())
        original = json.dumps(record)
        path.write_text(original, encoding="utf-8")
        changed = {item: {"status": "ready", "seconds": 4000 if failure == "timer" else timer}
                   for item in settlement.ITEMS}
        changed["regular_customers"] = {"status": "absent"}
        resources = ("299" if failure == "resources" else str(300 + growth), "0/180", "0/60")
        top = (image, {"resources": resources}, changed, str(evidence))
        next_top = (image, top[1], {item: {**row, "seconds": timer - 1} if "seconds" in row else row
                                  for item, row in changed.items()}, str(evidence)) if failure == "backward-timer" else top
        rows = {key: {"action": "完成"} for key in ("costume", "gear", "content")}
        rows.update(counts=[0, 0, 0, 1] if failure == "content" else [0, 0, 0, 0],
                    tasks={"ready": True})
        bottom = (image, {"resources": resources}, rows, str(evidence))
        with ExitStack() as stack:
            stack.enter_context(patch.object(batch, "STATE_ROOT", root / "state"))
            stack.enter_context(patch.object(settlement, "STATE_ROOT", root / "state"))
            stack.enter_context(patch.object(batch, "game_day_key", side_effect=(
                [DAY, DAY, "2026-12-10"] if failure == "rollover" else None), return_value=DAY))
            proof = stack.enter_context(patch.object(batch, "_pending_sources", return_value=((100, 200, 300), reserved),
                side_effect=RuntimeError("original reward missing; never replay") if failure == "proof" else None))
            stack.enter_context(patch.object(batch, "_original_fee_post", return_value=[str(evidence)] * 2,
                side_effect=RuntimeError("original post-fee evidence missing") if failure == "fee-proof" else None))
            window = stack.enter_context(patch.object(batch, "find_game_window", return_value=1))
            opening = stack.enter_context(patch.object(batch, "_open"))
            for name in ("_top", "_bottom"):
                stack.enter_context(patch.object(batch, name))
            stack.enter_context(patch.object(batch, "_sample", side_effect=[top, next_top, bottom, bottom]))
            stack.enter_context(patch.object(batch, "return_from_settlement", return_value=(failure != "home", "home missing")))
            home = (image, (100, 250, 300 + growth), str(evidence))
            home_sequence = None
            if failure == "baseline":
                home_sequence = [home, (image, (100, 251, 300 + growth), str(evidence))]
            elif failure == "end-resources":
                changed_home = (image, (100, 250, 301 + growth), str(evidence))
                home_sequence = [home, home, changed_home, changed_home]
            stack.enter_context(patch.object(batch, "_home", return_value=home,
                side_effect=home_sequence))
            click = stack.enter_context(patch.object(batch, "_click"))
            result = batch.run_settlement_batch(dry_run=False, log_root=root / "resume")
            click.assert_not_called()
            if failure in ("proof", "fee-proof", "old-day"):
                window.assert_not_called()
                opening.assert_not_called()
            if failure == "old-day":
                proof.assert_not_called()
        current = json.loads(path.read_text(encoding="utf-8"))
        if failure:
            self.assertEqual(path.read_text(encoding="utf-8"), original)
        else:
            self.assertEqual(current["status"], "completed")
            self.assertNotIn("tasks", current["coverage"])
        return result

    def test_pending_accounting_never_claims_and_keeps_failure_records(self):
        for failure in (None, "proof", "old-day", "timer", "resources", "content", "home", "rollover"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as temporary:
                ok, reason = self.run_resume(Path(temporary), failure=failure)
                self.assertEqual(ok, failure is None, reason)

    def test_incomplete_original_evidence_blocks_before_window_lookup(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "state" / DAY / "batch.json"
            path.parent.mkdir(parents=True)
            record = dict(version=1, item="batch", game_day=DAY, status="action_pending",
                          mode="zero_price_claims", fee=0, reserved_at="2026-12-09T08:00:00+08:00")
            path.write_text(json.dumps(record), encoding="utf-8")
            original = path.read_bytes()
            with patch.object(batch, "STATE_ROOT", root / "state"), \
                    patch.object(settlement, "STATE_ROOT", root / "state"), \
                    patch.object(batch, "game_day_key", return_value=DAY), \
                    patch.object(batch, "find_game_window") as window:
                self.assertFalse(batch.run_settlement_batch(dry_run=False, log_root=root / "logs")[0])
            window.assert_not_called()
            self.assertEqual(path.read_bytes(), original)

    def test_formal_phase_runs_owner_before_component_guard_and_never_falls_back_on_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for success in (True, False):
                order = []
                with patch.object(daily, "run_settlement_batch", side_effect=lambda **kwargs:
                                  (order.append("owner") or (success, "accounting"))), \
                        patch.object(settlement, "batch_covers", side_effect=lambda item:
                                     (order.append("guard") or True)), \
                        patch.object(daily, "_run_unbatched_free_gacha_phase") as fallback:
                    if success:
                        daily._run_free_gacha_phase(daily.MasterLogger(root / "master"), root / "phase")
                        self.assertEqual(order, ["owner", "guard"])
                    else:
                        with self.assertRaises(daily.DailyRunError):
                            daily._run_free_gacha_phase(daily.MasterLogger(root / "master"), root / "phase")
                        self.assertEqual(order, ["owner"])
                    fallback.assert_not_called()


if __name__ == "__main__":
    unittest.main()
