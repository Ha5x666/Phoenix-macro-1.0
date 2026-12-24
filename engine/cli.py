"""Headless and GUI entry points for Phoenix / Bees Farm Macro."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Sequence

from config import paths
from config.catalog import Catalog
from config.models import ConfigError, Profile, normalize_profile, validate_profile
from config.profile_store import ProfileStore
from telemetry.logging_setup import configure_logging

from .events import EngineEvent, EventKind
from .probe import run_probe
from .runtime import RuntimeOptions, build_runtime
from .states import ACTIVE_STATES, SessionState


def positive_float(value: str) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a number") from exc
    if number <= 0:
        raise argparse.ArgumentTypeError("must be > 0")
    return number


def positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if number <= 0:
        raise argparse.ArgumentTypeError("must be > 0")
    return number


def nonnegative_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if number < 0:
        raise argparse.ArgumentTypeError("must be >= 0")
    return number


def parse_region(value: str | None) -> tuple[int, int, int, int] | None:
    if value is None:
        return None
    parts = value.replace("x", ",").split(",")
    if len(parts) != 4:
        raise ConfigError("region must have four values: left,top,width,height")
    try:
        left, top, width, height = (int(part.strip()) for part in parts)
    except ValueError as exc:
        raise ConfigError("region values must be integers") from exc
    if width <= 0 or height <= 0:
        raise ConfigError("region width and height must be positive")
    return (left, top, width, height)


def load_profile_from_args(
    catalog: Catalog,
    profiles_dir: str | Path | None,
    profile_arg: str | None,
    field_override: str | None = None,
    cannon_override: bool | None = None,
) -> Profile:
    store = ProfileStore(profiles_dir, catalog)
    try:
        if profile_arg is None:
            profile = catalog.default_profile()
        else:
            candidate = Path(profile_arg)
            if candidate.is_file():
                profile = store.load_file(candidate)
            else:
                profile = store.load(profile_arg)
    except ConfigError:
        raise
    if field_override is not None:
        profile.field_id = field_override
    if cannon_override is not None:
        profile.cannon_enabled = cannon_override
    return validate_profile(normalize_profile(profile, catalog), catalog)


def add_common_runtime_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--profile", help="profile JSON path or profile name inside --profiles-dir")
    parser.add_argument("--profiles-dir", default=None, help="profiles directory (default: user data / profiles)")
    parser.add_argument("--field", help="override profile field id")
    cannon = parser.add_mutually_exclusive_group()
    cannon.add_argument("--cannon", dest="cannon", action="store_true", default=None, help="enable cannon route")
    cannon.add_argument("--walk", dest="cannon", action="store_false", help="disable cannon route")
    parser.add_argument("--frames", help="directory with recorded frames (replay mode)")
    parser.add_argument("--region", help="capture region left,top,width,height (real mode)")
    parser.add_argument("--window-title", help="game window title substring for focus checks (real mode)")
    parser.add_argument("--allow-real-input", action="store_true", help="explicitly allow OS-level input (real mode)")
    parser.add_argument(
        "--focus-grace-ms",
        type=nonnegative_int,
        default=5000,
        help="real mode: time to switch to the game window before focus is required (default 5000 ms)",
    )
    parser.add_argument("--tick-ms", type=positive_int, default=60, help="engine loop period in ms")
    parser.add_argument("--no-loop", action="store_true", help="do not loop recorded frames")
    parser.add_argument("--journal", default=None, help="JSONL journal path (default: logs/journal.jsonl)")
    parser.add_argument("--no-journal", action="store_true", help="disable JSONL journal file (memory only)")
    parser.add_argument("--log-dir", default=None, help="directory for rotating application log")
    parser.add_argument("--no-log-file", action="store_true", help="log to console only")
    parser.add_argument("--verbose", action="store_true", help="verbose output")


def add_duration_arg(parser: argparse.ArgumentParser, default: float | None) -> None:
    parser.add_argument(
        "--duration",
        type=positive_float,
        default=default,
        help="stop automatically after N seconds (default: run until stopped / Ctrl+C)",
    )


def runtime_options_from_args(args: argparse.Namespace, mode: str) -> RuntimeOptions:
    if getattr(args, "no_journal", False):
        journal_path = None
    else:
        journal_path = getattr(args, "journal", None) or str(paths.default_logs_dir() / "journal.jsonl")
    return RuntimeOptions(
        mode=mode,
        frames_dir=getattr(args, "frames", None),
        region=parse_region(getattr(args, "region", None)),
        window_title=getattr(args, "window_title", None),
        allow_real_input=bool(getattr(args, "allow_real_input", False)),
        tick_interval_s=float(args.tick_ms) / 1000.0,
        loop_frames=not bool(getattr(args, "no_loop", False)),
        journal_path=journal_path,
        focus_grace_s=float(getattr(args, "focus_grace_ms", 5000)) / 1000.0,
    )


def _print_event(event: EngineEvent, verbose: bool) -> None:
    if event.kind == EventKind.TARGETS_OBSERVED and not verbose:
        return
    if event.kind == EventKind.TARGETS_OBSERVED:
        summary = ", ".join(
            f"{item['token_type']}@{item['confidence']:.2f}" for item in event.data.get("observations", [])
        )
        print(f"[{event.timestamp:8.3f}] {event.state:10s} {event.kind:20s} {summary}")
        return
    print(f"[{event.timestamp:8.3f}] {event.state:10s} {event.kind:20s} {event.message}")


def run_headless(args: argparse.Namespace, mode: str) -> int:
    catalog = Catalog.load()
    log_dir = None if getattr(args, "no_log_file", False) else (
        getattr(args, "log_dir", None) or str(paths.default_logs_dir())
    )
    configure_logging(verbose=bool(getattr(args, "verbose", False)), log_dir=log_dir)
    profile = load_profile_from_args(
        catalog,
        getattr(args, "profiles_dir", None),
        getattr(args, "profile", None),
        getattr(args, "field", None),
        getattr(args, "cannon", None),
    )
    options = runtime_options_from_args(args, mode)
    bundle = build_runtime(catalog, options, default_profile=profile)
    faults: list[EngineEvent] = []
    confirmed_events: list[EngineEvent] = []
    verbose = bool(getattr(args, "verbose", False))

    def listener(event: EngineEvent) -> None:
        if event.kind == EventKind.FAULT:
            faults.append(event)
        if event.kind == EventKind.COLLECT_CONFIRMED:
            confirmed_events.append(event)
        if not (event.kind == EventKind.TARGETS_OBSERVED and not verbose):
            _print_event(event, verbose)

    bundle.engine.add_listener(listener)
    duration = getattr(args, "duration", None)
    started_at = time.monotonic()
    exit_code = 0
    try:
        bundle.runner.start(profile)
        observed_non_idle = False
        while True:
            time.sleep(0.03)
            state = bundle.engine.state
            if state != SessionState.IDLE:
                observed_non_idle = True
            if observed_non_idle and state == SessionState.STOPPED:
                break
            if (
                bundle.world is not None
                and bundle.world.remaining_tokens == 0
                and state == SessionState.FARMING
            ):
                bundle.runner.stop()
                bundle.runner.wait_for_state(SessionState.STOPPED, timeout=1.5)
                break
            if duration is not None and time.monotonic() - started_at >= duration:
                bundle.runner.stop()
                bundle.runner.wait_for_state(SessionState.STOPPED, timeout=1.5)
                break
    except KeyboardInterrupt:
        print("\nInterrupted by user; stopping safely...")
        bundle.runner.stop()
        bundle.runner.wait_for_state(SessionState.STOPPED, timeout=1.5)
    finally:
        if bundle.engine.state not in (SessionState.IDLE, SessionState.STOPPED):
            bundle.runner.stop()
            bundle.runner.wait_for_state(SessionState.STOPPED, timeout=1.5)
        stats = bundle.engine.stats.snapshot()
        journal_entries = len(bundle.journal.entries)
        bundle.close()

    print("\nSummary:")
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    print(f"confirmed_results={stats['confirmed_collections']} unconfirmed_results={stats['unconfirmed_collections']}")
    print(f"journal_memory_entries={journal_entries}")
    if bundle.world is not None:
        print(f"simulated_world_score={bundle.world.score} remaining_tokens={bundle.world.remaining_tokens}")
    if faults:
        exit_code = 2
        print(f"faults={len(faults)}", file=sys.stderr)
    return exit_code


# ---------------------------------------------------------------------- command handlers
def cmd_simulate(args: argparse.Namespace) -> int:
    return run_headless(args, "simulate")


def cmd_replay(args: argparse.Namespace) -> int:
    if not args.frames:
        print("error: replay requires --frames DIRECTORY", file=sys.stderr)
        return 2
    return run_headless(args, "replay")


def cmd_run(args: argparse.Namespace) -> int:
    return run_headless(args, args.mode)


def cmd_catalog(args: argparse.Namespace) -> int:
    catalog = Catalog.load()
    payload = {
        "summary": catalog.summary(),
        "fields": [
            {
                "id": field.id,
                "name": field.name,
                "routes": [{"id": route.id, "method": route.method} for route in field.routes],
            }
            for field in (catalog.fields[field_id] for field_id in catalog.field_order)
        ],
        "tokens": [
            {
                "id": token_id,
                "label": catalog.tokens[token_id].label,
                "category": catalog.tokens[token_id].category,
                "asset_path": catalog.tokens[token_id].asset_path,
            }
            for token_id in catalog.token_order
        ],
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def cmd_probe(args: argparse.Namespace) -> int:
    """Safe diagnostic: screen capture + OpenCV only, no controller/input."""
    catalog = Catalog.load()
    log_dir = None if getattr(args, "no_log_file", False) else (
        getattr(args, "log_dir", None) or str(paths.default_logs_dir())
    )
    configure_logging(verbose=bool(getattr(args, "verbose", False)), log_dir=log_dir)
    profile = load_profile_from_args(
        catalog,
        getattr(args, "profiles_dir", None),
        getattr(args, "profile", None),
    )
    region = parse_region(getattr(args, "region", None))
    print("Probe: capture + template matching only. No keyboard or mouse input is sent.")
    print(f"Region: {region if region is not None else 'primary monitor'}; window_title={args.window_title!r}")
    try:
        result = run_probe(
            catalog=catalog,
            profile=profile,
            region=region,
            window_title=args.window_title,
            duration_s=args.duration,
            frame_interval_s=args.interval_ms / 1000.0,
            snapshot_path=args.snapshot,
            startup_grace_s=args.startup_grace_ms / 1000.0,
        )
    except Exception as exc:
        print(f"probe error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    summary = {
        "frames": result.frames,
        "frames_with_detections": result.frames_with_detections,
        "total_detections": result.total_detections,
        "unique_tokens": result.unique_tokens,
        "focus_lost": result.focus_lost,
        "snapshot_path": result.snapshot_path,
        "error": result.error,
        "elapsed_s": round(result.elapsed_s, 2),
    }
    print("\nProbe summary:")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if result.focus_lost:
        print("Focus was lost during probe: the game window must be foreground and match --window-title.")
    if result.error:
        print(f"Probe error: {result.error}", file=sys.stderr)
        return 2
    return 0


def cmd_gui(args: argparse.Namespace) -> int:
    try:
        catalog = Catalog.load()
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    profile = load_profile_from_args(
        catalog,
        args.profiles_dir or None,
        args.profile,
        args.field,
        args.cannon,
    )
    options = runtime_options_from_args(args, args.mode)
    # Imported lazily so headless commands never require Qt.
    from ui.app import run_gui

    return run_gui(
        catalog=catalog,
        options=options,
        profiles_dir=args.profiles_dir or paths.default_profiles_dir(),
        initial_profile=profile,
        log_dir=None if args.no_log_file else (args.log_dir or paths.default_logs_dir()),
        verbose=args.verbose,
        skip_first_run=bool(getattr(args, "skip_first_run", False)),
        smoke_test_ms=int(getattr(args, "smoke_test_ms", 0) or 0),
        language=getattr(args, "language", None),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="phoenix-macro",
        description="Phoenix / Bees Farm Macro — backend-first automation MVP",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_sim = sub.add_parser("simulate", help="run headless against the synthetic test world")
    add_common_runtime_args(p_sim)
    add_duration_arg(p_sim, 15.0)
    p_sim.set_defaults(func=cmd_simulate)

    p_replay = sub.add_parser("replay", help="run headless against recorded frames (no real input)")
    add_common_runtime_args(p_replay)
    add_duration_arg(p_replay, None)
    p_replay.set_defaults(func=cmd_replay)

    p_run = sub.add_parser("run", help="run headless in simulate/replay/real mode")
    add_common_runtime_args(p_run)
    p_run.add_argument("--mode", choices=("simulate", "replay", "real"), default="simulate")
    add_duration_arg(p_run, None)
    p_run.set_defaults(func=cmd_run)

    p_gui = sub.add_parser("gui", help="launch the minimal PySide6 GUI")
    add_common_runtime_args(p_gui)
    p_gui.add_argument(
        "--mode",
        choices=("simulate", "replay", "live_vision", "real"),
        default="simulate",
        help="operation mode (default: safe Simulation)",
    )
    p_gui.add_argument("--skip-first-run", action="store_true", help="skip the first-run welcome dialog")
    p_gui.add_argument(
        "--language",
        choices=("ru_RU", "en_US"),
        default=None,
        help="interface language (default: saved setting, Russian on first run)",
    )
    p_gui.add_argument(
        "--smoke-test-ms",
        type=nonnegative_int,
        default=0,
        help="close the GUI automatically after N ms (for smoke tests)",
    )
    p_gui.set_defaults(func=cmd_gui)

    p_cat = sub.add_parser("catalog", help="print loaded fields and token templates as JSON")
    p_cat.set_defaults(func=cmd_catalog)

    p_probe = sub.add_parser(
        "probe",
        help="safe real-screen diagnostic: capture frames and show OpenCV detections (never sends input)",
    )
    p_probe.add_argument("--profile", help="profile JSON path or profile name inside --profiles-dir")
    p_probe.add_argument("--profiles-dir", default=None, help="profiles directory (default: user data / profiles)")
    p_probe.add_argument("--region", help="capture region left,top,width,height (default: primary monitor)")
    p_probe.add_argument("--window-title", help="require foreground window title substring (e.g. Roblox)")
    p_probe.add_argument("--duration", type=positive_float, default=10.0, help="probe duration in seconds")
    p_probe.add_argument("--interval-ms", type=positive_int, default=350, help="delay between captured frames")
    p_probe.add_argument(
        "--startup-grace-ms",
        type=nonnegative_int,
        default=5000,
        help="time to switch to the game window before focus is required (default 5000 ms)",
    )
    p_probe.add_argument("--snapshot", help="save annotated best/first frame to this PNG path")
    p_probe.add_argument("--log-dir", default=None, help="directory for rotating application log")
    p_probe.add_argument("--no-log-file", action="store_true", help="log to console only")
    p_probe.add_argument("--verbose", action="store_true", help="verbose logging")
    p_probe.set_defaults(func=cmd_probe)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
