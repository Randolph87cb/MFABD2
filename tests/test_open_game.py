from __future__ import annotations

import errno
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch


TOOLS_DIR = Path(__file__).resolve().parents[1] / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import open_game


# Recorded starter message: 安装磁盘空间不足。请清理空间后重试。[C:] 1149MB
DISK_SPACE_LOG = (
    "fefc92f5fb8a929bf69ce6befcf592a6eeec5a5d8ea29dbf8ea3fa90"
    "f3abeda49f91908eefed4f4f140c6d0a69786b6e7703074845"
)

# Final record from both 2026-12-03 failed launches (key alignment is 2).
ELEVATION_LOG = (
    "09243a21343f2c3b7a2f3e2a24312a6f2532383c33282b3d65242b223e39203a"
    "2e282f3a2a376f3f253e3f20363f292b366b6f1d32263c2c292e272022652a23"
    "3221283d333520606b6b4245"
)
# A successful launch's first record; also represents further log progress.
START_LOG = "1d3a24373b6f073a28273d093a2f37312a3d5a5d"


class StarterDiskSpaceTests(unittest.TestCase):
    def test_recorded_disk_space_failure_is_reported_without_retry(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            starter = root / "starter.exe"
            starter.touch()
            log = root / "starter-current.log"
            process = MagicMock()
            process.poll.return_value = None

            def launch(*_args: object, **_kwargs: object) -> MagicMock:
                # The failure can already be written before Popen returns.
                log.write_text(DISK_SPACE_LOG, encoding="ascii")
                return process

            with (
                patch("open_game.STARTER", starter),
                patch("open_game.STARTER_LOG_DIR", root),
                patch("open_game.find_game_window", return_value=0),
                patch("open_game.subprocess.Popen", side_effect=launch) as popen,
                patch("open_game.time.sleep") as sleep,
            ):
                with self.assertRaises(OSError) as caught:
                    open_game.open_game(timeout=120.0)

            self.assertEqual(caught.exception.errno, errno.ENOSPC)
            self.assertIn("insufficient disk space", str(caught.exception))
            self.assertIn(str(log), str(caught.exception))
            popen.assert_called_once()
            sleep.assert_not_called()
            process.terminate.assert_called_once_with()
            process.wait.assert_called_once_with(timeout=5.0)
            process.kill.assert_not_called()

    def test_old_disk_space_failure_does_not_poison_a_new_launch(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            starter = root / "starter.exe"
            starter.touch()
            (root / "starter-old.log").write_text(DISK_SPACE_LOG, encoding="ascii")
            process = MagicMock()
            with (
                patch("open_game.STARTER", starter),
                patch("open_game.STARTER_LOG_DIR", root),
                patch("open_game.find_game_window", side_effect=[0, 0, 123]),
                patch("open_game.subprocess.Popen", return_value=process),
                patch("open_game.time.sleep"),
            ):
                self.assertEqual(open_game.open_game(), 123)

            process.terminate.assert_not_called()

    def test_partial_and_unrelated_logs_are_not_failures(self) -> None:
        for content in (
            DISK_SPACE_LOG[:13],  # Odd-length hex while a write is in progress.
            "1d3a24373b6f073a28273d093a2f37312a3d5a5d",  # Start PmangStarter
            "not hex",
        ):
            with self.subTest(content=content), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                log = root / "starter-current.log"
                log.write_text(content, encoding="ascii")
                with patch("open_game.STARTER_LOG_DIR", root):
                    current = open_game._starter_log_activity()
                    self.assertIsNone(open_game._starter_disk_space_failure((), current))


class StarterElevationTests(unittest.TestCase):
    def run_startup(self, root: Path, contents: list[str], windows: list[int]):
        starter = root / "starter.exe"
        starter.touch()
        log = root / "starter-current.log"
        clock = [0.0]
        process = MagicMock()
        process.poll.return_value = None

        def launch(*_args, **_kwargs):
            log.write_text(contents[0], encoding="ascii")
            return process

        def sleep(_seconds):
            clock[0] += 1.0
            if len(contents) > 1:
                contents.pop(0)
                log.write_text(contents[0], encoding="ascii")

        with (
            patch.object(open_game, "STARTER", starter),
            patch.object(open_game, "STARTER_LOG_DIR", root),
            patch.object(open_game, "find_game_window", side_effect=windows),
            patch.object(open_game.subprocess, "Popen", side_effect=launch) as popen,
            patch.object(open_game.time, "monotonic", side_effect=lambda: clock[0]),
            patch.object(open_game.time, "sleep", side_effect=sleep),
        ):
            try:
                result = open_game.open_game(timeout=2)
            except (PermissionError, TimeoutError) as exc:
                result = exc
        return result, process, popen, clock[0]

    def test_recorded_elevation_stall_reports_permission_block_without_relaunch(self):
        with tempfile.TemporaryDirectory() as temporary:
            result, process, popen, elapsed = self.run_startup(
                Path(temporary), [ELEVATION_LOG], [0] * 8)
        self.assertIsInstance(result, open_game.LauncherUpdateRequired)
        self.assertIsInstance(result, PermissionError)
        self.assertEqual(result.errno, errno.EACCES)
        self.assertIn("complete the official launcher update interactively", str(result))
        self.assertIn("starter-current.log", str(result))
        self.assertEqual(elapsed, 2)  # Do not interrupt a potentially successful updater early.
        popen.assert_called_once()
        process.terminate.assert_called_once_with()
        process.wait.assert_called_once_with(timeout=5.0)

    def test_elevation_ends_download_wait_but_new_payload_can_restart_it(self):
        key = open_game.STARTER_LOG_XOR_KEY
        download = bytes(value ^ key[i % len(key)] for i, value in
                         enumerate(b"OnDownloadStarted: file:/game.diff")).hex()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            result, _, popen, elapsed = self.run_startup(
                root, [download, download + ELEVATION_LOG], [0] * 8)
            self.assertIsInstance(result, open_game.LauncherUpdateRequired)
            self.assertEqual(elapsed, 3)
            popen.assert_called_once()
            with patch.object(open_game, "STARTER_LOG_DIR", root):
                (root / "starter-next.log").write_text(download, encoding="ascii")
                current = open_game._starter_log_activity()
                self.assertTrue(open_game._starter_is_downloading((), current))
                self.assertIsNone(open_game._starter_elevation_block((), current))
                newest = root / "starter-third.log"
                for record, active in ((START_LOG[:5], False), (START_LOG, False), (START_LOG + download, True)):
                    newest.write_text(record, encoding="ascii")
                    self.assertIs(open_game._starter_is_downloading((), open_game._starter_log_activity()), active)

    def test_rotated_log_progress_invalidates_earlier_elevation_even_if_partial(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch.object(open_game, "STARTER_LOG_DIR", root):
                (root / "starter-01.log").write_text(ELEVATION_LOG, encoding="ascii")
                for data in (START_LOG, START_LOG[:5]):
                    (root / "starter-02.log").write_text(data, encoding="ascii")
                    self.assertIsNone(open_game._starter_elevation_block((), open_game._starter_log_activity()))

    def test_elevation_request_can_finish_and_produce_a_game_window(self):
        with tempfile.TemporaryDirectory() as temporary:
            result, process, popen, _ = self.run_startup(
                Path(temporary), [ELEVATION_LOG, ELEVATION_LOG + START_LOG], [0, 0, 0, 123])
        self.assertEqual(result, 123)
        popen.assert_called_once()
        process.terminate.assert_not_called()

    def test_later_records_are_not_misreported_as_an_elevation_block(self):
        with tempfile.TemporaryDirectory() as temporary:
            result, process, popen, _ = self.run_startup(
                Path(temporary), [ELEVATION_LOG + START_LOG], [0] * 12)
        self.assertIsInstance(result, TimeoutError)
        self.assertEqual(popen.call_count, open_game.STARTER_ATTEMPTS)
        self.assertEqual(process.terminate.call_count, open_game.STARTER_ATTEMPTS)

    def test_continuing_launcher_progress_can_exceed_stall_timeout(self):
        with tempfile.TemporaryDirectory() as temporary:
            result, process, popen, elapsed = self.run_startup(
                Path(temporary), [START_LOG * count for count in range(1, 6)],
                [0, 0, 0, 0, 0, 123])
        self.assertEqual(result, 123)
        self.assertGreater(elapsed, 2)
        popen.assert_called_once()
        process.terminate.assert_not_called()

    def test_unchanged_and_appended_historical_errors_do_not_poison_attempt(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            log = root / "starter-current.log"
            log.write_text(DISK_SPACE_LOG + ELEVATION_LOG, encoding="ascii")
            with patch.object(open_game, "STARTER_LOG_DIR", root):
                before = open_game._starter_log_activity()
                for suffix in ("", START_LOG, ELEVATION_LOG[:13]):
                    log.write_text(DISK_SPACE_LOG + ELEVATION_LOG + suffix, encoding="ascii")
                    current = open_game._starter_log_activity()
                    self.assertIsNone(open_game._starter_disk_space_failure(before, current))
                    self.assertIsNone(open_game._starter_elevation_block(before, current))

    def test_partial_record_is_rechecked_from_attempt_baseline_after_completion(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            log = root / "starter-current.log"
            with patch.object(open_game, "STARTER_LOG_DIR", root):
                before = open_game._starter_log_activity()
                log.write_text(ELEVATION_LOG[:13], encoding="ascii")
                self.assertIsNone(open_game._starter_elevation_block(before, open_game._starter_log_activity()))
                log.write_text(ELEVATION_LOG, encoding="ascii")
                self.assertEqual(open_game._starter_elevation_block(before, open_game._starter_log_activity()), log)


if __name__ == "__main__":
    unittest.main()
