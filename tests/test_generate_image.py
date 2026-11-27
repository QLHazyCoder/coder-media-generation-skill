from __future__ import annotations

import base64
from email import policy
from email.parser import BytesParser
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "generate_image.py"
PNG_BYTES = b"\x89PNG\r\n\x1a\nmock-image"
sys.path.insert(0, str(ROOT / "scripts"))
import generate_image as generator
import media_catalog


class MockCoderAPIHandler(BaseHTTPRequestHandler):
    requests: list[dict] = []
    base_url = ""
    response_mode = "b64"
    failures_remaining = 0
    failure_status = 503

    def log_message(self, format: str, *args: object) -> None:
        return

    def do_POST(self) -> None:
        length = int(self.headers["Content-Length"])
        request_body = self.rfile.read(length)
        content_type = self.headers.get("Content-Type", "")
        if content_type.startswith("application/json"):
            payload = json.loads(request_body)
        else:
            message = BytesParser(policy=policy.default).parsebytes(
                f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("ascii") + request_body
            )
            payload = {"_content_type": content_type}
            for part in message.iter_parts():
                name = part.get_param("name", header="content-disposition")
                if not name:
                    continue
                value = part.get_payload(decode=True)
                if name == "image":
                    payload["_image_bytes"] = value
                    payload["_image_content_type"] = part.get_content_type()
                    payload["_image_filename"] = part.get_filename()
                else:
                    payload[name] = value.decode("utf-8")
        self.__class__.requests.append(payload)
        if self.__class__.failures_remaining:
            self.__class__.failures_remaining -= 1
            body = json.dumps({"error": {"message": "temporary upstream failure"}}).encode("utf-8")
            self.send_response(self.__class__.failure_status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        image_data = {"mime_type": "image/png", "revised_prompt": "mock revised prompt"}
        if self.__class__.response_mode == "url":
            image_data["url"] = f"{self.__class__.base_url}/generated.png"
        else:
            image_data["b64_json"] = base64.b64encode(PNG_BYTES).decode("ascii")
        body = json.dumps({"created": 1, "data": [image_data]}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path != "/generated.png":
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(PNG_BYTES)))
        self.end_headers()
        self.wfile.write(PNG_BYTES)


class GenerateImageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), MockCoderAPIHandler)
        MockCoderAPIHandler.base_url = f"http://127.0.0.1:{cls.server.server_port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.thread.join()
        cls.server.server_close()

    def setUp(self) -> None:
        MockCoderAPIHandler.requests = []
        MockCoderAPIHandler.response_mode = "b64"
        MockCoderAPIHandler.failures_remaining = 0
        self.credentials_temp = tempfile.TemporaryDirectory()
        self.default_config_path = Path(self.credentials_temp.name) / "credentials.json"

    def tearDown(self) -> None:
        self.credentials_temp.cleanup()

    def run_skill(
        self,
        *args: str,
        with_key: bool = True,
        config_path: Path | None = None,
        stdin: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["CODER_API_BASE_URL"] = MockCoderAPIHandler.base_url + "/v1"
        env["CODER_API_CONFIG_PATH"] = str(config_path or self.default_config_path)
        env["CODER_MEDIA_OFFLINE_CATALOG"] = "1"
        if with_key:
            env["CODER_IMAGE_GROUP_API_KEYS_JSON"] = json.dumps({"image": "test-key", "图片模型-原生4K": "test-key", "图片模型-doubao-seedream": "test-key"}, ensure_ascii=False)
        else:
            env.pop("CODER_IMAGE_GROUP_API_KEYS_JSON", None)
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            cwd=ROOT,
            env=env,
            check=False,
            text=True,
            input=stdin,
            capture_output=True,
        )

    def prepare_ready_workflow(
        self,
        prompt: str,
        model: str,
        layout_option: str,
        resolution: str | None = None,
        input_image: str | None = None,
        group: str | None = None,
    ) -> str:
        begin_args = ["--begin", "--prompt", prompt]
        if input_image:
            begin_args.extend(["--image", input_image])
        begin = self.run_skill(*begin_args)
        self.assertEqual(begin.returncode, 0, begin.stderr)
        state_path = json.loads(begin.stdout)["state"]

        if group is None:
            if model.startswith(("gemini-", "nano-banana-")) or model in {"grok-imagine-image", "grok-imagine-image-2.0", "grok-imagine-image-quality"}:
                group = "图片模型-原生4K"
            elif model.startswith("doubao-seedream-"):
                group = "图片模型-doubao-seedream"
            else:
                group = "image"
        selected = self.run_skill("--select-group", "--state", state_path, "--group", group)
        self.assertEqual(selected.returncode, 0, selected.stderr)

        configuration_command = [
            "--select-configuration",
            "--state",
            state_path,
            "--model",
            model,
            "--aspect-ratio",
            layout_option,
            "--resolution",
            resolution or "1K",
        ]
        configured = self.run_skill(*configuration_command)
        self.assertEqual(configured.returncode, 0, configured.stderr)
        self.assertEqual(json.loads(configured.stdout)["status"], "ready")
        return state_path

    def run_workflow(
        self,
        prompt: str,
        model: str,
        layout_option: str,
        output_dir: str,
        output: str | None = None,
        resolution: str | None = None,
        input_image: str | None = None,
        group: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        state_path = self.prepare_ready_workflow(prompt, model, layout_option, resolution, input_image, group)
        command = ["--generate", "--state", state_path, "--output-dir", output_dir]
        if output:
            command.extend(["--output", output])
        return self.run_skill(*command)

    def test_gpt_image_writes_base64_response(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            result = self.run_workflow(
                "a neon city",
                "gpt-image-2",
                "3:2",
                directory,
                resolution="2K",
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(MockCoderAPIHandler.requests[0]["model"], "gpt-image-2")
            self.assertEqual(MockCoderAPIHandler.requests[0]["aspect_ratio"], "3:2")
            self.assertEqual(MockCoderAPIHandler.requests[0]["resolution"], "2K")
            self.assertNotIn("size", MockCoderAPIHandler.requests[0])
            self.assertEqual(MockCoderAPIHandler.requests[0]["response_format"], "b64_json")
            output = json.loads(result.stdout)
            self.assertEqual(Path(output["file"]).read_bytes(), PNG_BYTES)
            self.assertEqual(output["mime_type"], "image/png")

    def test_gpt_image_edit_uploads_a_local_attachment_as_multipart(self) -> None:
        for model in [
            "gpt-image-2",
            "gpt-image-2.6-flare",
            "gpt-image-2.6-sunburst",
            "grok-imagine-image-lite",
            "grok-imagine-image-2.0",
            "grok-imagine-image",
            "grok-imagine-image-quality",
            "grok-imagine-agent-mode",
        ]:
            with self.subTest(model=model), tempfile.TemporaryDirectory() as directory:
                input_path = Path(directory) / "reference.png"
                input_path.write_bytes(PNG_BYTES)
                result = self.run_workflow(
                    "replace the background with a night city",
                    model,
                    "1:1",
                    directory,
                    input_image=str(input_path),
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                request = MockCoderAPIHandler.requests[-1]
                self.assertTrue(request["_content_type"].startswith("multipart/form-data; boundary="))
                self.assertEqual(request["model"], model)
                self.assertEqual(request["aspect_ratio"], "1:1")
                self.assertEqual(request["resolution"], "1K")
                self.assertNotIn("size", request)
                self.assertNotIn("output_format", request)
                self.assertEqual(request["response_format"], "b64_json")
                self.assertEqual(request["_image_bytes"], PNG_BYTES)
                self.assertEqual(request["_image_content_type"], "image/png")
                self.assertEqual(json.loads(result.stdout)["operation"], "edit")

    def test_image_edit_rejects_unsupported_local_files(self) -> None:
        for filename, content in [
            ("notes.txt", b"not an image"),
            ("animation.gif", b"GIF89a" + b"\x00" * 8),
        ]:
            with self.subTest(filename=filename), tempfile.TemporaryDirectory() as directory:
                input_path = Path(directory) / filename
                input_path.write_bytes(content)
                result = self.run_skill(
                    "--begin", "--prompt", "edit this", "--image", str(input_path)
                )
                self.assertEqual(result.returncode, 1)
                self.assertIn("PNG, JPEG, or WebP", result.stderr)
                self.assertEqual(MockCoderAPIHandler.requests, [])

    def test_image_edit_uses_validated_mime_for_safe_multipart_filename(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            input_path = Path(directory) / "reference.\r\nContent-Type:text_plain"
            input_path.write_bytes(PNG_BYTES)
            result = self.run_workflow(
                "replace the background",
                "gpt-image-2",
                "1:1",
                directory,
                input_image=str(input_path),
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        request = MockCoderAPIHandler.requests[-1]
        self.assertEqual(request["_image_filename"], "input.png")
        self.assertEqual(request["_image_content_type"], "image/png")

    def test_image_edit_rejects_models_without_editing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            input_path = Path(directory) / "reference.png"
            input_path.write_bytes(PNG_BYTES)
            begin = self.run_skill("--begin", "--prompt", "edit this", "--image", str(input_path))
            state_path = json.loads(begin.stdout)["state"]
            selected = self.run_skill("--select-group", "--state", state_path, "--group", "图片模型-原生4K")
            self.assertEqual(selected.returncode, 0, selected.stderr)
            unsupported = self.run_skill(
                "--select-model",
                "--state",
                state_path,
                "--model",
                "gemini-3.1-flash-image-preview",
            )
            self.assertEqual(unsupported.returncode, 1)
            self.assertIn("does not support image editing", unsupported.stderr)
            generator.remove_workflow_state(Path(state_path))

    def test_gpt_image_2_exposes_unified_layout_options(self) -> None:
        catalog = next(item for item in generator.model_catalog_for_output() if item["model"] == "gpt-image-2")
        self.assertEqual(catalog["parameter"], "aspect_ratio_resolution")
        self.assertEqual(catalog["options"], generator.GPT_IMAGE_ASPECT_RATIOS)
        self.assertEqual(catalog["resolution_options"], ["1K", "2K", "4K"])
        self.assertEqual(catalog["options"], generator.IMAGE_ASPECT_RATIOS)

        begin = self.run_skill("--begin", "--prompt", "a landscape scene")
        state_path = json.loads(begin.stdout)["state"]
        selected = self.run_skill("--select-group", "--state", state_path, "--group", "image")
        self.assertEqual(selected.returncode, 0, selected.stderr)
        layout = self.run_skill("--select-model", "--state", state_path, "--model", "gpt-image-2")
        self.assertEqual(layout.returncode, 0, layout.stderr)
        self.assertEqual(json.loads(layout.stdout)["resolution_options"], ["1K", "2K", "4K"])
        generator.remove_workflow_state(Path(state_path))

    def test_complete_configuration_skips_the_intermediate_layout_question(self) -> None:
        begin = self.run_skill("--begin", "--prompt", "a wide mountain scene")
        self.assertEqual(begin.returncode, 0, begin.stderr)
        workflow = json.loads(begin.stdout)
        self.assertEqual(workflow["status"], "group_selection")
        self.assertEqual(workflow["action"], "ask_user_to_choose_image_group")

        selected = self.run_skill("--select-group", "--state", workflow["state"], "--group", "image")
        self.assertEqual(selected.returncode, 0, selected.stderr)
        workflow = json.loads(selected.stdout)
        self.assertEqual(workflow["status"], "model_selection")

        configured = self.run_skill(
            "--select-configuration",
            "--state",
            workflow["state"],
            "--model",
            "gpt-image-2",
            "--aspect-ratio",
            "3:2",
            "--resolution",
            "2K",
        )
        self.assertEqual(configured.returncode, 0, configured.stderr)
        ready = json.loads(configured.stdout)
        self.assertEqual(ready["status"], "ready")
        self.assertEqual(ready["layout"], {"aspect_ratio": "3:2", "resolution": "2K"})
        generator.remove_workflow_state(Path(workflow["state"]))

    def test_bundled_model_catalog_preserves_verified_fallback_capabilities(self) -> None:
        catalog = generator.model_catalog_for_output()
        self.assertEqual(
            [item["model"] for item in catalog],
            [
                "gpt-image-2",
                "gpt-image-2.5",
                "gpt-image-2.5-flare",
                "gpt-image-2.5-sunburst",
                "gpt-image-2.6-flare",
                "gpt-image-2.6-sunburst",
                "doubao-seedream-4.0",
                "doubao-seedream-4.5",
                "doubao-seedream-5.0-lite",
                "doubao-seedream-5.0-pro",
                "doubao-seedream-5.5",
                "doubao-seedream-5.5-nsfw",
                "nano-banana-2",
                "nano-banana-pro",
                "nano-banana-2.1",
                "gemini-3-pro-image-preview",
                "gemini-3.1-flash-image-preview",
                "grok-imagine-image-lite",
                "grok-imagine-image-2.0",
                "grok-imagine-image",
                "grok-imagine-image-quality",
                "grok-imagine-agent-mode",
            ],
        )
        by_model = {item["model"]: item for item in catalog}
        for model_name in ["gemini-3-pro-image-preview", "gemini-3.1-flash-image-preview"]:
            model = by_model[model_name]
            self.assertEqual(model["parameter"], "aspect_ratio_resolution")
            self.assertEqual(model["resolution_options"], ["1K", "2K", "4K"])
            self.assertEqual(model["capabilities"]["aspect_ratios"], generator.GEMINI_NATIVE_IMAGE_ASPECT_RATIOS)
            self.assertFalse(model["capabilities"]["supports_editing"])

        for model_name in ["nano-banana-2", "nano-banana-pro", "nano-banana-2.1"]:
            model = by_model[model_name]
            self.assertEqual(model["parameter"], "aspect_ratio_resolution")
            self.assertEqual(model["options"], generator.GEMINI_NATIVE_IMAGE_ASPECT_RATIOS)
            self.assertEqual(model["resolution_options"], ["1K", "2K", "4K"])
            self.assertEqual(model["capabilities"]["provider"], "gemini")
            self.assertFalse(model["capabilities"]["supports_editing"])

        for model_name in [
            "gpt-image-2",
            "gpt-image-2.5",
            "gpt-image-2.5-flare",
            "gpt-image-2.5-sunburst",
            "gpt-image-2.6-flare",
            "gpt-image-2.6-sunburst",
        ]:
            model = by_model[model_name]
            self.assertEqual(model["parameter"], "aspect_ratio_resolution")
            self.assertEqual(model["options"], generator.GPT_IMAGE_ASPECT_RATIOS)
            self.assertEqual(model["resolution_options"], ["1K", "2K", "4K"])
            self.assertEqual(model["capabilities"], generator.GPT_IMAGE_CAPABILITIES)

        for model_name in [
            "grok-imagine-image",
            "grok-imagine-image-quality",
            "grok-imagine-agent-mode",
            "grok-imagine-image-lite",
            "grok-imagine-image-2.0",
        ]:
            model = by_model[model_name]
            self.assertEqual(model["parameter"], "aspect_ratio_resolution")
            self.assertEqual(model["options"], generator.GPT_IMAGE_ASPECT_RATIOS)
            self.assertEqual(model["resolution_options"], ["1K", "2K", "4K"])
            self.assertEqual(model["capabilities"]["provider"], "openai")
            self.assertTrue(model["capabilities"]["supports_editing"])

        for model_name in [
            "doubao-seedream-4.0",
            "doubao-seedream-4.5",
            "doubao-seedream-5.0-lite",
            "doubao-seedream-5.0-pro",
            "doubao-seedream-5.5",
            "doubao-seedream-5.5-nsfw",
        ]:
            model = by_model[model_name]
            self.assertEqual(model["parameter"], "aspect_ratio_resolution")
            self.assertEqual(model["options"], generator.GPT_IMAGE_ASPECT_RATIOS)
            self.assertEqual(model["resolution_options"], ["1K", "2K", "4K"])
            self.assertEqual(model["capabilities"], generator.GPT_IMAGE_CAPABILITIES)

    def test_live_capabilities_build_runtime_profile_without_model_mapping(self) -> None:
        capabilities = {
            "provider": "gemini",
            "size_mode": "aspect_ratio_resolution",
            "aspect_ratios": ["1:1", "16:9"],
            "resolutions": ["1K", "2K"],
            "default_aspect_ratio": "1:1",
            "default_resolution": "1K",
            "supports_editing": False,
            "max_images": 4,
        }
        catalog = generator.model_catalog_for_output({"new-image-model"}, {"new-image-model": capabilities})
        self.assertEqual(len(catalog), 1)
        self.assertEqual(catalog[0]["model"], "new-image-model")
        self.assertEqual(catalog[0]["options"], ["1:1", "16:9"])
        self.assertEqual(catalog[0]["capabilities"], capabilities)

    def test_live_dimension_capabilities_build_size_payload(self) -> None:
        capabilities = {
            "provider": "openai",
            "size_mode": "dimensions",
            "sizes": ["1024x1024", "1536x1024"],
            "qualities": ["standard"],
            "default_size": "1024x1024",
            "default_quality": "standard",
        }
        config = generator.image_config_from_capabilities("future-dimensions", capabilities)
        self.assertIsNotNone(config)
        payload = generator.build_payload(
            generator.argparse.Namespace(
                prompt="a test image",
                model="future-dimensions",
                size="1536x1024",
                aspect_ratio=None,
                resolution=None,
                timeout=60,
            ),
            config,
        )
        self.assertEqual(payload["size"], "1536x1024")
        self.assertEqual(payload["quality"], "standard")

    def test_gpt_image_models_use_unified_layout_and_defaults(self) -> None:
        for model in [
            "gpt-image-2.5",
            "gpt-image-2.5-flare",
            "gpt-image-2.5-sunburst",
            "gpt-image-2.6-flare",
            "gpt-image-2.6-sunburst",
        ]:
            with self.subTest(model=model), tempfile.TemporaryDirectory() as directory:
                result = self.run_workflow("a glowing nebula", model, "1:1", directory, resolution="2K")
                self.assertEqual(result.returncode, 0, result.stderr)
                payload = MockCoderAPIHandler.requests[-1]
                self.assertEqual(payload["model"], model)
                self.assertEqual(payload["aspect_ratio"], "1:1")
                self.assertEqual(payload["resolution"], "2K")
                self.assertNotIn("size", payload)
                self.assertEqual(payload["quality"], "auto")
                self.assertNotIn("output_format", payload)

    def test_gemini_model_name_and_resolution_are_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            result = self.run_workflow(
                "a mountain lake",
                "gemini-3.1-flash-image-preview",
                "16:9",
                directory,
                resolution="4K",
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            payload = MockCoderAPIHandler.requests[0]
            self.assertEqual(payload["model"], "gemini-3.1-flash-image-preview")
            self.assertEqual(payload["aspect_ratio"], "16:9")
            self.assertEqual(payload["resolution"], "4K")
            self.assertNotIn("size", payload)

    def test_gemini_rejects_unsupported_resolution(self) -> None:
        begin = self.run_skill("--begin", "--prompt", "a mountain lake")
        state_path = json.loads(begin.stdout)["state"]
        selected = self.run_skill("--select-group", "--state", state_path, "--group", "图片模型-原生4K")
        self.assertEqual(selected.returncode, 0, selected.stderr)
        select_model = self.run_skill(
            "--select-model",
            "--state",
            state_path,
            "--model",
            "gemini-3-pro-image-preview",
        )
        self.assertEqual(select_model.returncode, 0, select_model.stderr)
        unsupported = self.run_skill(
            "--select-layout",
            "--state",
            state_path,
            "--aspect-ratio",
            "16:9",
            "--resolution",
            "8K",
        )
        self.assertEqual(unsupported.returncode, 1)
        self.assertIn("unsupported resolution", unsupported.stderr)
        generator.remove_workflow_state(Path(state_path))

    def test_grok_model_names_use_current_openai_compatible_capabilities(self) -> None:
        for model in [
            "grok-imagine-image-lite",
            "grok-imagine-image-2.0",
            "grok-imagine-image",
            "grok-imagine-image-quality",
            "grok-imagine-agent-mode",
        ]:
            with self.subTest(model=model), tempfile.TemporaryDirectory() as directory:
                result = self.run_workflow(
                    "a cinematic city skyline",
                    model,
                    "1:8",
                    directory,
                    resolution="4K",
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                payload = MockCoderAPIHandler.requests[-1]
                self.assertEqual(payload["model"], model)
                self.assertEqual(payload["aspect_ratio"], "1:8")
                self.assertEqual(payload["resolution"], "4K")
                self.assertEqual(payload["quality"], "auto")
                self.assertNotIn("size", payload)

    def test_ready_legacy_size_workflow_still_generates_with_original_payload(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "workflow.json"
            generator.write_private_json(
                state_path,
                {
                    "version": generator.WORKFLOW_STATE_VERSION,
                    "prompt": "a square icon",
                    "status": "ready",
                    "group": "image",
                    "model": "gpt-image-2",
                    "layout": {"size": "1536x1024"},
                    "catalog": media_catalog._fallback_catalog(
                        media_catalog.load_capabilities(),
                        set(media_catalog.load_capabilities()["image_models"]),
                        "test",
                    ),
                },
            )
            result = self.run_skill("--generate", "--state", str(state_path), "--output-dir", directory)
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = MockCoderAPIHandler.requests[-1]
        self.assertEqual(payload["size"], "1536x1024")
        self.assertEqual(payload["quality"], "auto")
        self.assertEqual(payload["output_format"], "png")
        self.assertNotIn("aspect_ratio", payload)
        self.assertNotIn("resolution", payload)

    def test_url_response_is_downloaded(self) -> None:
        MockCoderAPIHandler.response_mode = "url"
        with tempfile.TemporaryDirectory() as directory:
            result = self.run_workflow(
                "a square icon",
                "gpt-image-2",
                "1:1",
                directory,
                "icon",
                resolution="1K",
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            output = json.loads(result.stdout)
            self.assertTrue(output["file"].endswith("icon.png"))
            self.assertEqual(Path(output["file"]).read_bytes(), PNG_BYTES)

    def test_missing_key_stops_at_key_storage_decision_before_a_request(self) -> None:
        result = self.run_skill("--begin", "--prompt", "a cat", with_key=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        workflow = json.loads(result.stdout)
        self.assertEqual(workflow["status"], "group_selection")
        selected = self.run_skill("--select-group", "--state", workflow["state"], "--group", "image", with_key=False)
        self.assertEqual(selected.returncode, 0, selected.stderr)
        workflow = json.loads(selected.stdout)
        self.assertEqual(workflow["status"], "key_storage_decision")
        self.assertEqual(workflow["group"], "image")
        self.assertIn("security_reminder", workflow)
        generate = self.run_skill("--generate", "--state", workflow["state"], with_key=False)
        self.assertEqual(generate.returncode, 1)
        self.assertIn("workflow is not ready", generate.stderr)
        generator.remove_workflow_state(Path(workflow["state"]))
        self.assertEqual(MockCoderAPIHandler.requests, [])

    def test_workflow_state_uses_a_private_directory_without_changing_temp_root(self) -> None:
        temporary_root = Path(tempfile.gettempdir())
        original_mode = stat.S_IMODE(temporary_root.stat().st_mode)
        state_path = generator.create_workflow_state("a cat")
        try:
            self.assertEqual(stat.S_IMODE(state_path.parent.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(temporary_root.stat().st_mode), original_mode)
        finally:
            generator.remove_workflow_state(state_path)

    def test_direct_prompt_cannot_use_an_implicit_model_or_layout(self) -> None:
        result = self.run_skill("--prompt", "a cat")
        self.assertEqual(result.returncode, 1)
        self.assertIn("choose exactly one operation", result.stderr)
        self.assertEqual(MockCoderAPIHandler.requests, [])

    def test_transient_failures_retry_up_to_three_attempts(self) -> None:
        MockCoderAPIHandler.failures_remaining = 2
        with tempfile.TemporaryDirectory() as directory:
            result = self.run_workflow("a neon city", "gpt-image-2", "1:1", directory)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(MockCoderAPIHandler.requests), 3)

    def test_three_failures_require_user_confirmation_before_another_round(self) -> None:
        MockCoderAPIHandler.failures_remaining = 3
        state_path = self.prepare_ready_workflow("a neon city", "gpt-image-2", "1:1")
        exhausted = self.run_skill("--generate", "--state", state_path)
        self.assertEqual(exhausted.returncode, 0, exhausted.stderr)
        workflow = json.loads(exhausted.stdout)
        self.assertEqual(workflow["status"], "retry_exhausted")
        self.assertEqual(workflow["attempts"], 3)
        self.assertEqual(workflow["action"], "ask_user_to_continue_retrying")
        self.assertEqual(len(MockCoderAPIHandler.requests), 3)

        with tempfile.TemporaryDirectory() as directory:
            continued = self.run_skill("--continue-retry", "--state", state_path)
            self.assertEqual(continued.returncode, 0, continued.stderr)
            self.assertEqual(json.loads(continued.stdout)["status"], "ready")
            success = self.run_skill("--generate", "--state", state_path, "--output-dir", directory)
        self.assertEqual(success.returncode, 0, success.stderr)
        self.assertEqual(len(MockCoderAPIHandler.requests), 4)
        self.assertFalse(Path(state_path).exists())

    def test_timeout_cannot_exceed_1000_seconds(self) -> None:
        allowed = self.run_skill("--begin", "--prompt", "a cat", "--timeout", "1000")
        self.assertEqual(allowed.returncode, 0, allowed.stderr)
        generator.remove_workflow_state(Path(json.loads(allowed.stdout)["state"]))

        result = self.run_skill("--begin", "--prompt", "a cat", "--timeout", "1001")
        self.assertEqual(result.returncode, 1)
        self.assertIn("between 1 and 1000 seconds", result.stderr)

    def test_configure_stores_chat_key_with_private_permissions_without_network_validation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "private" / "credentials.json"
            config_path.parent.mkdir()
            generator.configure_api_key(config_path, "configured-test-key", emit_reminder=False, scope="image", group="image")
            self.assertEqual(generator.read_image_group_api_key("image", config_path), "configured-test-key")
            self.assertEqual(stat.S_IMODE(config_path.stat().st_mode), 0o600)
            self.assertEqual(json.loads(config_path.read_text(encoding="utf-8"))["image_group_api_keys"]["image"], "configured-test-key")
            generator.remove_local_api_key(config_path, scope="image", group="image")
            self.assertFalse(config_path.exists())

    def test_workflow_saves_chat_key_without_interactive_prompt(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "private" / "credentials.json"
            begin = self.run_skill("--begin", "--prompt", "a cat", with_key=False, config_path=config_path)
            self.assertEqual(begin.returncode, 0, begin.stderr)
            workflow = json.loads(begin.stdout)
            self.assertEqual(workflow["status"], "group_selection")

            selected = self.run_skill(
                "--select-group", "--state", workflow["state"], "--group", "image",
                with_key=False, config_path=config_path,
            )
            self.assertEqual(selected.returncode, 0, selected.stderr)
            workflow = json.loads(selected.stdout)
            self.assertEqual(workflow["status"], "key_storage_decision")

            saved = self.run_skill(
                "--save-local-key",
                "--state",
                workflow["state"],
                "--api-key-stdin",
                with_key=False,
                config_path=config_path,
                stdin="chat-provided-key\n",
            )
            self.assertEqual(saved.returncode, 0, saved.stderr)
            self.assertEqual(json.loads(saved.stdout)["status"], "model_selection")
            self.assertEqual(generator.read_image_group_api_key("image", config_path), "chat-provided-key")
            self.assertEqual(stat.S_IMODE(config_path.stat().st_mode), 0o600)
            generator.remove_workflow_state(Path(workflow["state"]))

    def test_environment_key_takes_precedence_over_local_config(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "credentials.json"
            generator.write_local_api_key(config_path, "saved-key", scope="image", group="image")
            with patch.dict(
                os.environ,
                {"CODER_IMAGE_GROUP_API_KEYS_JSON": '{"image":"environment-key"}', "CODER_API_CONFIG_PATH": str(config_path)},
                clear=False,
            ):
                self.assertEqual(generator.read_image_group_api_key("image", config_path), "environment-key")

    def test_image_credentials_are_isolated_by_exact_group(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "credentials.json"
            generator.write_local_api_key(config_path, "image-key", scope="image", group="image")
            generator.write_local_api_key(config_path, "seedream-key", scope="image", group="图片模型-doubao-seedream")
            self.assertEqual(generator.read_image_group_api_key("image", config_path), "image-key")
            self.assertEqual(generator.read_image_group_api_key("图片模型-doubao-seedream", config_path), "seedream-key")
            with self.assertRaisesRegex(generator.SkillError, "no API key is configured for image group"):
                generator.read_image_group_api_key("图片模型-原生4K", config_path)
            generator.remove_local_api_key(config_path, scope="image", group="image")
            self.assertEqual(generator.read_image_group_api_key("图片模型-doubao-seedream", config_path), "seedream-key")

    def test_skill_requires_key_save_offer_and_model_choice(self) -> None:
        instructions = (ROOT / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("save it without placing it in command arguments", instructions)
        self.assertIn("Each exact public video group has its own video credential", instructions)
        self.assertIn("Never fall back to an image-group key", instructions)
        self.assertIn("wait for the user to select or edit one", instructions)
        self.assertIn("--select-configuration", instructions)

    def test_successful_workflow_returns_security_reminder_after_local_key_save(self) -> None:
        descriptor, state_name = tempfile.mkstemp(prefix="coder-api-image-test-", suffix=".json")
        os.close(descriptor)
        state_path = Path(state_name)
        try:
            generator.write_private_json(
                state_path,
                {
                    "version": generator.WORKFLOW_STATE_VERSION,
                    "prompt": "a square icon",
                    "status": "ready",
                    "group": "image",
                    "model": "gpt-image-2",
                    "layout": {"aspect_ratio": "1:1", "resolution": "1K"},
                    "local_key_saved": True,
                    "catalog": media_catalog._fallback_catalog(
                        media_catalog.load_capabilities(),
                        set(media_catalog.load_capabilities()["image_models"]),
                        "test",
                    ),
                },
            )
            with tempfile.TemporaryDirectory() as directory:
                result = self.run_skill("--generate", "--state", str(state_path), "--output-dir", directory)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("security_reminder", json.loads(result.stdout))
            self.assertFalse(state_path.exists())
        finally:
            state_path.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
