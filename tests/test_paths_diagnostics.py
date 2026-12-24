from __future__ import annotations

import json
from pathlib import Path

from config import paths
from config.catalog import Catalog
from config.diagnostics import (
    REQUIRED_PACKAGES,
    EnvironmentReport,
    build_environment_report,
    get_language,
    is_first_run,
    last_mode,
    mark_first_run_completed,
    save_language,
    save_last_mode,
)
from i18n import Translator
from ui.first_run import format_first_run_html


def test_user_data_dirs_and_env_overrides(monkeypatch, tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    monkeypatch.setenv("PHOENIX_DATA_DIR", str(data_dir))
    monkeypatch.delenv("PHOENIX_LOGS_DIR", raising=False)
    monkeypatch.delenv("PHOENIX_PROFILES_DIR", raising=False)
    assert paths.user_data_dir() == data_dir
    assert data_dir.is_dir()
    assert paths.state_file_path() == data_dir / "state.json"

    logs = tmp_path / "custom logs"
    monkeypatch.setenv("PHOENIX_LOGS_DIR", str(logs))
    assert paths.default_logs_dir() == logs and logs.is_dir()

    profiles = tmp_path / "new profiles"
    monkeypatch.setenv("PHOENIX_PROFILES_DIR", str(profiles))
    result = paths.default_profiles_dir()
    assert result == profiles
    assert (profiles / "default.json").is_file()
    assert (profiles / "mass_gather_example.json").is_file()
    # Existing profiles are never overwritten by seeding.
    marker = profiles / "default.json"
    original = marker.read_text(encoding="utf-8")
    marker.write_text(original + "\n", encoding="utf-8")
    paths.default_profiles_dir()
    assert marker.read_text(encoding="utf-8").endswith("\n\n")


def test_assets_discovery_prefers_env_and_finds_repo_assets(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("PHOENIX_ASSETS_DIR", raising=False)
    repo_assets = paths.assets_dir()
    assert repo_assets.is_dir() and any(repo_assets.glob("*.png"))
    assert (repo_assets / "blue_bomb.png").is_file()
    custom = tmp_path / "custom assets"
    custom.mkdir()
    (custom / "sample.png").write_bytes(b"not a real png but discovery is name-based")
    monkeypatch.setenv("PHOENIX_ASSETS_DIR", str(custom))
    assert paths.assets_dir() == custom.resolve()
    monkeypatch.delenv("PHOENIX_ASSETS_DIR", raising=False)
    assert paths.fields_catalog_path().is_file()
    fields = tmp_path / "fields.json"
    fields.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("PHOENIX_FIELDS_FILE", str(fields))
    assert paths.fields_catalog_path() == fields


def test_catalog_load_uses_discovered_assets(monkeypatch, tmp_path: Path, catalog: Catalog) -> None:
    assets = tmp_path / "assets"
    assets.mkdir()
    assets.joinpath("blue_bomb.png").write_bytes(catalog.token_path("blue_bomb").read_bytes())
    monkeypatch.setenv("PHOENIX_ASSETS_DIR", str(assets))
    loaded = Catalog.load()
    assert loaded.asset_dir == assets.resolve()
    assert loaded.token_order == ("blue_bomb",)


def test_first_run_state_and_last_mode(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("PHOENIX_DATA_DIR", str(tmp_path / "state"))
    assert is_first_run() is True
    assert last_mode() is None
    assert get_language() == "ru_RU"  # Russian is the default on first launch
    mark_first_run_completed()
    assert is_first_run() is False
    save_last_mode("live_vision")
    assert last_mode() == "live_vision"
    save_last_mode("not-a-mode")
    assert last_mode() == "live_vision"
    raw = json.loads(paths.state_file_path().read_text(encoding="utf-8"))
    assert raw["first_run_completed"] is True and raw["last_mode"] == "live_vision"
    assert save_language("en_US") == "en_US"
    assert get_language() == "en_US"
    raw = json.loads(paths.state_file_path().read_text(encoding="utf-8"))
    assert raw["language"] == "en_US" and raw["last_mode"] == "live_vision"
    assert save_language("ru") == "ru_RU"
    assert get_language() == "ru_RU"
    import pytest as _pytest

    with _pytest.raises(ValueError):
        save_language("de_DE")


def test_environment_report_contains_resources_dependencies_and_limitations(catalog: Catalog, monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("PHOENIX_DATA_DIR", str(tmp_path / "data"))
    report = build_environment_report(catalog)
    assert report.assets_ok and report.fields_ok
    assert report.template_count == 50 and report.field_count == 2
    assert report.simulation_available is True
    assert report.real_input_available is True
    for name in REQUIRED_PACKAGES:
        assert report.packages[name]
    assert report.missing_required == [] and report.missing_optional == []
    assert any("не подтверждены" in item for item in report.limitations)
    data = report.to_dict()
    assert data["template_count"] == 50 and "limitations" in data and "packages" in data
    html = format_first_run_html(report)
    assert "Симуляция" in html and "50" in html and "Зависимости" in html
    assert "Распознавание в реальном времени" in html and "Ограничения" in html
    english_html = format_first_run_html(report, Translator("en_US"))
    assert "Simulation" in english_html and "Live Vision" in english_html and "Dependencies" in english_html
    assert "Найдено" not in english_html and "Симуляция" not in english_html


def test_environment_report_reports_missing_dependencies() -> None:
    report = EnvironmentReport(
        python_version="3.14",
        platform_name="test",
        frozen=True,
        assets_dir="/assets",
        assets_ok=True,
        template_count=50,
        field_count=2,
        fields_file="/fields.json",
        fields_ok=True,
        profiles_dir="/profiles",
        logs_dir="/logs",
        packages={"PySide6": "6.0", "cv2": None, "numpy": "2.0", "mss": None, "pynput": None, "httpx": None},
    )
    assert report.simulation_available is False
    assert report.real_input_available is False
    assert report.missing_required == ["cv2", "mss"]
    assert report.missing_optional == ["pynput", "httpx"]
    text = "\n".join(report.limitations)
    assert "OpenCV" in text and "MSS" in text
    html = format_first_run_html(report)
    assert "не установлен" in html and "Внимание" in html


def test_build_report_survives_broken_catalog(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("PHOENIX_ASSETS_DIR", str(tmp_path / "missing_assets"))
    monkeypatch.setenv("PHOENIX_FIELDS_FILE", str(tmp_path / "missing_fields.json"))
    report = build_environment_report()
    assert report.assets_ok is False
    assert report.fields_ok is False
    assert report.template_count == 0 and report.field_count == 0
    text = format_first_run_html(report)
    assert "0" in text
