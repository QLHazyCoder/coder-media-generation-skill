#!/usr/bin/env python3
"""Load live public model/group membership and join it to verified capabilities."""

from __future__ import annotations

import json
import os
import datetime as dt
import secrets
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


CATALOG_FILE = Path(__file__).resolve().parents[1] / "references" / "model-catalog.json"
MAX_CATALOG_BYTES = 8 * 1024 * 1024
CATALOG_TIMEOUT_SECONDS = 10
CATALOG_USER_AGENT = "CoderMediaGenerationSkill/1.0"
CATALOG_CACHE_TTL_SECONDS = 24 * 60 * 60
CATALOG_CACHE_VERSION = 1
CATALOG_CACHE_ENV_VAR = "CODER_MEDIA_CATALOG_CACHE_PATH"
CATALOG_REFRESH_ENV_VAR = "CODER_MEDIA_REFRESH_CATALOG"
MEDIA_GROUP_TYPES = {
    "image": "图片",
    "video": "视频",
    "audio": "音频",
}


def catalog_cache_path() -> Path:
    configured = os.environ.get(CATALOG_CACHE_ENV_VAR, "").strip()
    if configured:
        return Path(configured).expanduser()
    cache_home = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    return cache_home / "coder-media-generation" / "public-catalog.json"


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _format_timestamp(value: dt.datetime) -> str:
    return value.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_timestamp(value: Any) -> dt.datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def _sanitize_remote_payload(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict) or not isinstance(payload.get("groups"), list) or not isinstance(payload.get("data"), list):
        raise ValueError("public model catalog response has an invalid shape")

    groups: list[dict[str, str]] = []
    for item in payload["groups"]:
        if not isinstance(item, dict):
            continue
        name = _safe_name(item.get("name"))
        type_name = _safe_name(item.get("type_name"))
        if name and type_name:
            groups.append({"name": name, "type_name": type_name})

    data: list[dict[str, Any]] = []
    for item in payload["data"]:
        if not isinstance(item, dict):
            continue
        model = _safe_name(item.get("model_name"))
        if not model:
            continue
        entry: dict[str, Any] = {"model_name": model}
        enabled_groups = item.get("enable_groups")
        if isinstance(enabled_groups, list):
            entry["enable_groups"] = [
                group for group in (_safe_name(value) for value in enabled_groups) if group
            ]
        endpoint_map = item.get("group_endpoint_types")
        if isinstance(endpoint_map, dict):
            clean_endpoints: dict[str, list[str]] = {}
            for raw_group, raw_endpoints in endpoint_map.items():
                group = _safe_name(raw_group)
                if not group or not isinstance(raw_endpoints, list):
                    continue
                endpoints = sorted({value for value in raw_endpoints if isinstance(value, str) and value})
                if endpoints:
                    clean_endpoints[group] = endpoints
            entry["group_endpoint_types"] = clean_endpoints
        capability_map = item.get("group_image_capabilities")
        if isinstance(capability_map, dict):
            entry["group_image_capabilities"] = {
                group: value
                for raw_group, value in capability_map.items()
                if (group := _safe_name(raw_group)) and isinstance(value, dict)
            }
        data.append(entry)
    return {"groups": groups, "data": data}


def _read_catalog_cache(expected_pricing_url: str) -> tuple[dict[str, Any], dt.datetime] | None:
    path = catalog_cache_path()
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(cached, dict) or cached.get("version") != CATALOG_CACHE_VERSION:
        return None
    if cached.get("pricing_url") != expected_pricing_url:
        return None
    fetched_at = _parse_timestamp(cached.get("fetched_at"))
    payload = cached.get("payload")
    if fetched_at is None or not isinstance(payload, dict):
        return None
    try:
        return _sanitize_remote_payload(payload), fetched_at
    except ValueError:
        return None


def _write_catalog_cache(payload: dict[str, Any], fetched_at: dt.datetime, pricing_url: str) -> None:
    path = catalog_cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    cache = {
        "version": CATALOG_CACHE_VERSION,
        "pricing_url": pricing_url,
        "fetched_at": _format_timestamp(fetched_at),
        "payload": payload,
    }
    try:
        descriptor = os.open(temporary_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as cache_file:
            json.dump(cache, cache_file, ensure_ascii=False)
            cache_file.write("\n")
        os.replace(temporary_path, path)
        os.chmod(path, 0o600)
    finally:
        temporary_path.unlink(missing_ok=True)


def _cache_age_seconds(fetched_at: dt.datetime) -> float:
    return max(0.0, (_utc_now() - fetched_at).total_seconds())


def _cache_is_fresh(fetched_at: dt.datetime) -> bool:
    age = (_utc_now() - fetched_at).total_seconds()
    return 0 <= age < CATALOG_CACHE_TTL_SECONDS


def _catalog_from_payload(
    payload: dict[str, Any],
    image_model_names: set[str] | None,
    source: str,
    fetched_at: dt.datetime,
    warning: str = "",
) -> dict[str, Any]:
    catalog = catalog_from_payload(payload, image_model_names)
    catalog["source"] = source
    catalog["warning"] = warning
    catalog["fetched_at"] = _format_timestamp(fetched_at)
    catalog["cache_age_seconds"] = int(_cache_age_seconds(fetched_at))
    return catalog


def load_capabilities() -> dict[str, Any]:
    try:
        data = json.loads(CATALOG_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"model capability catalog is missing or invalid: {error}") from error
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ValueError("model capability catalog has an unsupported version")
    return data


def _safe_name(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if not value or len(value) > 200 or any(ord(char) < 32 for char in value):
        return ""
    return value


def _media_group_names(payload: dict[str, Any]) -> dict[str, list[str]]:
    names = {media: [] for media in MEDIA_GROUP_TYPES}
    groups = payload.get("groups")
    if not isinstance(groups, list):
        return names
    for item in groups:
        if not isinstance(item, dict):
            continue
        name = _safe_name(item.get("name"))
        type_name = _safe_name(item.get("type_name"))
        if not name:
            continue
        for media, expected_type in MEDIA_GROUP_TYPES.items():
            if type_name == expected_type and name not in names[media]:
                names[media].append(name)
    return names


def _item_groups(item: dict[str, Any]) -> set[str]:
    groups = item.get("enable_groups")
    if not isinstance(groups, list):
        return set()
    return {group for group in (_safe_name(value) for value in groups) if group}


def _group_endpoint_types(item: dict[str, Any], group: str) -> set[str]:
    endpoint_map = item.get("group_endpoint_types")
    if not isinstance(endpoint_map, dict):
        return set()
    values: list[Any] = []
    for key in (group, "all"):
        candidate = endpoint_map.get(key)
        if isinstance(candidate, list):
            values.extend(candidate)
    return {value for value in values if isinstance(value, str) and value}


def _model_enabled_for_group(item_groups: set[str], group: str) -> bool:
    return group in item_groups or "all" in item_groups


def _has_image_capabilities(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    size_mode = value.get("size_mode")
    if size_mode == "dimensions":
        options = value.get("sizes")
        resolutions: Any = []
    else:
        options = value.get("aspect_ratios")
        resolutions = value.get("resolutions")
    if not isinstance(options, list) or not options or not isinstance(resolutions, list):
        return False
    if size_mode != "dimensions" and not resolutions:
        return False
    return all(isinstance(option, str) and option for option in [*options, *resolutions])


def _sorted_group_entries(groups: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    result = []
    for group, values in sorted(groups.items(), key=lambda item: item[0].casefold()):
        entry = {"group": group, **values}
        if not entry.get("models") and not entry.get("unconfigured_models"):
            continue
        for key in ("models", "unconfigured_models"):
            if isinstance(entry.get(key), list):
                entry[key] = sorted(set(entry[key]), key=str.casefold)
        if isinstance(entry.get("image_capabilities"), dict):
            entry["image_capabilities"] = {
                model: entry["image_capabilities"][model]
                for model in sorted(entry["image_capabilities"], key=str.casefold)
            }
        result.append(entry)
    return result


def _fallback_catalog(capabilities: dict[str, Any], image_model_names: set[str] | None, warning: str) -> dict[str, Any]:
    allowed_image_models = image_model_names if image_model_names is not None else set(capabilities.get("image_models", []))
    image_groups = {}
    for group, names in capabilities.get("fallback_image_groups", {}).items():
        safe_group = _safe_name(group)
        if not safe_group or not isinstance(names, list):
            continue
        supported = [name for name in names if name in allowed_image_models and name in capabilities.get("image_models", [])]
        unsupported = [name for name in names if name not in supported]
        image_groups[safe_group] = {"models": supported, "unconfigured_models": unsupported}
    video_profiles = capabilities["video_models"]
    video_groups = {}
    for group, names in capabilities["fallback_video_groups"].items():
        safe_group = _safe_name(group)
        if not safe_group or not isinstance(names, list):
            continue
        supported = [name for name in names if name in video_profiles]
        unsupported = [name for name in names if name not in video_profiles]
        video_groups[safe_group] = {"models": supported, "unconfigured_models": unsupported}
    audio_profiles = capabilities.get("audio_models", {})
    audio_groups = {}
    for group, names in capabilities.get("fallback_audio_groups", {}).items():
        safe_group = _safe_name(group)
        if not safe_group or not isinstance(names, list):
            continue
        supported = [name for name in names if name in audio_profiles]
        unsupported = [name for name in names if name not in audio_profiles]
        audio_groups[safe_group] = {"models": supported, "unconfigured_models": unsupported}
    return {
        "source": "bundled_snapshot",
        "warning": warning,
        "image_groups": _sorted_group_entries(image_groups),
        "video_groups": _sorted_group_entries(video_groups),
        "audio_groups": _sorted_group_entries(audio_groups),
    }


def catalog_from_payload(payload: Any, image_model_names: set[str] | None = None) -> dict[str, Any]:
    capabilities = load_capabilities()
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ValueError("public model catalog response has an invalid shape")

    video_profiles = capabilities["video_models"]
    audio_profiles = capabilities.get("audio_models", {})
    media_groups = _media_group_names(payload)
    image_groups: dict[str, dict[str, Any]] = {
        group: {"models": [], "unconfigured_models": [], "image_capabilities": {}}
        for group in media_groups["image"]
    }
    video_groups: dict[str, dict[str, list[str]]] = {
        group: {"models": [], "unconfigured_models": []}
        for group in media_groups["video"]
    }
    audio_groups: dict[str, dict[str, list[str]]] = {
        group: {"models": [], "unconfigured_models": []}
        for group in media_groups["audio"]
    }
    for item in payload["data"]:
        if not isinstance(item, dict):
            continue
        model = _safe_name(item.get("model_name"))
        if not model:
            continue
        item_groups = _item_groups(item)
        allowed = image_model_names is None or model in image_model_names
        for group, entry in image_groups.items():
            if not _model_enabled_for_group(item_groups, group):
                continue
            if "image-generation" not in _group_endpoint_types(item, group):
                continue
            capability_map = item.get("group_image_capabilities")
            if not isinstance(capability_map, dict):
                capability_map = {}
            live_capabilities = capability_map.get(group, capability_map.get("all"))
            if allowed and _has_image_capabilities(live_capabilities):
                if model not in entry["models"]:
                    entry["models"].append(model)
                entry["image_capabilities"][model] = live_capabilities
            elif model not in entry["unconfigured_models"]:
                entry["unconfigured_models"].append(model)

        for group, entry in video_groups.items():
            if not _model_enabled_for_group(item_groups, group):
                continue
            if "openai-video" not in _group_endpoint_types(item, group):
                continue
            key = "models" if model in video_profiles else "unconfigured_models"
            if model not in entry[key]:
                entry[key].append(model)

        for group, entry in audio_groups.items():
            if not _model_enabled_for_group(item_groups, group):
                continue
            key = "models" if model in audio_profiles else "unconfigured_models"
            if model not in entry[key]:
                entry[key].append(model)

    return {
        "source": "live",
        "warning": "",
        "image_groups": _sorted_group_entries(image_groups),
        "video_groups": _sorted_group_entries(video_groups),
        "audio_groups": _sorted_group_entries(audio_groups),
    }


def load_public_catalog(image_model_names: set[str] | None = None, force_refresh: bool = False) -> dict[str, Any]:
    capabilities = load_capabilities()
    offline = os.environ.get("CODER_MEDIA_OFFLINE_CATALOG", "").strip().lower() in {"1", "true", "yes"}
    if offline:
        return _fallback_catalog(capabilities, image_model_names, "Offline mode is active; using the bundled group snapshot.")

    force_refresh = force_refresh or os.environ.get(CATALOG_REFRESH_ENV_VAR, "").strip().lower() in {"1", "true", "yes"}
    pricing_url = capabilities["pricing_url"]
    cached = _read_catalog_cache(pricing_url)
    if cached is not None and not force_refresh and _cache_is_fresh(cached[1]):
        return _catalog_from_payload(cached[0], image_model_names, "cache", cached[1])

    request = urllib.request.Request(
        pricing_url,
        headers={"Accept": "application/json", "User-Agent": CATALOG_USER_AGENT},
    )
    try:
        with urllib.request.urlopen(request, timeout=CATALOG_TIMEOUT_SECONDS) as response:
            body = response.read(MAX_CATALOG_BYTES + 1)
    except (urllib.error.URLError, TimeoutError, OSError):
        if cached is not None:
            return _catalog_from_payload(
                cached[0],
                image_model_names,
                "cache",
                cached[1],
                "Public catalog unavailable; using the cached catalog, which may be stale.",
            )
        return _fallback_catalog(capabilities, image_model_names, "Public catalog unavailable; using the bundled group snapshot, which may be stale.")
    if len(body) > MAX_CATALOG_BYTES:
        if cached is not None:
            return _catalog_from_payload(
                cached[0],
                image_model_names,
                "cache",
                cached[1],
                "Public catalog exceeded the response limit; using the cached catalog, which may be stale.",
            )
        return _fallback_catalog(capabilities, image_model_names, "Public catalog exceeded the response limit; using the bundled group snapshot, which may be stale.")
    try:
        payload = _sanitize_remote_payload(json.loads(body))
        fetched_at = _utc_now()
        catalog = _catalog_from_payload(payload, image_model_names, "live", fetched_at)
        try:
            _write_catalog_cache(payload, fetched_at, pricing_url)
        except OSError:
            pass
        return catalog
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        if cached is not None:
            return _catalog_from_payload(
                cached[0],
                image_model_names,
                "cache",
                cached[1],
                "Public catalog response was invalid; using the cached catalog, which may be stale.",
            )
        return _fallback_catalog(capabilities, image_model_names, "Public catalog response was invalid; using the bundled group snapshot, which may be stale.")


def video_groups_by_name(catalog: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        entry["group"]: entry
        for entry in catalog.get("video_groups", [])
        if isinstance(entry, dict) and isinstance(entry.get("group"), str)
    }


def image_groups_by_name(catalog: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        entry["group"]: entry
        for entry in catalog.get("image_groups", [])
        if isinstance(entry, dict) and isinstance(entry.get("group"), str)
    }


def audio_groups_by_name(catalog: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        entry["group"]: entry
        for entry in catalog.get("audio_groups", [])
        if isinstance(entry, dict) and isinstance(entry.get("group"), str)
    }
