"""A delayed audit separates transaction cost evidence from current balances."""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import daily_settlement as settlement
import settlement_batch as batch
import test_daily_repair_dec09 as previous

FIXTURES, DAY = previous.FIXTURES, previous.DAY


class DelayedAccountingTests(unittest.TestCase):
    def test_real_delayed_frame_keeps_complete_resources_and_accumulated_rows(self):
        with Image.open(FIXTURES / "settlement-delayed-accounting-dec09.png") as image:
            state, details = settlement.recognize_settlement_page(image)
            self.assertEqual(state, "daily")
            self.assertEqual(details["resources"], ("1,239,733", "0/180", "0/60"))
            income = settlement.read_business_item(image, "restaurant_income", details)
            basket = settlement.read_business_item(image, "fishing_basket", details)
            self.assertEqual((income["status"], income["seconds"]), ("ready", 2462))
            self.assertEqual((basket["status"], basket["seconds"]), ("ready", 2693))

    def test_reward_increases_and_residual_timers_do_not_replay_claims(self):
        harness = previous.PendingAccountingTests()
        for growth in (1, 870, 5000):
            with self.subTest(growth=growth), tempfile.TemporaryDirectory() as temporary:
                ok, reason = harness.run_resume(Path(temporary), growth=growth, timer=1500)
                self.assertTrue(ok, reason)

    def test_original_fee_gap_current_balance_loss_and_backwards_timer_stay_pending(self):
        harness = previous.PendingAccountingTests()
        for failure in ("fee-proof", "resources", "timer", "backward-timer", "baseline", "end-resources"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as temporary:
                ok, _ = harness.run_resume(Path(temporary), growth=870, timer=1500, failure=failure)
                self.assertFalse(ok)

    def seed_events(self, root, *, actual=False):
        paths = [root / "after-1.png", root / "after-2.png"]
        for path, name in zip(paths, ("settlement-list-stable-dec09.png", "settlement-list-rebound-dec09.png")):
            if actual:
                shutil.copyfile(FIXTURES / name, path)
            else:
                Image.new("RGB", (2304, 1296)).save(path)
        values = ("1,238,863", "0/180", "0/60") if actual else ("300", "0/180", "0/60")
        events = [dict(action="click", key="daily_batch_once"), dict(action="click", key="batch_dismiss_reward")]
        events += [dict(action="wait_recognition", screenshot=str(path),
                        details=dict(state="daily", resources=values)) for path in paths]
        record = dict(reward=str(root / "reward.png"), home_balances=[100, 200, int(values[0].replace(",", ""))])
        return paths, values, events, record

    def test_original_cost_proof_rereads_two_actual_captures(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            paths, _, events, record = self.seed_events(root, actual=True)
            (root / "events.jsonl").write_text("\n".join(json.dumps(row) for row in events), encoding="utf-8")
            self.assertEqual(batch._original_fee_post(record), [str(path) for path in paths])
            # Logged resources cannot make a physically covered field readable.
            with Image.open(paths[1]) as source:
                covered = source.copy()
            covered.paste("black", (1480, 35, 1680, 90))
            covered.save(paths[1])
            with self.assertRaisesRegex(RuntimeError, "post-fee evidence missing"):
                batch._original_fee_post(record)

    def test_wrong_cost_missing_capture_overwrite_and_second_dispatch_cannot_supply_proof(self):
        for failure in ("cost", "logged", "missing", "overwrite", "dispatch", "order"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                paths, values, events, record = self.seed_events(root)
                if failure == "missing":
                    paths[1].unlink()
                elif failure == "overwrite":
                    events.append(dict(action="wait_recognition", screenshot=str(paths[1]), details=dict(state="unknown")))
                elif failure == "dispatch":
                    events.append(dict(action="click", key="daily_batch_once"))
                elif failure == "order":
                    events[0], events[1] = events[1], events[0]
                elif failure == "logged":
                    events[-1]["details"]["resources"] = ("301", "0/180", "0/60")
                (root / "events.jsonl").write_text("\n".join(json.dumps(row) for row in events), encoding="utf-8")
                with patch.object(batch, "recognize_settlement_page", return_value=(
                        "daily", {"resources": ("299", "0/180", "0/60") if failure == "cost" else values})):
                    with self.assertRaises(RuntimeError):
                        batch._original_fee_post(record)

    def test_completed_reconciliation_retains_original_cost_and_current_baseline_evidence(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            evidence, fee = root / "page.png", root / "fee.png"
            for path in (evidence, fee):
                Image.new("RGB", (2304, 1296)).save(path)
            record = dict(version=1, game_day=DAY, item="batch", status="completed", mode="zero_price_claims",
                          fee=0, fee_verified=True, reward=str(evidence), post=[str(evidence)] * 2,
                          home=[str(evidence)] * 2, post_business=[str(evidence)] * 2,
                          reconciliation="same_day_readonly", fee_post=[str(fee)] * 2,
                          accounting_home_before=[str(evidence)] * 2, accounting_balances=[100, 200, 1170])
            path = root / "batch.json"
            path.write_text(json.dumps(record), encoding="utf-8")
            self.assertEqual(settlement._load_record(path, DAY, "batch")["status"], "completed")
            fee.unlink()
            with self.assertRaisesRegex(ValueError, "reconciliation evidence missing"):
                settlement._load_record(path, DAY, "batch")


if __name__ == "__main__":
    unittest.main()
