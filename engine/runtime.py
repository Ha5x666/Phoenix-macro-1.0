"""Runtime assembly: choose adapters for simulation, recorded replay or real mode."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from capture.errors import FocusMonitorError
from capture.focus import AlwaysFocusedMonitor, FocusMonitor, create_focus_monitor
from capture.windows import WindowInfo
from capture.sources import (
    CallableCapture,
    CaptureSource,
    MSSScreenCapture,
    RecordedFramesCapture,
)
from config.catalog import Catalog
from config.models import ConfigError, Profile
from controller.base import Controller, ControllerError
from controller.simulated import SimulatedController
from telemetry.journal import EventJournal
from vision.detectors import TemplateLandmarkDetector, build_token_detector

from .engine import Engine
from .runner import EngineRunner
from .simulation import SyntheticWorld

VALID_MODES = ("simulate", "replay", "real")


@dataclass
class RuntimeOptions:
    mode: str = "simulate"
    frames_dir: str | None = None
    region: tuple[int, int, int, int] | None = None
    window_title: str | None = None
    allow_real_input: bool = False
    tick_interval_s: float = 0.06
    loop_frames: bool = True
    journal_path: str | None = "logs/journal.jsonl"
    focus_grace_s: float = 5.0
    start_at_field: bool = False
    vision_movement: bool | None = None
    single_target: bool = False
    target_window: WindowInfo | None = None


@dataclass
class RuntimeBundle:
    engine: Engine
    runner: EngineRunner
    journal: EventJournal
    options: RuntimeOptions
    world: SyntheticWorld | None = None
    _closed: bool = field(default=False, init=False)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.runner.shutdown()
        self.journal.close()

    def __enter__(self) -> "RuntimeBundle":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


def _build_real_controller() -> Controller:
    from controller.pynput_controller import PynputController

    try:
        return PynputController()
    except ControllerError as exc:
        raise ConfigError(str(exc)) from exc


def build_runtime(
    catalog: Catalog,
    options: RuntimeOptions | None = None,
    *,
    default_profile: Profile | None = None,
) -> RuntimeBundle:
    options = options or RuntimeOptions()
    if options.mode not in VALID_MODES:
        raise ConfigError(f"unknown runtime mode '{options.mode}'; expected one of {VALID_MODES}")
    if options.tick_interval_s <= 0:
        raise ConfigError("tick_interval_s must be positive")
    if options.focus_grace_s < 0:
        raise ConfigError("focus_grace_s must not be negative")

    clock = time.monotonic
    world: SyntheticWorld | None = None
    capture: CaptureSource
    controller: Controller
    focus_monitor: FocusMonitor

    if options.mode == "simulate":
        world = SyntheticWorld(catalog, clock=clock)
        capture = CallableCapture(world.frame, clock=clock)
        controller = SimulatedController(initial_cursor=(24.0, 24.0), on_action=world.on_control_action)
        focus_monitor = AlwaysFocusedMonitor()
    elif options.mode == "replay":
        if not options.frames_dir:
            raise ConfigError("replay mode requires frames_dir (--frames)")
        capture = RecordedFramesCapture(options.frames_dir, loop=options.loop_frames, clock=clock)
        if not capture.is_available():
            raise ConfigError(f"no recorded frames found in '{options.frames_dir}'")
        # Replay is offline: it never sends real OS input.
        controller = SimulatedController(initial_cursor=(24.0, 24.0))
        focus_monitor = AlwaysFocusedMonitor()
    else:  # real
        if not options.allow_real_input:
            raise ConfigError(
                "real input mode is disabled: confirm game/platform rules and pass "
                "--allow-real-input to enable OS input in an allowed test environment"
            )
        if not options.window_title:
            raise ConfigError("real mode requires --window-title for focus-loss detection")
        capture = MSSScreenCapture(region=options.region)
        if options.target_window:
            capture.window = options.target_window
        try:
            if not capture.is_available():
                raise ConfigError("screen capture is unavailable (check permissions or region)")
            try:
                focus_monitor = create_focus_monitor(options.window_title)
            except FocusMonitorError as exc:
                raise ConfigError(str(exc)) from exc
            controller = _build_real_controller()
        except Exception:
            try:
                capture.close()
            except Exception:
                pass
            raise

    journal = EventJournal(options.journal_path) if options.journal_path is not None else EventJournal(None)
    landmarks_dir = catalog.asset_dir / "landmarks"
    landmark_detector = TemplateLandmarkDetector(landmarks_dir)

    vision_movement = (
        bool(options.vision_movement)
        if options.vision_movement is not None
        else options.mode == "real"
    )
    engine = Engine(
        catalog=catalog,
        capture=capture,
        controller=controller,
        detector_factory=lambda profile: build_token_detector(catalog, profile),
        landmark_detector=landmark_detector,
        focus_monitor=focus_monitor,
        journal=journal,
        clock=clock,
        default_profile=default_profile,
        focus_grace_s=options.focus_grace_s if options.mode == "real" else 0.0,
        tick_interval_s=options.tick_interval_s,
        vision_movement=vision_movement,
        require_visual_arrival=options.mode == "real" and not options.start_at_field,
        single_target=bool(options.single_target),
    )
    runner = EngineRunner(engine, tick_interval_s=options.tick_interval_s)
    return RuntimeBundle(
        engine=engine,
        runner=runner,
        journal=journal,
        options=options,
        world=world,
    )


def default_journal_path(base_dir: Path | str = ".") -> str:
    return str(Path(base_dir) / "logs" / "journal.jsonl")


__all__ = [
    "RuntimeBundle",
    "RuntimeOptions",
    "VALID_MODES",
    "build_runtime",
    "default_journal_path",
]
