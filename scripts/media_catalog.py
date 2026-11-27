#!/usr/bin/env python3
"""Load live public model/group membership and join it to verified capabilities."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


CATALOG_FILE = Path(__file__).resolve().parents[1] / "references" / "model-catalog.json"
MAX_CATALOG_BYTES = 8 * 1024 * 1024
CATALOG_TIMEOUT_SECONDS = 10
CATALOG_USER_AGENT = "CoderMediaGenerationSkill/1.0"
MEDIA_GROUP_TYPES = {
    "image": "图片",
    "video": "视频",
    "audio": "音频",
}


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


def load_public_catalog(image_model_names: set[str] | None = None) -> dict[str, Any]:
    capabilities = load_capabilities()
    offline = os.environ.get("CODER_MEDIA_OFFLINE_CATALOG", "").strip().lower() in {"1", "true", "yes"}
    if offline:
        if image_model_names is None:
            image_model_names = set(capabilities.get("image_models", []))
        return _fallback_catalog(capabilities, image_model_names, "Offline mode is active; using the bundled group snapshot.")

    request = urllib.request.Request(
        capabilities["pricing_url"],
        headers={"Accept": "application/json", "User-Agent": CATALOG_USER_AGENT},
    )
    try:
        with urllib.request.urlopen(request, timeout=CATALOG_TIMEOUT_SECONDS) as response:
            body = response.read(MAX_CATALOG_BYTES + 1)
    except (urllib.error.URLError, TimeoutError, OSError):
        return _fallback_catalog(capabilities, image_model_names, "Public catalog unavailable; using the bundled group snapshot, which may be stale.")
    if len(body) > MAX_CATALOG_BYTES:
        return _fallback_catalog(capabilities, image_model_names, "Public catalog exceeded the response limit; using the bundled group snapshot, which may be stale.")
    try:
        payload = json.loads(body)
        return catalog_from_payload(payload, image_model_names)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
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
