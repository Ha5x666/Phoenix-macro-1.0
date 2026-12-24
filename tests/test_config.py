from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from config import (
    Catalog,
    ConfigError,
    Profile,
    ProfileStore,
    TokenSetting,
    normalize_profile,
    validate_profile,
)
from config.catalog import DEFAULT_FIELDS_PATH, classify_token
from config.models import Profile as ProfileModel


def test_catalog_autoloads_all_reference_assets(catalog: Catalog) -> None:
    assert len(catalog.token_order) == len(list(catalog.asset_dir.glob("*.png")))
    assert len(catalog.token_order) >= 50
    assert catalog.field_order == ("pine_field", "dandelion_field")
    assert "blue_bomb" in catalog.tokens
    assert catalog.tokens["blue_bomb"].category == "bomb"
    assert catalog.tokens["blue_boost"].category == "boost"
    assert catalog.tokens["pollen_mark"].category == "mark"
    assert catalog.tokens["puppy_love"].category == "companion"
    assert catalog.tokens["honey_gift"].category == "gift"
    assert catalog.tokens["reindeer_fetch"].category == "fetch"
    assert classify_token("mystery_object") == "token"
    for token_id in catalog.token_order:
        assert catalog.token_path(token_id).is_file()


def test_default_profile_covers_every_token_and_route_policy(catalog: Catalog) -> None:
    profile = catalog.default_profile()
    assert profile.field_id == "pine_field"
    assert profile.cannon_enabled is False
    assert [setting.token_type for setting in profile.tokens] == list(catalog.token_order)
    assert all(setting.enabled for setting in profile.tokens)
    assert all(setting.priority == 50 for setting in profile.tokens)
    assert profile.to_dict()["schema_version"] == 1
    roundtrip = Profile.from_dict(profile.to_dict())
    assert roundtrip.to_dict() == profile.to_dict()


def test_profile_roundtrip_preserves_all_parameters(catalog: Catalog, tmp_path: Path) -> None:
    profile = catalog.default_profile(field_id="dandelion_field", cannon_enabled=True)
    profile.tokens[0] = TokenSetting(profile.tokens[0].token_type, enabled=False, priority=7)
    profile.tokens[1] = TokenSetting(profile.tokens[1].token_type, enabled=True, priority=100)
    profile.confidence_threshold = 0.91
    profile.stale_after_ms = 432
    profile.switch_margin = 12
    profile.min_switch_interval_ms = 333
    profile.detection_scales = [0.5, 0.8, 1.0]
    profile.collect_action_ms = 77
    profile.verify_min_scene_change = 0.023
    profile.max_collect_attempts = 3
    profile.retry_cooldown_ms = 650
    profile.targeting_timeout_ms = 2100
    profile.name = "My Custom Profile"

    store = ProfileStore(tmp_path, catalog)
    saved = store.save(profile)
    assert saved.name.endswith("My Custom Profile.json")
    assert store.list_profiles() == ["My Custom Profile.json"]
    loaded = store.load("My Custom Profile")
    assert loaded.to_dict() == profile.to_dict()
    assert loaded.tokens[0].enabled is False and loaded.tokens[0].priority == 7
    assert loaded.tokens[1].priority == 100
    assert loaded.field_id == "dandelion_field"
    assert loaded.cannon_enabled is True
    assert loaded.detection_scales == [0.5, 0.8, 1.0]


def test_save_is_atomic_and_keeps_previous_file_on_invalid_profile(catalog: Catalog, tmp_path: Path) -> None:
    store = ProfileStore(tmp_path, catalog)
    good = catalog.default_profile()
    path = store.save(good, "stable")
    invalid = good.copy()
    invalid.tokens[0].priority = 1000  # mutate after validation
    with pytest.raises(ConfigError):
        store.save(invalid, "stable")
    assert json.loads(path.read_text(encoding="utf-8")) == good.to_dict()
    assert not list(tmp_path.glob("*.tmp"))


def test_new_template_is_registered_without_core_changes(catalog: Catalog, tmp_path: Path) -> None:
    assets = tmp_path / "assets"
    assets.mkdir()
    shutil.copyfile(catalog.token_path("blue_bomb"), assets / "blue_bomb.png")
    shutil.copyfile(catalog.token_path("focus"), assets / "focus.png")
    shutil.copyfile(catalog.token_path("focus"), assets / "brand_new_orb.png")
    fields = tmp_path / "fields.json"
    shutil.copyfile(DEFAULT_FIELDS_PATH, fields)

    old_profile = Profile.from_dict(
        {
            "name": "legacy",
            "field_id": "pine_field",
            "tokens": [
                {"token_type": "blue_bomb", "enabled": False, "priority": 12},
                {"token_type": "focus", "enabled": True, "priority": 88},
            ],
        }
    )
    # First validate against old catalog with only the two old tokens.
    extended = Catalog.load(assets, fields)
    assert "brand_new_orb" in extended.tokens
    assert extended.tokens["brand_new_orb"].label == "Brand New Orb"
    normalized = normalize_profile(old_profile, extended)
    by_id = {setting.token_type: setting for setting in normalized.tokens}
    assert by_id["blue_bomb"].enabled is False and by_id["blue_bomb"].priority == 12
    assert by_id["focus"].priority == 88
    assert by_id["brand_new_orb"].enabled is True and by_id["brand_new_orb"].priority == 50
    validate_profile(normalized, extended)


@pytest.mark.parametrize(
    "mutator, fragment",
    [
        (lambda p: setattr(p, "field_id", "unknown_field"), "unknown field_id"),
        (lambda p: setattr(p, "confidence_threshold", 1.5), "confidence_threshold"),
        (lambda p: setattr(p, "stale_after_ms", 0), "stale_after_ms"),
        (lambda p: setattr(p, "switch_margin", -1), "switch_margin"),
        (lambda p: setattr(p, "detection_scales", []), "detection_scales"),
        (lambda p: setattr(p, "detection_scales", [0.99, 9.0]), "detection_scales"),
        (lambda p: setattr(p, "max_collect_attempts", 0), "max_collect_attempts"),
        (lambda p: setattr(p, "retry_cooldown_ms", -5), "retry_cooldown_ms"),
        (lambda p: setattr(p, "schema_version", 2), "schema_version"),
        (lambda p: setattr(p, "tokens", p.tokens + [TokenSetting("focus", True, 1)]), "duplicate token"),
        (lambda p: p.tokens.append(TokenSetting("does_not_exist", True, 1)), "unknown token type"),
        (lambda p: p.tokens[0].__setattr__("priority", 101), "priority"),
    ],
)
def test_validation_rejects_invalid_profiles(catalog: Catalog, mutator, fragment: str) -> None:
    profile = catalog.default_profile()
    mutator(profile)
    with pytest.raises(ConfigError, match=fragment):
        validate_profile(profile, catalog)


def test_token_setting_validation() -> None:
    with pytest.raises(ConfigError):
        TokenSetting("focus", enabled="yes", priority=10)  # type: ignore[arg-type]
    with pytest.raises(ConfigError):
        TokenSetting("focus", enabled=True, priority=101)
    with pytest.raises(ConfigError):
        TokenSetting("focus", enabled=True, priority=True)  # type: ignore[arg-type]
    with pytest.raises(ConfigError):
        TokenSetting("", enabled=True, priority=10)


def test_profile_from_dict_rejects_bad_shapes_and_types(catalog: Catalog) -> None:
    base = catalog.default_profile().to_dict()
    with pytest.raises(ConfigError):
        Profile.from_dict([])  # type: ignore[arg-type]
    bad_schema = dict(base, schema_version=99)
    with pytest.raises(ConfigError, match="schema_version"):
        Profile.from_dict(bad_schema)
    bad_tokens = dict(base, tokens="nope")
    with pytest.raises(ConfigError, match="tokens"):
        Profile.from_dict(bad_tokens)
    bad_scales = json.loads(json.dumps(base))
    bad_scales["detection"]["scales"] = []
    with pytest.raises(ConfigError, match="scales"):
        Profile.from_dict(bad_scales)
    bad_bool = dict(base, cannon_enabled="false")
    with pytest.raises(ConfigError, match="cannon_enabled"):
        Profile.from_dict(bad_bool)
    bad_priority = json.loads(json.dumps(base))
    bad_priority["tokens"][0]["priority"] = 3.5
    with pytest.raises(ConfigError, match="priority"):
        Profile.from_dict(bad_priority)


def test_profile_store_errors(catalog: Catalog, tmp_path: Path) -> None:
    store = ProfileStore(tmp_path / "profiles", catalog)
    with pytest.raises(ConfigError, match="not found"):
        store.load("missing")
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(ConfigError, match="cannot read profile"):
        store.load_file(bad)
    assert store.list_profiles() == []
    with pytest.raises(ConfigError, match="Catalog"):
        ProfileStore(tmp_path, None).save(catalog.default_profile())


def test_profile_from_dict_merges_new_catalog_tokens(catalog: Catalog) -> None:
    payload = catalog.default_profile().to_dict()
    payload["tokens"] = payload["tokens"][:2]
    parsed = ProfileModel.from_dict(payload)
    assert len(parsed.tokens) == 2
    normalized = normalize_profile(parsed, catalog)
    assert len(normalized.tokens) == len(catalog.token_order)
    validate_profile(normalized, catalog)
