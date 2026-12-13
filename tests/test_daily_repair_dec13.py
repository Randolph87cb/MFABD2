"""Log retention must not destroy the evidence required by transaction gates."""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import chdir, redirect_stderr
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import daily_supervisor as supervisor
import season_quick as quick

NOW = datetime(2026, 12, 13, 8, 30, tzinfo=timezone.utc)


def age(directory):
    timestamp = (NOW - timedelta(days=8)).timestamp()
    for path in [*directory.rglob("*"), directory]:
        os.utime(path, (timestamp, timestamp))


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


class ReceiptRetentionTests(unittest.TestCase):
    def test_expired_completed_evidence_survives_and_next_day_remains_eligible(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            evidence = root / "logs/daily/2026-12-05/run/season-quick"
            evidence.mkdir(parents=True)
            files = [evidence / name for name in ("reward.png", "post-1.png", "post-2.png", "home.png")]
            for path in files:
                path.write_bytes(b"retained evidence")
            record = dict(version=1, game_day="2026-12-05", stage=5, status="completed",
                          reward=str(files[0]), post=[str(path) for path in files[1:3]],
                          home_screenshot=str(files[3]), reserved_at="2026-12-05T08:30:00+08:00")
            journal = root / "state/season_quick/2026-12-05.json"
            write_json(journal, record)
            original = journal.read_bytes()
            unused = root / "logs/daily/2026-12-04"
            unused.mkdir()
            (unused / "event.log").write_text("unreferenced", encoding="utf-8")
            for day in (evidence.parents[1], unused):
                age(day)

            # Retention runs before the stage loader, just as in production.
            removed = supervisor.prune_old_logs(root, now=NOW)
            self.assertEqual(removed, [unused.resolve()])
            with patch.object(quick, "STATE_ROOT", journal.parent):
                self.assertIsNone(quick._load("2026-12-13"))
                self.assertEqual(quick._load("2026-12-05"), record)
            self.assertEqual(journal.read_bytes(), original)
            self.assertTrue(all(path.read_bytes() == b"retained evidence" for path in files))

    def test_pending_log_root_relative_nested_paths_and_missing_images_protect_the_day(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            days = [root / "logs" / group / "2026-12-05" for group in ("daily", "recovery", "daily-check")]
            for day in days:
                day.mkdir(parents=True)
                (day / "events.jsonl").write_text("original failure", encoding="utf-8")
                age(day)
            records = (
                ("weekly_lastnight/2026-12-07.json", dict(status="action_pending", log_root=str(days[0] / "run"))),
                ("daily_settlement/2026-12-05/batch.json", dict(status="action_pending", post=[
                    {"screenshot": "logs/recovery/2026-12-05/run/missing.png"}])),
                ("settlement_arena/2026-12-05.json", dict(status="action_pending", source=str(days[2] / "missing.png"))),
            )
            for name, record in records:
                write_json(root / "state" / name, record)
            before = {path: path.read_bytes() for path in (root / "state").rglob("*.json")}
            # Relative references are project-relative, independent of the caller's cwd.
            with chdir(root.parent):
                self.assertEqual(supervisor.prune_old_logs(root, now=NOW), [])
            self.assertTrue(all((day / "events.jsonl").is_file() for day in days))
            self.assertEqual({path: path.read_bytes() for path in before}, before)

    def test_nested_active_file_and_active_parent_both_prevent_cleanup(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            day = root / "logs/supervisor/2026-12-05"
            day.mkdir(parents=True)
            active = day / "run/supervisor.log"
            active.parent.mkdir()
            active.write_text("active", encoding="utf-8")
            age(day)
            for protected in (active, root / "logs/supervisor"):
                self.assertEqual(supervisor.prune_old_logs(root, now=NOW, active_paths=[protected]), [])
                self.assertEqual(active.read_text(encoding="utf-8"), "active")

    def test_unreadable_state_skips_cleanup_without_rewriting_or_raising(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            day = root / "logs/daily/2026-12-05"
            day.mkdir(parents=True)
            age(day)
            journal = root / "state/season_quick/2026-12-05.json"
            journal.parent.mkdir(parents=True)
            journal.write_bytes(b"{unfinished")
            warning = io.StringIO()
            with redirect_stderr(warning):
                self.assertEqual(supervisor.prune_old_logs(root, now=NOW), [])
            self.assertTrue(day.is_dir())
            self.assertIn(str(journal), warning.getvalue())
            self.assertEqual(journal.read_bytes(), b"{unfinished")


class SeasonEvidenceDiagnosticsTests(unittest.TestCase):
    def test_deleted_historical_evidence_reports_its_journal_and_blocks_all_input(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            missing = root / "logs/daily/2026-12-05/run/reward.png"
            journal = root / "state/season_quick/2026-12-05.json"
            write_json(journal, dict(version=1, game_day="2026-12-05", stage=5, status="completed",
                                     reward=str(missing), post=[str(missing)] * 2, home_screenshot=str(missing),
                                     reserved_at="2026-12-05T08:30:00+08:00"))
            before = journal.read_bytes()
            with patch.object(quick, "STATE_ROOT", journal.parent), \
                    patch.object(quick, "game_day_key", return_value="2026-12-13"), \
                    patch.object(quick, "find_game_window") as window, patch.object(quick, "_click") as click:
                ok, reason = quick.run_season_quick(dry_run=False, log_root=root / "repair")
                self.assertFalse(ok)
                for detail in (str(journal), str(missing), "day=2026-12-05", "current_day=2026-12-13", "never replay"):
                    self.assertIn(detail, reason)
                window.assert_not_called()
                click.assert_not_called()
            self.assertEqual(journal.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
