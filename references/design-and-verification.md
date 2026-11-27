# Media Skill: Design and Verification

## Project Overall Analysis

This repository is a Codex skill and local client for the user's media API gateway, not a task plugin. The gateway owns provider adaptation, channel routing, task billing, and the public API contract. The skill collects user choices, selects the matching local credential, validates known model parameters, submits through the standard API, and retrieves results for images, audio, and video.

The previous skill had one shared image-generation key and a separate New API upload key. That cannot represent one credential per media group and can accidentally route a request through a key from the wrong group. The current design stores image, audio, and video keys by exact public group name. Image generation selects a typed image group before selecting a model; the selected group owns both the model list and the credential.

The public pricing page is a client-rendered SPA. Its unauthenticated `/api/pricing` response is the runtime source for public group types, group membership, group endpoint types, and group image capabilities. The skill ignores all price data. Image settings come from the selected group's live capability object. Unknown models or incomplete group capabilities are not offered for submission.

## Refactor Design

### Group and Model Discovery

- Fetch the public catalog with a bounded timeout and response size.
- Cache the sanitized public directory and retrieval time in the user's cache directory; reuse it for 24 hours and refresh stale data automatically.
- Keep the last cached directory when a refresh fails; use the bundled snapshot only when no valid cache exists or offline mode is explicit.
- Read the top-level public group directory and select groups by their configured type (`图片`, `视频`, or `音频`).
- For image groups, require model membership plus the selected group's `group_endpoint_types` and `group_image_capabilities`.
- Map exact public group names to their models and keep image capabilities scoped to that group.
- Show newly listed groups immediately, even when they use a previously configured model.
- Show newly listed models as unconfigured until their group request contract is complete. The verified Wan public alias is included only after its upstream mapping and limits are checked.
- If the public catalog is unavailable, use the last cached directory and clearly mark it as potentially stale; use the bundled snapshot only when no valid cache exists.

### Credential Routing

```json
{
  "image_group_api_keys": {
    "<exact image group name>": "<that group's credential>"
  },
  "audio_group_api_keys": {
    "<exact audio group name>": "<that group's credential>"
  },
  "video_group_api_keys": {
    "<exact public group name>": "<that group's credential>"
  }
}
```

Image, audio, and video lookup each require an exact group key; there is no global image key and no fallback to a different group. A new key overwrites only the selected scope. The key store stays outside the repository with `0600` file and `0700` directory permissions. Secrets are read from hidden input or non-terminal stdin, never from CLI arguments.

Image uploads for video use the selected video group's key to establish gateway-user identity; there is no fourth credential requirement. Audio group keys are independent and are never used for image or video requests.

### User Workflow

The skill identifies image generation, image editing, audio generation, or video generation; loads the corresponding catalog; asks one consolidated question for the selected model's required fields; and optionally asks whether the user wants prompt optimization. Optimized candidates require the user's selection before generation. Missing group credentials stop before upload or generation.

Video references use normalized public fields. Local images are multipart only for Grok; other current video adapters convert local images to a validated public URL using the configured image-upload endpoint. Local reference videos and audio are converted to public URLs through the configured media upload origin using the selected video-group key, with per-model reference limits checked before upload and uploaded URLs cached in workflow state. Text-to-video and image/video/audio reference generation all use the standard `/v1/videos` API. Provider-specific conversion stays in the gateway plugin.

Video submission remains at-most-once from the client's perspective. Audio submission follows the same rule: the state is written as `submitting` before POST; uncertain outcomes are never retried automatically. TTS responses are saved synchronously, while music responses may provide audio data, a URL, or a task ID for same-task polling. An old unsubmitted video state must restart with an explicit group selection; no legacy global image credential is used.

## File Structure Design

| Path | Responsibility |
| --- | --- |
| `SKILL.md` | Skill selection metadata and user-facing image/video workflows, group-key routing, prompt confirmation, and billable-call safeguards. |
| `agents/openai.yaml` | Codex display name and automatic invocation metadata. |
| `scripts/generate_image.py` | Image group discovery, per-group credential storage, group-scoped capability validation, image generation/edit flow, and layout validation. |
| `scripts/generate_audio.py` | Exact audio-group discovery, TTS and music request construction, audio output extraction, task recovery, and exclusive local saves. |
| `scripts/generate_video.py` | Dynamic group selection, exact per-group key use, 13 verified video profiles, references, automatic-duration validation, video task state, polling, recovery, and MP4 download. |
| `scripts/media_catalog.py` | 24-hour public catalog cache, bounded fetch, typed image/audio/video group mapping, capability filtering, and bundled offline snapshot. |
| `references/model-catalog.json` | Verified model parameter profiles, including `wan3.0-official` mapped to `wan3.0-yuanlian`, and the current five-group offline snapshot; no price values or credentials. |
| `references/api.md` | Gateway endpoints, credential schema, group mapping, image upload behavior, and task recovery contract. |
| `references/design-and-verification.md` | This architecture, ownership boundaries, implementation checklist, and audit record. |
| `tests/test_generate_image.py` | Image compatibility, credential permissions, image behavior, and workflow tests. |
| `tests/test_generate_audio.py` | Audio group-key isolation, TTS binary output, music response extraction, and missing-key workflow tests. |
| `tests/test_generate_video.py` | Group-key isolation, model-specific validation, RollDek references, task lifecycle, upload boundaries, and no-duplicate-submit tests. |
| `tests/test_media_catalog.py` | Typed group mapping, cache freshness and refresh, malformed group names, and offline fallback tests. |
| `.gitignore` | Excludes Python caches, local config fragments, workflow state, and generated media. |
| `README.md` | Repository landing page and skill purpose. |

## Development Checklist

| Phase | Task | Status | Result |
| --- | --- | --- | --- |
| 1 | Inspect installed image/video clients, public catalog response, and deployed adapter contracts | complete | Used the installed skill as source because the previous public skill repository was older. |
| 2 | Design dynamic group-to-model catalog and per-scope credentials | complete | Image, audio, and video groups each map to independent exact-name keys; image settings are scoped to the selected group. |
| 3 | Refactor image/video clients without losing retry, task recovery, output validation, or group isolation | complete | Existing image tests and video task lifecycle tests retained. |
| 4 | Add thirteen verified video capability profiles, reference media, RollDek support, automatic-duration validation, and prompt-confirmation instructions | complete | Unknown models stay non-selectable; Wan uses its public alias and verified upstream capability profile. |
| 5 | Test, audit public files, initialize new repository, and push | complete | 49 mock/offline tests pass; live catalog read shows five groups; package validator passes; public repo is pushed on `main`. |
| 6 | Add local reference video/audio upload and explicit generated-MP4 publishing through the media host | complete | Uploads use the selected group key, check model reference limits first, cache URLs in state, stop before billable submissions on failure, and never auto-publish; 54 mock/offline tests pass. |
| 7 | Add audio catalog, group credentials, TTS/music workflow, and regression coverage | complete | Six verified audio profiles use exact audio-group keys; TTS uses `/audio/speech`, music uses `/chat/completions`, uncertain submissions are retained, and the full suite has 59 tests. |
| 8 | Verify GPT-Image-2.6 Flare/Sunburst profiles and image editing support | complete | Live catalog includes both models with no unconfigured entries; profile-driven editing now covers both 2.6 models and the multipart regression suite passes. |
| 9 | Trial removal of the image-edit input whitelist | superseded | The initial trial sent all file types to the gateway. Phase 10 restored PNG/JPEG/WebP signature checks after reviewing the accidental-upload risk. |
| 10 | Align live image capabilities and preserve existing image workflows | complete | All five Grok Imagine image aliases use their current OpenAI-compatible public capabilities; old ready `layout.size` workflows retain their original request; image-edit inputs are signature-checked and use a MIME-derived filename; upload endpoint ports are validated. |

## Phase Self-Check

- Public catalog was checked on 2026-10-20. It exposed five `openai-video` groups and twelve distinct supported video model IDs. The four Seedance public groups each exposed the same four `doubao-seedance-*` names; the `视频模型` group exposed all twelve.
- The live audio catalog is filtered by the verified six-model profile set and the exact public audio group. The parser keeps endpoint and group membership only and discards price fields.
- Video parameters come from the locally installed Grok, ZeeQi, and RollDek plugin contracts. RollDek's four model profiles are included without inventing a reference-media count limit. H3 has its own 720p-only and reference limits. Wan uses the public `wan3.0-official` alias, upstream `wan3.0-yuanlian`, 2–30 seconds, `-1` automatic duration, seven ratios, and 10/5/5 reference limits. ZeeQi duration ranges use plugin limits rather than a generic 1-3600 range.
- Group names are treated as identifiers from a public catalog, not instructions. Prices and billing expressions are discarded. The skill does not change gateway prices or model metadata.
- New video credentials are keyed by exact group name. A missing selected group key cannot fall back to another group's key. Image upload receives the current selected video key only for gateway-user validation.
- Live catalog verification on 2026-10-20 returned five groups: four Seedance groups with four models each, and `视频模型` with twelve models. At that time the image catalog returned eight configured profiles and surfaced two additional image models as unconfigured; this historical snapshot was superseded by the 2026-11-21 check below.
- Live image catalog verification on 2026-11-27 returned three configured image groups (`image`, `图片模型-doubao-seedream`, and `图片模型-原生4K`) with 9, 6, and 13 configured image models respectively. Group-scoped `group_image_capabilities` were used; query the live catalog again before relying on this snapshot.
- The client gates edits from each local profile's `supports_editing` capability rather than a hard-coded model name. The checked-out gateway adapter tests cover conversion of `aspect_ratio + resolution` to provider `size`; this does not prove the deployed gateway revision without a live revision check.
- Image edits accept PNG/JPEG/WebP signatures only and upload original bytes without transcoding. The local multipart filename is derived from that validated content type; video reference validation remains separately scoped.
- Image credentials are stored under `image_group_api_keys`; no global image credential or legacy image environment override is read. No credential value is included in source or tests.
- Image, audio, and video automation use exact JSON group maps, preserving group isolation.
- Existing image-generation request logic and the at-most-once video submit, status polling, content recovery, and MP4 safety rules remain in place.
- Local reference media and generated-output publishing upload through the direct origin `wcf.coderapi.vip` by default and return public URLs on `coderapi.vip`. The selected video-group key is the only upload credential, uploaded URLs are cached by path/size/mtime, and a failed upload never reaches the billable video POST. The upload origin and public bases are validated environment overrides, not request-host derived values. Before an unsubmitted workflow is used, only skill-generated cached URLs matching the legacy `api.qlhazycoder.tech/media-upload/<ULID>` shape are rewritten to the new public base; user-supplied external URLs and already-submitted workflow states are left unchanged.
- Audio credentials are keyed by exact public group name. TTS and music use separate workflow profiles, and no audio request falls back to image or video credentials.

## Final Review

The group-routing change passed the full Python unit suite (69 tests). After adding the cache, all nine media-catalog tests passed. Python compilation, the model catalog JSON parser, and `git diff --check` pass. A live catalog read returned three image groups with 9/6/13 configured models; the next image, video, and audio reads all came from the same 24-hour cache entry. No paid image, audio, or video request was made as part of verification.
