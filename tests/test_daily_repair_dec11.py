"""Enabled business buttons do not invalidate a proven settlement timer reset."""
import copy
import json
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import daily_settlement as settlement
import settlement_batch as batch

FIXTURES = Path(__file__).parent / "fixtures/recognition"
DAY = "2026-12-11"


class ResidualBusinessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.samples = []
        for name in ("settlement-business-before-dec11.png", "settlement-business-residual-dec11-1.png",
                     "settlement-business-residual-dec11-2.png", "settlement-claims-grey-dec10.png"):
            path = FIXTURES / name
            with Image.open(path) as source:
                image = source.convert("RGB")
            state, details = settlement.recognize_settlement_page(image)
            assert state == "daily", details
            rows = ({item: settlement.read_business_item(image, item, details) for item in settlement.ITEMS}
                    if len(cls.samples) < 3 else batch.read_claims(image, details))
            cls.samples.append((image, details, rows, str(path.resolve())))

    def test_real_enabled_buttons_have_lower_continuous_timers_and_no_customers(self):
        before, first, second = [sample[2] for sample in self.samples[:3]]
        for item, original, times in (("restaurant_income", 86336, (643, 647)),
                                      ("fishing_basket", 86335, (942, 946))):
            self.assertEqual(before[item]["seconds"], original)
            self.assertEqual([row[item]["status"] for row in (before, first, second)], ["ready"] * 3)
            self.assertEqual((first[item]["seconds"], second[item]["seconds"]), times)
            self.assertTrue(settlement.same_business_source(first[item], second[item]))
        self.assertEqual((first["regular_customers"]["status"], second["regular_customers"]["status"]),
                         ("absent", "absent"))
        # A recognizer must still reject a physically obscured timer; an enabled
        # button by itself cannot authorize accounting or another claim.
        image, details, rows, _ = self.samples[1]
        covered = image.copy()
        y = rows["restaurant_income"]["title_y"]
        covered.paste("black", (490, y + 23, 625, y + 70))
        with self.assertRaisesRegex(ValueError, "timer missing"):
            settlement.read_business_item(covered, "restaurant_income", details)

    def account(self, root, *, delayed=False, failure=None):
        before, first, second, bottom = copy.deepcopy(self.samples)
        # The list fixture is from an earlier day. Keep its parsed row content,
        # while the transaction currency remains the current source currency.
        bottom = bottom[0], first[1], bottom[2], bottom[3]
        balances = (193256, 124669676, 1240503)
        record = dict(version=1, item="batch", game_day=DAY, status="action_pending",
                      mode="zero_price_claims", fee=0, business=before[2], home_balances=balances,
                      reward=before[3])
        if delayed:
            record.update(accounting_balances=balances, reconciliation="same_day_readonly",
                          fee_post=[first[3], second[3]], accounting_home_before=[before[3]] * 2)
        if failure == "unchanged":
            first[2]["restaurant_income"]["seconds"] = before[2]["restaurant_income"]["seconds"]
        elif failure == "missing-timer":
            del first[2]["restaurant_income"]["seconds"]
        elif failure == "backwards":
            second[2]["restaurant_income"]["seconds"] = first[2]["restaurant_income"]["seconds"] - 1
        elif failure == "jump":
            second[2]["restaurant_income"]["seconds"] = first[2]["restaurant_income"]["seconds"] + 61
        elif failure == "customers":
            second[2]["regular_customers"] = {"status": "ready"}
        elif failure == "newly-ready":
            record["business"]["restaurant_income"]["status"] = "empty"
        elif failure == "missing-source-timer":
            del record["business"]["restaurant_income"]["seconds"]
        elif failure == "resources":
            first[1]["resources"] = ("1,240,502", "0/180", "0/60")
        path = root / "state" / DAY / "batch.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(record), encoding="utf-8")
        original = path.read_bytes()
        with ExitStack() as stack:
            for name in ("_top", "_bottom"):
                stack.enter_context(patch.object(batch, name))
            stack.enter_context(patch.object(batch, "_sample", side_effect=[first, second, bottom, bottom]))
            stack.enter_context(patch.object(batch, "return_from_settlement", return_value=(failure != "home", "home missing")))
            stack.enter_context(patch.object(batch, "_home", return_value=(first[0], balances, first[3])))
            stack.enter_context(patch.object(batch, "game_day_key", return_value=DAY))
            stack.enter_context(patch.object(settlement, "game_day_key", return_value=DAY))
            stack.enter_context(patch.object(settlement, "STATE_ROOT", root / "state"))
            click = stack.enter_context(patch.object(batch, "_click"))
            try:
                ok, reason = batch._account_batch(1, batch.RunLogger(root / "logs"), record, path, DAY)
                self.assertTrue(ok, reason)
                for item in (*settlement.ITEMS, "free_gacha", "plaza_prayer"):
                    self.assertTrue(settlement.batch_covers(item), item)
                self.assertFalse(settlement.batch_covers("tasks"))
            except RuntimeError:
                if failure is None:
                    raise
                self.assertEqual(path.read_bytes(), original)
            else:
                self.assertIsNone(failure, "invalid postconditions must remain pending")
            click.assert_not_called()

    def test_first_and_delayed_accounting_finish_same_real_rows_without_reclaiming(self):
        for delayed in (False, True):
            with self.subTest(delayed=delayed), tempfile.TemporaryDirectory() as temporary:
                self.account(Path(temporary), delayed=delayed)

    def test_enabled_button_never_replaces_reset_continuity_resources_or_home(self):
        for failure in ("unchanged", "missing-timer", "backwards", "jump", "customers", "newly-ready",
                        "missing-source-timer", "resources", "home"):
            for delayed in (False, True):
                with self.subTest(failure=failure, delayed=delayed), tempfile.TemporaryDirectory() as temporary:
                    self.account(Path(temporary), delayed=delayed, failure=failure)


if __name__ == "__main__":
    unittest.main()
