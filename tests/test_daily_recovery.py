from __future__ import annotations

import json
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import daily_automation as daily
from daily_plan import REWARD_RECHECK_PHASE_IDS
from daily_supervisor import completion_report, latest_summary


class DailyRecoveryTests(unittest.TestCase):
    def run_offline(self, root, execute, recovery=(True, "home"), *, window=123, **kwargs):
        with ExitStack() as stack:
            for name, value in (("wait_for_network", True), ("find_game_window", window),
                                ("ensure_home", recovery)):
                stack.enter_context(patch.object(daily, name, return_value=value))
            stack.enter_context(patch.object(daily, "os"))
            stack.enter_context(patch.object(daily, "DesktopActivityGuard"))
            stack.enter_context(patch("builtins.print"))
            runner = stack.enter_context(patch.object(daily, "_execute_daily_phase", side_effect=execute))
            result = daily.run_daily(project_root=root, force=False, network_timeout=1, **kwargs)
        return result, [call.args[0] for call in runner.call_args_list]

    def test_multiple_failures_leave_evidence_but_run_later_rewards(self):
        def execute(phase, **kwargs):
            if phase in {"arena", "season_activity", "activity_rewards", "pass_rewards"}:
                raise daily.DailyRunError(phase + " failed")
            return "completed"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result, calls = self.run_offline(root, execute)
            state = json.loads((root / "state/daily_automation.json").read_text(encoding="utf-8"))
            summary = json.loads(next(root.glob("logs/daily/*/*/summary.json")).read_text(encoding="utf-8"))
            report = completion_report(root)
            event_path = next(root.glob("logs/daily/*/*/events.jsonl"))
            events = [json.loads(line) for line in event_path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(report["errors"], summary["failures"])
        self.assertEqual(result, 2)
        self.assertEqual(calls, list(daily.CURRENT_PHASE_IDS))
        self.assertEqual(state["phases"]["arena"]["status"], "failed")
        self.assertEqual(state["phases"]["mail_rewards"]["status"], "completed")
        self.assertEqual(set(summary["failures"]), {"arena", "season_activity", "activity_rewards", "pass_rewards"})
        phase_failures = [event for event in events
                          if event["stage"] in summary["failures"] and event["status"] == "error"]
        self.assertEqual(len(phase_failures), 4)
        self.assertTrue(all("将恢复主页后继续" in event["message"] for event in phase_failures))

    def test_cannot_restore_home_does_not_run_next_task_or_erase_original_failure(self):
        def execute(phase, **kwargs):
            if phase == "arena":
                raise daily.DailyRunError("arena original error")
            return "completed"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result, calls = self.run_offline(root, execute, recovery=(False, "unknown page"))
            summary = json.loads(next(root.glob("logs/daily/*/*/summary.json")).read_text(encoding="utf-8"))
        self.assertEqual(result, 2)
        self.assertEqual(calls[-1], "arena")
        self.assertNotIn("season_activity", calls)
        self.assertEqual(summary["failures"], {"arena": "arena original error"})
        self.assertEqual(summary["state"]["phases"]["season_activity"]["status"], "pending")

    def test_each_resume_rechecks_rewards_without_replaying_completed_consumption(self):
        fail = [True]
        def execute(phase, **kwargs):
            if phase == "arena" and fail[0]:
                fail[0] = False
                raise daily.DailyRunError("arena failed once")
            return "completed"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first, first_calls = self.run_offline(root, execute)
            second, second_calls = self.run_offline(root, execute)
            third, third_calls = self.run_offline(root, execute)
        self.assertEqual((first, second, third), (2, 0, 0))
        self.assertEqual(first_calls, list(daily.CURRENT_PHASE_IDS))
        rewards = [phase for phase in daily.CURRENT_PHASE_IDS if phase in REWARD_RECHECK_PHASE_IDS]
        self.assertEqual(second_calls, ["arena"] + rewards)
        self.assertEqual(third_calls, ["arena"] + rewards)

    def test_legacy_arena_failure_is_repairable_without_reopening_other_receipts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            def execute(phase, **kwargs):
                if phase in {"arena", "season_activity"}:
                    raise daily.DailyRunError("old receipt", repairable=False)
                return "completed"
            self.run_offline(root, execute)
            self.assertEqual(completion_report(root)["receipt_blocked"], ["season_activity"])

    def test_failed_draw_resume_requires_home_before_batch_and_retains_failure_if_blocked(self):
        def execute(phase, **kwargs):
            if phase == "free_gacha":
                raise daily.DailyRunError("network_timeout")
            return "completed"

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first, calls = self.run_offline(root, execute, recovery=(False, "dialog"))
            self.assertEqual((first, calls), (2, ["start", "quick_hunt", "free_gacha"]))
            second, calls = self.run_offline(root, execute, recovery=(False, "dialog"))
            self.assertEqual((second, calls), (2, []))
            state = json.loads((root / "state/daily_automation.json").read_text("utf-8"))
            self.assertEqual(state["phases"]["free_gacha"]["error"], "network_timeout")
            third, calls = self.run_offline(root, execute)
            self.assertEqual(third, 2)
            self.assertEqual(calls, list(daily.CURRENT_PHASE_IDS)[2:])
            state = json.loads((root / "state/daily_automation.json").read_text("utf-8"))
            self.assertEqual(state["phases"]["free_gacha"]["status"], "failed")
            self.assertEqual(state["phases"]["mail_rewards"]["status"], "completed")

    def test_claims_recovery_failure_keeps_earlier_errors_and_stops_before_prayer(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(daily, "ensure_home", side_effect=[
                    (True, "home"), (True, "home"), (False, "recovery stalled")]), \
                patch.object(daily, "run_business_management", return_value=(False, "batch pending")), \
                patch.object(daily, "run_restaurant_decor_recheck", return_value=(False, "entry unknown")), \
                patch.object(daily, "run_plaza_prayer") as prayer:
            with self.assertRaisesRegex(daily.DailyRunError, "batch pending.*entry unknown.*recovery stalled"):
                daily._execute_daily_phase("daily_claims", master=MagicMock(), run_root=Path(directory))
            prayer.assert_not_called()

    def test_stage_failure_preserves_technical_reason_for_summary_and_repair(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(daily.DailyRunError, "OCR merged balance with distant speech"):
                daily._require_phase(MagicMock(), "restaurant_decor_recheck",
                                     lambda **kwargs: (False, "OCR merged balance with distant speech"),
                                     log_root=Path(directory))

    def test_login_failure_remains_global_and_forced_phase_remains_isolated(self):
        def execute(phase, **kwargs):
            raise daily.DailyRunError("failed")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result, calls = self.run_offline(root, execute)
            event_path = next(root.glob("logs/daily/*/*/events.jsonl"))
            events = [json.loads(line) for line in event_path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual((result, calls), (2, ["start"]))
        failure = next(event for event in events if event["stage"] == "start" and event["status"] == "error")
        self.assertIn("当前运行停止", failure["message"])
        self.assertEqual(failure["technical_reason"], "failed")
        with tempfile.TemporaryDirectory() as directory:
            result, calls = self.run_offline(Path(directory), lambda *a, **k: "completed", force_phase="arena")
        self.assertEqual((result, calls), (0, ["arena"]))

    def test_only_confirmed_update_stall_marks_start_or_resume_for_manual_update(self):
        for resume in (False, True):
            for error_type in (daily.LauncherUpdateRequired, PermissionError):
                error = error_type(13, "launcher diagnostic (log: starter-current.log)")
                with (self.subTest(resume=resume, error=error_type), tempfile.TemporaryDirectory() as directory,
                      patch.object(daily, "open_game", side_effect=error) as launch,
                      patch.object(daily, "safe_capture_client") as capture,
                      patch.object(daily, "click_client") as click):
                    root = Path(directory)
                    if resume:
                        self.run_offline(root, lambda *args, **kwargs: "completed")
                    result, calls = self.run_offline(root, daily._execute_daily_phase, window=0)
                    self.assertEqual((result, calls), (2, [] if resume else ["start"]))
                    failure = next(root.glob("logs/daily/*/*/**/failure.txt"))
                    self.assertIn(repr(error), failure.read_text(encoding="utf-8"))
                    summary = json.loads(latest_summary(root).read_text(encoding="utf-8"))
                    self.assertEqual(summary["result"], "failed")
                    self.assertIs(summary["launcher_update_required"], error_type is daily.LauncherUpdateRequired)
                    self.assertIn("starter-current.log", summary["reason"])
                    self.assertEqual(set(summary["failures"]), set(calls))
                    self.assertEqual(summary["state"]["phases"]["start"]["status"], "completed" if resume else "failed")
                    self.assertEqual(completion_report(root)["receipt_blocked"], [])
                    launch.assert_called_once()
                    capture.assert_not_called()
                    click.assert_not_called()

    def test_launcher_permission_block_keeps_failure_evidence_without_game_input(self):
        error = PermissionError(13, "official launcher update is stalled requesting administrator privileges")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with (
                patch.object(daily, "find_game_window", return_value=0),
                patch.object(daily, "open_game", side_effect=error),
                patch.object(daily, "safe_capture_client") as capture,
                patch.object(daily, "click_client") as click,
            ):
                ok, reason = daily.enter_game_logged(timeout=240, log_root=root)
            failure = (root / "failure.txt").read_text(encoding="utf-8")
            events = [json.loads(line) for line in (root / "events.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertFalse(ok)
        self.assertIn("PermissionError", reason)
        self.assertIn(repr(error), reason)
        self.assertEqual(failure.strip(), reason)
        self.assertEqual(events[-1]["reason"], reason)
        capture.assert_not_called()
        click.assert_not_called()


if __name__ == "__main__":
    unittest.main()
