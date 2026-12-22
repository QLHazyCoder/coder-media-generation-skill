from __future__ import annotations

import datetime as dt
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.error import URLError
from unittest.mock import MagicMock, patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import media_catalog


class MediaCatalogTest(unittest.TestCase):
    def image_payload(self, group: str = "image") -> dict:
        return {
            "groups": [{"name": group, "type_name": "图片"}],
            "data": [{
                "model_name": "gpt-image-2",
                "enable_groups": [group],
                "group_endpoint_types": {group: ["image-generation"]},
                "group_image_capabilities": {
                    group: {
                        "provider": "openai",
                        "size_mode": "aspect_ratio_resolution",
                        "aspect_ratios": ["1:1"],
                        "resolutions": ["1K"],
                    },
                },
                "billing_expr": "must not be cached",
                "model_price": 999,
            }],
        }

    def mock_response(self, payload: dict) -> MagicMock:
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = json.dumps(payload).encode("utf-8")
        return response

    def test_live_catalog_maps_groups_without_exposing_price_data(self) -> None:
        payload = {
            "groups": [
                {"name": "视频模型", "type_name": "视频"},
                {"name": "新增公开视频组", "type_name": "视频"},
                {"name": "image", "type_name": "图片"},
                {"name": "音频模型", "type_name": "音频"},
            ],
            "data": [
                {
                    "model_name": "grok-imagine-video",
                    "supported_endpoint_types": ["openai-video"],
                    "enable_groups": ["视频模型", "新增公开视频组"],
                    "group_endpoint_types": {
                        "视频模型": ["openai-video"],
                        "新增公开视频组": ["openai-video"],
                    },
                    "billing_expr": "must not be returned",
                },
                {
                    "model_name": "future-video-model",
                    "supported_endpoint_types": ["openai-video"],
                    "enable_groups": ["新增公开视频组"],
                    "group_endpoint_types": {"新增公开视频组": ["openai-video"]},
                    "billing_expr": "must not be returned",
                },
                {
                    "model_name": "gpt-image-2",
                    "supported_endpoint_types": ["image-generation"],
                    "enable_groups": ["image"],
                    "group_endpoint_types": {"image": ["image-generation"]},
                    "group_image_capabilities": {
                        "image": {
                            "provider": "openai",
                            "size_mode": "aspect_ratio_resolution",
                            "aspect_ratios": ["1:1"],
                            "resolutions": ["1K"],
                        }
                    },
                },
                {
                    "model_name": "speech-2.8",
                    "supported_endpoint_types": ["audio-speech", "openai"],
                    "enable_groups": ["音频模型"],
                    "group_endpoint_types": {"音频模型": ["audio-speech", "openai"]},
                    "billing_expr": "must not be returned",
                },
            ]
        }
        catalog = media_catalog.catalog_from_payload(payload, {"gpt-image-2"})
        groups = media_catalog.video_groups_by_name(catalog)
        self.assertEqual(groups["视频模型"]["models"], ["grok-imagine-video"])
        self.assertEqual(groups["新增公开视频组"]["models"], ["grok-imagine-video"])
        self.assertEqual(groups["新增公开视频组"]["unconfigured_models"], ["future-video-model"])
        image_groups = media_catalog.image_groups_by_name(catalog)
        self.assertEqual(image_groups["image"]["models"], ["gpt-image-2"])
        self.assertEqual(image_groups["image"]["image_capabilities"]["gpt-image-2"]["provider"], "openai")
        audio_groups = media_catalog.audio_groups_by_name(catalog)
        self.assertEqual(audio_groups["音频模型"]["models"], ["speech-2.8"])
        self.assertNotIn("billing_expr", str(catalog))

    def test_bundled_snapshot_has_five_exact_video_group_profiles(self) -> None:
        capabilities = media_catalog.load_capabilities()
        self.assertEqual(
            capabilities["video_models"]["doubao-seedance-2-5-260628"]["resolutions"],
            ["480p", "720p", "1080p", "4k"],
        )
        catalog = media_catalog._fallback_catalog(capabilities, set(capabilities["image_models"]), "offline")
        image_groups = media_catalog.image_groups_by_name(catalog)
        self.assertEqual(
            set(image_groups), {"image", "图片模型-doubao-seedream", "图片模型-原生4K"}
        )
        self.assertEqual(len(image_groups["图片模型-doubao-seedream"]["models"]), 6)
        groups = media_catalog.video_groups_by_name(catalog)
        self.assertEqual(len(groups), 5)
        self.assertEqual(
            set(groups),
            {
                "视频模型",
                "seedance官渠 720&1080p 国内",
                "视频-seedance官渠-全分辨率-国内",
                "seedance官渠 全分辨率 海外版",
                "seedance官渠 720p 海外版",
            },
        )
        self.assertEqual(len(groups["seedance官渠 720p 海外版"]["models"]), 4)

    def test_malformed_remote_group_names_are_ignored(self) -> None:
        payload = {
            "groups": [
                {"name": "valid", "type_name": "视频"},
                {"name": "", "type_name": "视频"},
                {"name": "x\ncommand", "type_name": "视频"},
            ],
            "data": [{
                "model_name": "grok-imagine-video",
                "supported_endpoint_types": ["openai-video"],
                "enable_groups": ["valid", "", "x\ncommand"],
                "group_endpoint_types": {"valid": ["openai-video"]},
            }]
        }
        catalog = media_catalog.catalog_from_payload(payload, set())
        self.assertEqual([group["group"] for group in catalog["video_groups"]], ["valid"])

    def test_bundled_snapshot_contains_audio_group(self) -> None:
        capabilities = media_catalog.load_capabilities()
        catalog = media_catalog._fallback_catalog(capabilities, set(capabilities["image_models"]), "offline")
        groups = media_catalog.audio_groups_by_name(catalog)
        self.assertEqual(set(groups), {"音频模型"})
        self.assertEqual(len(groups["音频模型"]["models"]), 6)

    def test_image_models_are_scoped_to_typed_groups_and_group_capabilities(self) -> None:
        payload = {
            "groups": [
                {"name": "image", "type_name": "图片"},
                {"name": "聊天组", "type_name": "OpenAI"},
            ],
            "data": [{
                "model_name": "scoped-image",
                "supported_endpoint_types": ["image-generation"],
                "enable_groups": ["image", "聊天组"],
                "group_endpoint_types": {
                    "image": ["image-generation"],
                    "聊天组": ["image-generation"],
                },
                "group_image_capabilities": {
                    "image": {"provider": "openai", "size_mode": "dimensions", "sizes": ["1024x1024"], "resolutions": []},
                    "聊天组": {"provider": "other", "size_mode": "dimensions", "sizes": ["bad"], "resolutions": []},
                },
            }],
        }
        catalog = media_catalog.catalog_from_payload(payload)
        groups = media_catalog.image_groups_by_name(catalog)
        self.assertEqual(set(groups), {"image"})
        self.assertEqual(groups["image"]["models"], ["scoped-image"])
        self.assertEqual(groups["image"]["image_capabilities"]["scoped-image"]["provider"], "openai")

    def test_first_read_fetches_and_saves_public_catalog_then_fresh_cache_is_reused(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            cache_path = Path(directory) / "cache" / "catalog.json"
            with patch.dict(os.environ, {media_catalog.CATALOG_CACHE_ENV_VAR: str(cache_path)}, clear=False), \
                 patch.object(media_catalog.urllib.request, "urlopen", return_value=self.mock_response(self.image_payload())) as fetch:
                first = media_catalog.load_public_catalog()
                self.assertEqual(first["source"], "live")
                self.assertEqual(fetch.call_count, 1)
                self.assertTrue(cache_path.exists())
                self.assertEqual(stat.S_IMODE(cache_path.stat().st_mode), 0o600)
                cached_text = cache_path.read_text(encoding="utf-8")
                self.assertNotIn("billing_expr", cached_text)
                self.assertNotIn("model_price", cached_text)

                with patch.object(media_catalog.urllib.request, "urlopen", side_effect=AssertionError("fresh cache should be used")):
                    second = media_catalog.load_public_catalog()
                self.assertEqual(second["source"], "cache")
                self.assertEqual(second["image_groups"][0]["group"], "image")

    def test_expired_cache_is_refetched_and_replaced(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            cache_path = Path(directory) / "catalog.json"
            with patch.dict(os.environ, {media_catalog.CATALOG_CACHE_ENV_VAR: str(cache_path)}, clear=False), \
                 patch.object(media_catalog.urllib.request, "urlopen", return_value=self.mock_response(self.image_payload())):
                media_catalog.load_public_catalog()
                cached = json.loads(cache_path.read_text(encoding="utf-8"))
                cached["fetched_at"] = media_catalog._format_timestamp(
                    media_catalog._utc_now() - dt.timedelta(hours=25)
                )
                cache_path.write_text(json.dumps(cached), encoding="utf-8")

                with patch.object(media_catalog.urllib.request, "urlopen", return_value=self.mock_response(self.image_payload("replacement"))) as fetch:
                    refreshed = media_catalog.load_public_catalog()
                self.assertEqual(fetch.call_count, 1)
                self.assertEqual(refreshed["source"], "live")
                self.assertEqual(refreshed["image_groups"][0]["group"], "replacement")
                self.assertIn("replacement", cache_path.read_text(encoding="utf-8"))

    def test_refresh_option_bypasses_fresh_cache(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            cache_path = Path(directory) / "catalog.json"
            with patch.dict(os.environ, {media_catalog.CATALOG_CACHE_ENV_VAR: str(cache_path)}, clear=False), \
                 patch.object(media_catalog.urllib.request, "urlopen", return_value=self.mock_response(self.image_payload())):
                media_catalog.load_public_catalog()
                with patch.object(media_catalog.urllib.request, "urlopen", return_value=self.mock_response(self.image_payload("forced"))) as fetch:
                    refreshed = media_catalog.load_public_catalog(force_refresh=True)
                self.assertEqual(fetch.call_count, 1)
                self.assertEqual(refreshed["source"], "live")
                self.assertEqual(refreshed["image_groups"][0]["group"], "forced")

    def test_expired_cache_is_used_when_remote_refresh_fails(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            cache_path = Path(directory) / "catalog.json"
            with patch.dict(os.environ, {media_catalog.CATALOG_CACHE_ENV_VAR: str(cache_path)}, clear=False), \
                 patch.object(media_catalog.urllib.request, "urlopen", return_value=self.mock_response(self.image_payload())):
                media_catalog.load_public_catalog()
                cached = json.loads(cache_path.read_text(encoding="utf-8"))
                cached["fetched_at"] = media_catalog._format_timestamp(
                    media_catalog._utc_now() - dt.timedelta(hours=25)
                )
                cache_path.write_text(json.dumps(cached), encoding="utf-8")

                with patch.object(media_catalog.urllib.request, "urlopen", side_effect=URLError("offline")):
                    result = media_catalog.load_public_catalog()
                self.assertEqual(result["source"], "cache")
                self.assertIn("may be stale", result["warning"])
                self.assertEqual(result["image_groups"][0]["group"], "image")


if __name__ == "__main__":
    unittest.main()
