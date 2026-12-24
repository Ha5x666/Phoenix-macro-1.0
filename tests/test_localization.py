from __future__ import annotations

import string
from pathlib import Path

import pytest

from config import Catalog, ConfigError, paths
from config.diagnostics import EnvironmentReport, get_language
from engine.events import EngineEvent, EventKind
from i18n import (
    DEFAULT_LOCALE,
    SUPPORTED_LOCALES,
    Translator,
    humanize_identifier,
    locale_display_name,
    normalize_locale,
)
from i18n.strings import EN, RU


def _placeholders(text: str) -> set[str]:
    return {field for _literal, field, _spec, _conv in string.Formatter().parse(text) if field}


def test_supported_locales_and_dictionaries_have_identical_complete_keys() -> None:
    assert SUPPORTED_LOCALES == ("ru_RU", "en_US")
    assert DEFAULT_LOCALE == "ru_RU"
    ru_ui = {key for key in RU if not key.startswith("token.")}
    en_ui = {key for key in EN if not key.startswith("token.")}
    assert ru_ui == en_ui
    assert len(ru_ui) > 230
    for key in sorted(ru_ui):
        ru, en = RU[key], EN[key]
        assert ru.strip() and en.strip(), key
        assert _placeholders(ru) == _placeholders(en), key
    for key, ru in RU.items():
        if key.startswith("token."):
            assert ru.strip() and _placeholders(ru) == set(), key


def test_english_dictionary_contains_no_russian_and_russian_has_cyrillic() -> None:
    def has_cyrillic(text: str) -> bool:
        return any("а" <= ch.lower() <= "я" or ch.lower() == "ё" for ch in text)

    for key, text in EN.items():
        # Product names and API names are intentionally Latin.
        if key.startswith(("package.", "profile.")):
            continue
        assert not has_cyrillic(text), f"English string {key!r} contains Cyrillic: {text!r}"
    exempt_ru = {"app.window_title", "value.none", "error.generic", "first_run.package_row"}
    for key, text in RU.items():
        if key.startswith("token."):
            assert has_cyrillic(text), key
            continue
        if key in exempt_ru or key.startswith("profile."):
            continue
        if key.startswith("package.") and key in ("package.PySide6", "package.pynput", "package.httpx"):
            continue
        assert has_cyrillic(text) or any(ch.isdigit() for ch in text), key


def test_locale_normalization_aliases_and_fallbacks() -> None:
    assert normalize_locale("ru") == "ru_RU"
    assert normalize_locale("ru-RU") == "ru_RU"
    assert normalize_locale("RU_ru") == "ru_RU"
    assert normalize_locale("en") == "en_US"
    assert normalize_locale("en-US") == "en_US"
    assert normalize_locale("en_us") == "en_US"
    with pytest.raises(ValueError):
        normalize_locale("de_DE")
    with pytest.raises(ValueError):
        normalize_locale(None)
    assert locale_display_name("ru_RU") == "Русский"
    assert locale_display_name("en_US") == "English"

    loc = Translator("unknown")  # safe fallback to Russian
    assert loc.locale == "ru_RU"
    assert loc.t("button.start") == "Запустить"
    assert loc.t("missing.key") == "missing.key"
    assert loc.t("object.row", marker="", name="X", confidence=0.5, x=1, y=2, priority="") == (
        "X  уверенность=0.50  x=1, y=2"
    )
    # Missing format parameters must not raise.
    assert "{name}" in loc.t("object.row")
    loc.set_locale("en_US")
    assert loc.locale == "en_US" and loc.language_name == "English"
    assert loc.t("button.start") == "Start"
    with pytest.raises(ValueError):
        loc.set_locale("fr_FR")


def test_token_categories_fields_modes_and_states_are_translated(catalog: Catalog) -> None:
    ru, en = Translator("ru_RU"), Translator("en_US")
    assert len(catalog.token_order) == 50
    for token_id in catalog.token_order:
        key = f"token.{token_id}"
        assert key in RU, token_id
        ru_name = ru.token_name(token_id)
        en_name = en.token_name(token_id)
        assert ru_name == RU[key] and ru_name != token_id
        assert any("а" <= ch.lower() <= "я" for ch in ru_name), (token_id, ru_name)
        assert en_name == humanize_identifier(token_id)
        assert ru_name != en_name
    assert ru.token_name("blue_bomb") == "Синяя бомба"
    assert en.token_name("blue_bomb") == "Blue Bomb"
    # New templates without a translation still receive a readable fallback.
    assert ru.token_name("brand_new_orb") == "Brand New Orb"
    assert en.token_name("brand_new_orb") == "Brand New Orb"

    for category in ("bomb", "boost", "mark", "gift", "companion", "fetch", "wide_effect", "token"):
        assert f"category.{category}" in RU and f"category.{category}" in EN
        assert ru.category_name(category) != category
        assert en.category_name(category) != ""
    assert ru.category_name("unknown_cat") == "unknown_cat"

    assert ru.field_name("pine_field") == "Сосновое поле"
    assert en.field_name("pine_field") == "Pine Field"
    assert ru.field_name("dandelion_field") == "Поле одуванчиков"
    assert en.field_name("dandelion_field") == "Dandelion Field"
    assert ru.field_name("custom_field", "Моё поле") == "Моё поле"
    assert en.field_name("custom_field") == "custom_field"

    assert ru.profile_display_name("default") == "По умолчанию"
    assert en.profile_display_name("default") == "Default"
    assert ru.profile_display_name("mass_gather_example") == "Пример: массовый сбор"
    assert en.profile_display_name("mass_gather_example") == "Example: mass gather"
    assert ru.profile_display_name("my-profile") == "my-profile"

    for state in ("IDLE", "NAVIGATING", "FARMING", "TARGETING", "COLLECTING", "VERIFYING", "PAUSED", "RECOVERING", "STOPPED"):
        assert ru.state_name(state) != state and en.state_name(state) != state
        assert ru.state_name(state) != en.state_name(state)
    assert ru.state_name("IDLE") == "Ожидание" and en.state_name("IDLE") == "Idle"
    assert ru.state_name("UNKNOWN") == "UNKNOWN"

    for mode in ("simulate", "replay", "live_vision", "real"):
        assert ru.mode_title(mode) != en.mode_title(mode)
        assert ru.mode_hint(mode) != en.mode_hint(mode)
        assert _placeholders(ru.mode_hint(mode)) == set() == _placeholders(en.mode_hint(mode))
    assert "Симуляция" in ru.mode_title("simulate")
    assert "Распознавание в реальном времени" == ru.mode_title("live_vision")
    assert en.mode_title("live_vision").startswith("Live Vision")

    assert ru.package_label("cv2") == "OpenCV (компьютерное зрение)"
    assert en.package_label("cv2") == "OpenCV (computer vision)"
    assert ru.route_method("walk") == "пешком" and en.route_method("walk") == "walking"
    assert ru.route_method("custom") == "custom"


def test_engine_events_are_formatted_in_russian_and_english() -> None:
    ru, en = Translator("ru_RU"), Translator("en_US")
    target = {"token_type": "focus", "priority": 90, "confidence": 0.96}
    other = {"token_type": "red_bomb", "priority": 50, "confidence": 0.91}

    event = EngineEvent(
        kind=EventKind.STATE_CHANGED,
        message="",
        data={"from": "IDLE", "to": "NAVIGATING", "reason": "session_start"},
        timestamp=1.25,
    )
    ru_line, en_line = ru.format_event(event), en.format_event(event)
    assert "Ожидание → Навигация к полю" in ru_line and "запуск сессии" in ru_line
    assert "State: Idle → Navigating to field" in en_line and "session start" in en_line
    assert "state_changed" not in ru_line and "IDLE" not in ru_line and "NAVIGATING" not in ru_line

    observed = EngineEvent(
        kind=EventKind.TARGETS_OBSERVED,
        message="",
        data={
            "count": 2,
            "observations": [
                {"token_type": "blue_bomb", "confidence": 0.97, "center": [10, 20]},
                {"token_type": "brand_new_orb", "confidence": 0.9, "center": [30, 40]},
            ],
        },
        timestamp=2.0,
    )
    ru_obs = ru.format_event(observed)
    assert "Обнаружено объектов: 2" in ru_obs and "Синяя бомба 0.97" in ru_obs and "Brand New Orb 0.90" in ru_obs
    assert "blue_bomb" not in ru_obs and "detected" not in ru_obs
    en_obs = en.format_event(observed)
    assert "Objects detected: 2" in en_obs and "Blue Bomb 0.97" in en_obs

    selected = EngineEvent(EventKind.TARGET_SELECTED, "", {"target": target}, 3.0)
    assert "Выбрана цель: Концентрация (приоритет 90, уверенность 0.96)" in ru.format_event(selected)
    assert "Target selected: Focus (priority 90, confidence 0.96)" in en.format_event(selected)

    switched = EngineEvent(EventKind.TARGET_SWITCHED, "", {"from": other, "to": target, "reason": "higher_priority"}, 3.1)
    ru_switched = ru.format_event(switched)
    assert "Красная бомба" in ru_switched and "Концентрация" in ru_switched and "более высокий приоритет" in ru_switched
    assert "higher_priority" not in ru_switched

    confirmed = EngineEvent(EventKind.COLLECT_CONFIRMED, "", {"target": target, "attempt": 1}, 4.0)
    assert "Сбор подтверждён: Концентрация (приоритет 90, уверенность 0.96); попытка #1" in ru.format_event(confirmed)

    unconfirmed = EngineEvent(
        EventKind.COLLECT_UNCONFIRMED,
        "",
        {
            "target": target,
            "attempt": 2,
            "verification": {"reason": "target_still_visible"},
            "suppressed": True,
        },
        4.5,
    )
    ru_unconfirmed = ru.format_event(unconfirmed)
    assert "Сбор не подтверждён" in ru_unconfirmed and "цель всё ещё видна" in ru_unconfirmed and "цель заблокирована: да" in ru_unconfirmed
    en_unconfirmed = en.format_event(unconfirmed)
    assert "Collection not confirmed" in en_unconfirmed and "target is still visible" in en_unconfirmed and "target blocked: yes" in en_unconfirmed

    fault = EngineEvent(EventKind.FAULT, "focus lost", {"fault": "focus_lost"}, 5.0)
    assert "Ошибка: потерян фокус окна игры" in ru.format_event(fault)
    assert "Error: game window focus lost" in en.format_event(fault)
    assert "focus_lost" not in ru.format_event(fault)

    stopped = EngineEvent(EventKind.STOPPED, "", {"emergency": True, "reason": "gui_emergency_stop"}, 6.0)
    assert "Аварийная остановка: аварийная остановка из интерфейса" in ru.format_event(stopped)
    assert "Emergency stop: emergency stop from the GUI" in en.format_event(stopped)

    route = EngineEvent(
        EventKind.ROUTE_SELECTED,
        "",
        {"field_id": "pine_field", "field_name": "Pine", "route_id": "pine_field_walk", "route_method": "walk"},
        6.5,
    )
    assert "Выбран маршрут «pine_field_walk» (способ: пешком); игровое поле: Сосновое поле." in ru.format_event(route)
    assert "Route “pine_field_walk” selected (method: walking); game field: Pine Field." in en.format_event(route)

    paused = EngineEvent(EventKind.PAUSED, "", {"paused_from": "NAVIGATING"}, 7.0)
    assert "Пауза (исходное состояние: Навигация к полю)" in ru.format_event(paused)
    assert "Paused (previous state: Navigating to field)" in en.format_event(paused)


def test_ui_error_messages_are_localized() -> None:
    ru, en = Translator("ru_RU"), Translator("en_US")
    cases = [
        (ConfigError("no recorded frames found in 'x'"), "записанных кадров", "recorded frames"),
        (ConfigError("screen capture is unavailable"), "Захват экрана недоступен", "Screen capture is unavailable"),
        (ConfigError("real mode requires --window-title for focus-loss detection"), "заголовок окна", "window title"),
        (ConfigError("pynput is not available: no module"), "pynput", "pynput"),
    ]
    for error, ru_fragment, en_fragment in cases:
        assert ru_fragment in ru.error_message(error)
        assert en_fragment in en.error_message(error)
    generic = ru.error_message(ConfigError("some unexpected failure"))
    assert "some unexpected failure" in generic and "error." not in generic

    assert ru.live_error_text("capture_unavailable", "capture source is unavailable") == "источник захвата недоступен"
    assert en.live_error_text("capture_unavailable", "capture source is unavailable") == "capture source is unavailable"
    assert ru.live_error_text("vision_error", "detector failed") == "ошибка распознавания: detector failed"
    assert en.live_error_text("capture_error", "grab failed") == "capture error: grab failed"
    assert "любая" in ru.live_error_text("generic", "любая беда")


def test_report_limitations_are_localized() -> None:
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
        packages={"PySide6": "6.0", "cv2": "5.1", "numpy": "2.5", "mss": "10.0", "pynput": None, "httpx": None},
    )
    ru_items = report.localized_limitations(Translator("ru_RU"))
    en_items = report.localized_limitations(Translator("en_US"))
    assert any("не подтверждены" in item for item in ru_items)
    assert any("не измерена" in item for item in ru_items)
    assert any("pynput (реальное управление вводом)" in item for item in ru_items)
    assert any("not confirmed" in item for item in en_items)
    assert any("not been measured" in item for item in en_items)
    assert any("pynput (real input control)" in item for item in en_items)
    assert all("Подтвержд" not in item and "подтвержд" not in item for item in en_items)
    # Backward-compatible property returns Russian limitations.
    assert report.limitations == ru_items


def test_invalid_saved_language_falls_back_to_russian(monkeypatch, tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("PHOENIX_DATA_DIR", str(data))
    state_file = paths.state_file_path()
    state_file.write_text('{"language": "de_DE"}', encoding="utf-8")
    assert get_language() == "ru_RU"
    state_file.write_text('{"language": "en_US"}', encoding="utf-8")
    assert get_language() == "en_US"
