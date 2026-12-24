"""Entry point for the standalone Phoenix test runner executable.

From source:
    python run_tests.py
    python run_tests.py -k priority -q
    python run_tests.py tests/test_engine.py -q

From the PyInstaller executable:
    phoenix-tests.exe                 # runs the full suite; pauses before closing
    phoenix-tests.exe -q              # CLI mode, no pause, returns pytest exit code
    phoenix-tests.exe -k vision -q

The executable contains the tests, assets, configuration and all runtime
dependencies.  GUI tests automatically use the Qt offscreen platform.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def _bundle_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return Path(__file__).resolve().parent


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    frozen = bool(getattr(sys, "frozen", False))

    pause = False
    explicit_pause = None
    if "--pause" in args:
        args.remove("--pause")
        explicit_pause = True
    if "--no-pause" in args:
        args.remove("--no-pause")
        explicit_pause = False
    # Double-clicking the frozen exe (no arguments) keeps the window open so
    # the result can be read.  CLI invocations return immediately.
    if explicit_pause is not None:
        pause = explicit_pause
    elif frozen and not args:
        pause = True

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(errors="replace")
            except Exception:
                pass

    root = _bundle_root()
    tests_dir = root / "tests"
    if not tests_dir.is_dir():
        print(f"ERROR: tests directory not found: {tests_dir}", file=sys.stderr)
        if pause:
            try:
                input("Press Enter to close...")
            except EOFError:
                pass
        return 2

    if frozen and str(root) not in sys.path:
        sys.path.insert(0, str(root))

    try:
        import pytest
    except Exception as exc:  # pragma: no cover - packaging smoke test
        print(f"ERROR: pytest is not available in this build: {exc}", file=sys.stderr)
        if pause:
            try:
                input("Press Enter to close...")
            except EOFError:
                pass
        return 2

    # Default run: quiet full suite.  Extra arguments are passed to pytest;
    # with no explicit *.py path the bundled tests directory is appended.
    # The timeout marker is registered here because pytest-timeout is optional
    # in the frozen build (the marker is declarative only in this test-suite).
    marker_opt = ["-o", "markers=timeout: test timeout marker"]
    if args:
        has_explicit_file = any(arg.lower().endswith(".py") for arg in args)
        if has_explicit_file:
            resolved = []
            for arg in args:
                if arg.lower().endswith(".py") and not Path(arg).exists():
                    candidate = tests_dir / Path(arg).name
                    resolved.append(str(candidate) if candidate.is_file() else arg)
                else:
                    resolved.append(arg)
            command = [*marker_opt, *resolved]
        else:
            command = [*marker_opt, *args, str(tests_dir)]
    else:
        command = [*marker_opt, "-q", "-p", "no:cacheprovider", str(tests_dir)]

    print("Phoenix / Bees Farm Macro - test runner")
    print(f"Tests directory: {tests_dir}")
    print("pytest command: " + " ".join(command))
    print("-" * 72, flush=True)

    exit_code = 0
    try:
        exit_code = int(pytest.main(command))
    except SystemExit as exc:  # pytest may terminate via SystemExit
        exit_code = int(exc.code or 0)
    except Exception as exc:
        print(f"ERROR while running tests: {type(exc).__name__}: {exc}", file=sys.stderr)
        exit_code = 2

    print("-" * 72)
    print("RESULT: " + ("ALL TESTS PASSED" if exit_code == 0 else f"TESTS FAILED (exit code {exit_code})"))
    if pause:
        try:
            input("Press Enter to close...")
        except EOFError:
            pass
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
