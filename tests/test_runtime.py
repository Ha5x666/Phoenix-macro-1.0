from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np
import pytest

from capture import Frame
from config import Catalog, ConfigError
from controller import SimulatedController
from engine import EventKind, SessionState
from engine.runtime import RuntimeOptions, build_runtime
from tests.helpers import paste_token, textured_background, write_test_image


def wait_until(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


def test_runtime_options_are_validated_before_creating_hardware_adapters(catalog: Catalog, tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="unknown runtime mode"):
        build_runtime(catalog, RuntimeOptions(mode="nonsense", journal_path=None))
    with pytest.raises(ConfigError, match="real input mode is disabled"):
        build_runtime(catalog, RuntimeOptions(mode="real", allow_real_input=False, journal_path=None))
    with pytest.raises(ConfigError, match="window-title"):
        build_runtime(
            catalog,
            RuntimeOptions(mode="real", allow_real_input=True, journal_path=None),
        )
    with pytest.raises(ConfigError, match="frames_dir"):
        build_runtime(catalog, RuntimeOptions(mode="replay", frames_dir=None, journal_path=None))
    with pytest.raises(ConfigError, match="no recorded frames"):
        build_runtime(
            catalog,
            RuntimeOptions(mode="replay", frames_dir=str(tmp_path / "missing"), journal_path=None),
        )
    with pytest.raises(ConfigError):
        build_runtime(catalog, RuntimeOptions(mode="simulate", tick_interval_s=0, journal_path=None))


@pytest.mark.timeout(10)
def test_replay_runtime_uses_recorded_frames_and_simulated_controller(catalog: Catalog, tmp_path: Path) -> None:
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir()
    image = textured_background()
    paste_token(image, catalog.token_path("blue_bomb"), 120, 80, scale=0.75)
    assert write_test_image(frames_dir / "frame_000.png", image)
    assert write_test_image(frames_dir / "frame_001.png", image)

    bundle = build_runtime(
        catalog,
        RuntimeOptions(
            mode="replay",
            frames_dir=str(frames_dir),
            tick_interval_s=0.01,
            loop_frames=True,
            journal_path=None,
        ),
    )
    assert isinstance(bundle.engine.controller, SimulatedController)
    try:
        profile = catalog.default_profile(field_id="pine_field", cannon_enabled=False)
        bundle.runner.start(profile)
        assert wait_until(lambda: bundle.engine.state == SessionState.FARMING, timeout=4.0)
        assert bundle.engine.route is not None and bundle.engine.route.id == "pine_field_walk"
        bundle.runner.stop()
        assert bundle.runner.wait_for_state(SessionState.STOPPED, timeout=1.5)
        assert not [e for e in bundle.journal.entries if e["kind"] == EventKind.FAULT]
        route_events = [e for e in bundle.journal.entries if e["kind"] == EventKind.ROUTE_SELECTED]
        assert route_events[0]["data"]["route_method"] == "walk"
    finally:
        bundle.close()
    bundle.close()  # idempotent


@pytest.mark.timeout(25)
def test_full_simulated_runtime_confirms_all_tokens_with_real_vision(catalog: Catalog, tmp_path: Path) -> None:
    journal_path = tmp_path / "journal.jsonl"
    bundle = build_runtime(
        catalog,
        RuntimeOptions(
            mode="simulate",
            tick_interval_s=0.01,
            journal_path=str(journal_path),
        ),
    )
    assert bundle.world is not None
    try:
        profile = catalog.default_profile(field_id="pine_field", cannon_enabled=False)
        bundle.runner.start(profile)
        assert wait_until(
            lambda: bundle.engine.state == SessionState.FARMING
            and bundle.world.remaining_tokens == 0
            and bundle.engine.stats.snapshot()["confirmed_collections"] == 4,
            timeout=18.0,
        ), f"state={bundle.engine.state} stats={bundle.engine.stats.snapshot()}"
        bundle.runner.stop()
        assert bundle.runner.wait_for_state(SessionState.STOPPED, timeout=1.5)
        stats = bundle.engine.stats.snapshot()
        assert stats["navigation_started"] == 1 and stats["navigation_completed"] == 1
        assert stats["targets_selected"] == 4
        assert stats["collect_attempts"] == 4
        assert stats["confirmed_collections"] == 4
        assert stats["unconfirmed_collections"] == 0
        assert stats["errors"] == 0
        assert bundle.world.score == 4
        states = [
            entry["data"]["to"]
            for entry in bundle.journal.entries
            if entry["kind"] == EventKind.STATE_CHANGED
        ]
        assert states[0] == "NAVIGATING" and "FARMING" in states and "TARGETING" in states
        for required in ("COLLECTING", "VERIFYING"):
            assert states.count(required) == 4
        assert not [entry for entry in bundle.journal.entries if entry["kind"] == EventKind.FAULT]
    finally:
        bundle.close()

    assert journal_path.is_file()
    records = [json.loads(line) for line in journal_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(records) >= 20
    assert len([record for record in records if record["kind"] == EventKind.COLLECT_CONFIRMED]) == 4
    for record in records:
        assert {"wall_time", "timestamp", "kind", "state", "message", "data"} <= set(record)
