from __future__ import annotations

import sys
from pathlib import Path

import pytest

import run as run_entry


def test_normalize_argv_maps_default_and_options_to_gui() -> None:
    assert run_entry.normalize_argv([]) == ["gui", "--mode", "simulate"]
    assert run_entry.normalize_argv(["--mode", "replay", "--frames", "x"]) == [
        "gui",
        "--mode",
        "replay",
        "--frames",
        "x",
    ]
    assert run_entry.normalize_argv(["--skip-first-run", "--smoke-test-ms", "100"]) == [
        "gui",
        "--skip-first-run",
        "--smoke-test-ms",
        "100",
    ]
    assert run_entry.normalize_argv(["--help"]) == ["gui", "--help"]
    assert run_entry.normalize_argv(["simulate", "--duration", "1"]) == ["simulate", "--duration", "1"]
    assert run_entry.normalize_argv(["replay", "--frames", "dir"]) == ["replay", "--frames", "dir"]
    assert run_entry.normalize_argv(["catalog"]) == ["catalog"]
    assert run_entry.normalize_argv(["gui", "--mode", "live_vision"]) == ["gui", "--mode", "live_vision"]


def test_run_main_passes_normalized_arguments_to_cli(monkeypatch) -> None:
    captured: list[list[str]] = []

    def fake_cli(args):
        captured.append(list(args))
        return 0

    import engine.cli

    monkeypatch.setattr(engine.cli, "main", fake_cli)
    assert run_entry.main([]) == 0
    assert run_entry.main(["--mode", "real", "--allow-real-input"]) == 0
    assert run_entry.main(["simulate", "--duration", "2"]) == 0
    assert captured == [
        ["gui", "--mode", "simulate"],
        ["gui", "--mode", "real", "--allow-real-input"],
        ["simulate", "--duration", "2"],
    ]


def test_run_main_handles_cli_exit_and_unexpected_errors(monkeypatch) -> None:
    import engine.cli

    def exit_cli(args):
        raise SystemExit(3)

    monkeypatch.setattr(engine.cli, "main", exit_cli)
    assert run_entry.main(["catalog"]) == 3

    def crash_cli(args):
        raise RuntimeError("boom")

    monkeypatch.setattr(engine.cli, "main", crash_cli)
    fatal: list[str] = []
    monkeypatch.setattr(run_entry, "_show_fatal", lambda message, details: fatal.append(message))
    assert run_entry.main(["catalog"]) == 2
    assert fatal == ["RuntimeError: boom"]


def test_forgiving_cli_paths_and_run_entry_parse_options() -> None:
    root = Path(__file__).resolve().parents[1]
    # main.py remains a thin backward-compatible launcher.
    main_text = (root / "main.py").read_text(encoding="utf-8")
    assert "from run import main" in main_text
    start_bat = (root / "start.bat").read_text(encoding="utf-8")
    assert "run.py" in start_bat and "requirements.txt" in start_bat and "pause" in start_bat
    spec = (root / "PhoenixMacro.spec").read_text(encoding="utf-8")
    assert 'name="PhoenixMacro"' in spec and "console=False" in spec
    assert "run.py" in spec and "assets" in spec


def test_cli_gui_parser_accepts_new_modes_and_options() -> None:
    from engine.cli import build_parser

    parser = build_parser()
    args = parser.parse_args(
        [
            "gui",
            "--mode",
            "live_vision",
            "--region",
            "0,0,640,360",
            "--skip-first-run",
            "--smoke-test-ms",
            "100",
        ]
    )
    assert args.mode == "live_vision"
    assert args.region == "0,0,640,360"
    assert args.skip_first_run is True and args.smoke_test_ms == 100
    for mode in ("simulate", "replay", "real"):
        assert parser.parse_args(["gui", "--mode", mode]).mode == mode
    probe_args = parser.parse_args(["probe", "--duration", "1", "--startup-grace-ms", "0"])
    assert probe_args.startup_grace_ms == 0 and probe_args.profiles_dir is None
    lang_args = parser.parse_args(["gui", "--language", "en_US"])
    assert lang_args.language == "en_US"
    assert parser.parse_args(["gui"]).language is None
