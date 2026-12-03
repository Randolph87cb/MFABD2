"""Open BrownDust II through the Neowiz starter protocol."""

from __future__ import annotations

import argparse
import ctypes
import errno
import subprocess
import time
from ctypes import wintypes
from pathlib import Path

from win32_dpi import enable_dpi_awareness


enable_dpi_awareness()


STARTER = Path(r"C:\ProgramData\Neowiz\Browndust2Starter\Browndust2Starter.exe")
STARTER_LOG_DIR = STARTER.parent / "Log"
PROTOCOL_ARG = "browndust2:games/10000002?usn=0"
WINDOW_CLASS = "UnityWndClass"
WINDOW_TITLE = "BrownDust II"
STARTER_ATTEMPTS = 2
STARTER_LOG_XOR_KEY = b"NNEEOOWWIIZZ"

user32 = ctypes.windll.user32
EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)


def _class_name(hwnd: int) -> str:
    buffer = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buffer, len(buffer))
    return buffer.value


def _window_text(hwnd: int) -> str:
    buffer = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buffer, len(buffer))
    return buffer.value


def find_game_window() -> int:
    found = wintypes.HWND(0)

    def callback(hwnd: int, _lparam: int) -> bool:
        nonlocal found
        if not user32.IsWindowVisible(hwnd):
            return True
        if _class_name(hwnd) != WINDOW_CLASS:
            return True
        if WINDOW_TITLE not in _window_text(hwnd):
            return True
        found = wintypes.HWND(hwnd)
        return False

    user32.EnumWindows(EnumWindowsProc(callback), 0)
    return int(found.value or 0)


def _starter_log_activity() -> tuple[tuple[str, int, int], ...]:
    if not STARTER_LOG_DIR.exists():
        return ()
    try:
        return tuple(
            sorted(
                (path.name, stat.st_size, stat.st_mtime_ns)
                for path in STARTER_LOG_DIR.glob("starter-*.log")
                if (stat := path.stat())
            )
        )
    except OSError:
        return ()


def _stop_stalled_starter(process: subprocess.Popen[bytes]) -> None:
    """Stop only the starter process launched by this automation attempt."""
    try:
        if process.poll() is not None:
            return
        process.terminate()
        try:
            process.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5.0)
    except OSError:
        return


def _starter_log_message(
    previous: tuple[tuple[str, int, int], ...],
    current: tuple[tuple[str, int, int], ...],
    messages: tuple[bytes, ...],
    *,
    terminal: bool = False,
) -> Path | None:
    """Match this attempt's records in the starter's XOR-obfuscated hex log."""
    old = {name: (size, modified) for name, size, modified in previous}
    for name, size, modified in current:
        if old.get(name) == (size, modified):
            continue
        path = STARTER_LOG_DIR / name
        try:
            # A log can be appended across launches. Historical errors must not
            # poison this attempt; keep the baseline fixed until it finishes.
            old_size = old.get(name, (0, 0))[0]
            with path.open("rb") as stream:
                stream.seek(old_size if size >= old_size else 0)
                data = bytes.fromhex(stream.read().decode("ascii"))
        except (OSError, UnicodeError, ValueError):
            # A partial write is not evidence of failure; keep waiting.
            continue
        # Each logger call resets the key, so records need not share alignment.
        for message in messages:
            for offset in range(len(STARTER_LOG_XOR_KEY)):
                encoded = bytes(
                    value ^ STARTER_LOG_XOR_KEY[(index + offset) % len(STARTER_LOG_XOR_KEY)]
                    for index, value in enumerate(message)
                )
                matched = data.endswith(encoded) if terminal else encoded in data
                if matched:
                    return path
    return None


def _starter_disk_space_failure(
    previous: tuple[tuple[str, int, int], ...],
    current: tuple[tuple[str, int, int], ...],
) -> Path | None:
    return _starter_log_message(previous, current, (
        "安装磁盘空间不足".encode("gbk"),
        b"Not enough disk space to install.",
    ))


def _starter_elevation_block(
    previous: tuple[tuple[str, int, int], ...],
    current: tuple[tuple[str, int, int], ...],
) -> Path | None:
    # Requesting elevation is normal during a successful update. It is a
    # blocker only if it is still the final record after the stall deadline.
    message = b"Launcher update requires administrator privileges. Requesting elevation..."
    return _starter_log_message(previous, current, (
        message + b"\r\r\n", message + b"\r\n",
    ), terminal=True)


def open_game(timeout: float = 90.0) -> int:
    hwnd = find_game_window()
    if hwnd:
        return hwnd

    if not STARTER.exists():
        raise FileNotFoundError(f"starter not found: {STARTER}")

    for _attempt in range(1, STARTER_ATTEMPTS + 1):
        attempt_logs = log_activity = _starter_log_activity()
        process = subprocess.Popen(
            [str(STARTER), PROTOCOL_ARG],
            cwd=str(STARTER.parent),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        last_activity = time.monotonic()
        while True:
            hwnd = find_game_window()
            if hwnd:
                return hwnd

            current_log_activity = _starter_log_activity()
            if current_log_activity != log_activity:
                failure_log = _starter_disk_space_failure(attempt_logs, current_log_activity)
                if failure_log is not None:
                    _stop_stalled_starter(process)
                    raise OSError(
                        errno.ENOSPC,
                        f"starter reports insufficient disk space; free installation drive space "
                        f"before retrying (log: {failure_log})",
                    )
                log_activity = current_log_activity
                last_activity = time.monotonic()
            elif time.monotonic() - last_activity >= timeout:
                elevation_log = _starter_elevation_block(attempt_logs, current_log_activity)
                if elevation_log is not None:
                    _stop_stalled_starter(process)
                    raise PermissionError(
                        errno.EACCES,
                        "official launcher update is stalled requesting administrator privileges; "
                        "complete the official launcher update interactively before retrying "
                        f"(log: {elevation_log})",
                    )
                break
            time.sleep(1)

        _stop_stalled_starter(process)

    raise TimeoutError(
        "game window not found; starter made no progress for "
        f"{timeout:.0f}s on {STARTER_ATTEMPTS} attempts"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Open BrownDust II and wait for the Unity window.")
    parser.add_argument("--timeout", type=float, default=90.0)
    args = parser.parse_args()

    hwnd = open_game(args.timeout)
    print(f"game_window=0x{hwnd:X} title={WINDOW_TITLE} class={WINDOW_CLASS}")


if __name__ == "__main__":
    main()
