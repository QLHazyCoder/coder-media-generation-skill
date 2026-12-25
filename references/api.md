# Gateway API and Credential Contract

The client calls the user's gateway, not a vendor endpoint. `CODER_API_BASE_URL` selects the API base and defaults to `https://wcf.coderapi.vip/v1`. The public catalog is read without credentials from `https://wcf.coderapi.vip/api/pricing`; only typed group names, model membership, group endpoint types, and group image capabilities are retained. Price fields are ignored.

## Credential Map

The local config is outside the repository, normally `~/.config/coder-media-generation/credentials.json`. The config file is mode `0600`, its directory mode `0700`.

```json
{
  "image_group_api_keys": {
    "image": "<key-for-this-exact-image-group>",
    "图片模型-原生4K": "<key-for-this-exact-image-group>"
  },
  "audio_group_api_keys": {
    "音频模型": "<key-for-this-exact-group>"
  },
  "video_group_api_keys": {
    "视频模型": "<key-for-this-exact-group>",
    "seedance官渠 720p 海外版": "<key-for-this-exact-group>"
  }
}
```

Every exact public image group has a separate entry in `image_group_api_keys`. A missing image group entry never falls back to another image group, a video group, or a global key. Every exact public video group has a separate entry in `video_group_api_keys`; the selected video-group key also authenticates the fixed image-upload and media-upload requests, which only verify that the caller is a gateway user.

Every exact public audio group has a separate entry in `audio_group_api_keys`. A missing audio group entry never falls back to an image-group key or a video-group key. `CODER_AUDIO_GROUP_API_KEYS_JSON` provides the same exact-name mapping for automation.

Local reference uploads use the direct upload origin and return public URLs from the public media host:

- Endpoint: `POST https://wcf.coderapi.vip/media-upload/upload` by default
- Authentication: `Authorization: Bearer <selected video-group key>`
- Body: one multipart `file` field, streamed without redirect following
- Accepted containers: MP4/WebM/MOV video and MP3/WAV/M4A audio, at most 512 MiB per file
- Accepted response URL: `https://coderapi.vip/media-upload/<v_or_a_ULID>` by default, with no query or fragment

The upload origin is configurable with `CODER_MEDIA_UPLOAD_ORIGIN`. Image uploads use its `/image-upload/upload` path; video and audio uploads use its `/media-upload/upload` path. Public image and media bases are configurable with `CODER_IMAGE_PUBLIC_BASE_URL` and `CODER_MEDIA_PUBLIC_BASE_URL`. The client validates all three values as HTTPS URLs and never derives them from a request host.

Uploaded reference URLs are cached in the workflow state by file path, size, and mtime so an interrupted submission does not upload the same file twice. A failed upload stops before the billable video POST. `--publish --file <mp4> --group <exact group>` publishes an already downloaded local video through the same endpoint and returns its public URL; it is always explicit and never retries a task.

Environment overrides are scoped: `CODER_IMAGE_GROUP_API_KEYS_JSON`, `CODER_AUDIO_GROUP_API_KEYS_JSON`, and `CODER_VIDEO_GROUP_API_KEYS_JSON` provide exact JSON maps of group names to keys. Never store a key in a workflow state, argument, source file, log, or repository.

If a user gives a key in chat, pass it through non-terminal stdin to `--api-key-stdin`; never include it as a command argument. A video key save operation is associated with the already selected group and updates only that entry.

## Catalog and Group Membership

The live response's top-level `groups[].type_name` determines which public groups are image, video, or audio groups. A model must be enabled in the selected group, and its `group_endpoint_types[group]` and `group_image_capabilities[group]` determine image availability and settings. The Skill does not infer an image group from a model's global endpoint list. Newly published image models and newly created image groups appear without a source change when their group metadata is complete. Models without a complete capability object remain unconfigured and cannot be submitted.

The first catalog read fetches the public response and stores a sanitized copy at `~/.cache/coder-media-generation/public-catalog.json` (or `$XDG_CACHE_HOME/coder-media-generation/public-catalog.json`). Only typed group names, model membership, group endpoint types, and group image capabilities are stored; prices, billing expressions, descriptions, credentials, and unrelated fields are discarded. A cached catalog younger than 24 hours is used without a network request. An older cache triggers an automatic refresh and is replaced after a valid response. If refresh fails, the last cached catalog is returned with a stale warning; the bundled snapshot is used only when there is no usable local cache. `--refresh-catalog` on `--list-models` or `--begin`, or `CODER_MEDIA_REFRESH_CATALOG=1`, forces an early refresh. `CODER_MEDIA_CATALOG_CACHE_PATH` changes the cache file location. `CODER_MEDIA_OFFLINE_CATALOG=1` bypasses the network and uses the bundled snapshot.

The last verified public catalog contained these five video groups:

| Public group | Group and model range | Public video models in that group |
| --- | --- | --- |
| `视频模型` | Other active video models. Use each model's verified profile. | `grok-imagine-video`, `grok-imagine-video-1.5`, `H3`, `seedance-2.0`, `seedance-2.5-draft`, `seedance-2.5-flash`, `seedance-2.5`, `seedance-2.0-fast-offical`, `seedance-2.0-mini-offical`, `seedance-2.0-offical`, `wan3.0-official`, `muse-video-2.0`, `muse-video-2.0-60s`, `doubao-seedance-2-0-260128`, `doubao-seedance-2-0-fast-260128`, `doubao-seedance-2-0-mini-260615`, `doubao-seedance-2-5-260628` |
| `seedance官渠 720&1080p 国内` | Domestic group. Supports 720p, 1080p, 4K, and asset library. Seedance 2.0 and 2.5 reach 4K. Fast and Mini reach 720p. | Four `doubao-seedance-*` models listed below |
| `视频-seedance官渠-全分辨率-国内` | Domestic full-resolution group. Seedance 2.0 and 2.5 reach 4K. Fast and Mini reach 720p. | Four `doubao-seedance-*` models listed below |
| `seedance官渠 全分辨率 海外版` | Overseas full-resolution group. Seedance 2.0 and 2.5 reach 4K. Fast and Mini reach 720p. | Four `doubao-seedance-*` models listed below |
| `seedance官渠 720p 海外版` | This group supports 720p, 1080p, 4K, assets and NSFW. Fast and Mini reach 720p. | Four `doubao-seedance-*` models listed below |

The four models shared by the latter groups are `doubao-seedance-2-0-260128`, `doubao-seedance-2-0-fast-260128`, `doubao-seedance-2-0-mini-260615`, and `doubao-seedance-2-5-260628`. This table is an offline fallback snapshot, not a replacement for live group discovery.

The current audio fallback group is `音频模型`. Its verified models are `Suno v5.5`, `suno_music`, `suno-v6-mini`, `suno-v6-wild`, `gemini-3.1-flash-tts`, and `speech-2.8`. Live catalog membership remains authoritative.

## Image Requests

- Choose an exact public image group first. The corresponding `image_group_api_keys` entry is used for both generation and editing; there is no global image credential.
- Generate: `POST /images/generations` with the exact selected model and its catalog-defined layout fields.
- Edit: `POST /images/edits` multipart. Editing is gated per model profile (`supports_editing`). Local PNG/JPEG/WebP files are signature-checked and uploaded byte-for-byte up to 50 MiB; the filename suffix is selected from the validated MIME type.
- Image generation and editing are synchronous; this skill does not poll a separate image task URL. The client waits up to 1000 seconds per request by default, with a hard maximum of 1000 seconds. It requests one `b64_json` image and saves it locally; if the gateway returns `data[0].url` instead, it downloads that exact returned URL with the same timeout.
- New image workflows use `aspect_ratio` plus `resolution` from the selected group's live capability object. The gateway converts the shared layout to `size` for OpenAI-compatible profiles and keeps native fields for profiles that declare them. The script supplies `quality=auto` only for profiles that declare quality support and does not automatically send the optional `output_format`; some channels reject that field even when the public catalog advertises output formats.

## Audio Requests

- TTS: `POST /audio/speech` with `model`, `input`, `voice`, `response_format`, `speed`, and optional `instructions`. The response is saved as a local audio file after format and size checks.
- Music: `POST /chat/completions` with the selected music model and one user message containing the music description. The client accepts returned audio data or a public audio URL and saves it locally.
- The exact group key is used for creation and any same-task query. Audio requests never use an image-group key or a video-group key.
- TTS voice names are model and service dependent. `gemini-3.1-flash-tts` exposes the verified common voice list in `model-catalog.json`; `speech-2.8` requires an explicitly supplied service-supported voice.
- Supported output formats and defaults are in `model-catalog.json`. The client does not infer a voice, format, or music setting from the model name.

## Video Requests

- Create: `POST /videos` with JSON or, for Grok local-image input, multipart.
- Status: `GET /videos/{id}`.
- Content: authenticated `GET /videos/{id}/content`, saved as a local MP4 after signature and size checks.
- Video requests use `seconds` or `duration` according to the selected model profile. The public group and model name remain the exact names selected by the user.
- Normalized reference fields are `input_reference`, `reference_image_urls`, `reference_video_urls`, `reference_audio_urls`, `first_frame_image_url`, and `last_frame_image_url`. The skill does not send vendor-native `content` arrays. The installed task plugin is responsible for upstream format conversion.
- Models that accept public URLs require local image files to be uploaded first. Grok accepts a local image as multipart. Upload uses the selected video-group key and the configured gateway host.
- `grok-imagine-video-1.5` accepts up to 14 public reference image URLs with `--reference-image-url` repeated once per URL. Use 480p or 720p with the URL array. The model accepts an optional single first frame, and requires a prompt for reference URLs without a first frame. Leave the audio toggle unset for this model.
- Supported parameter values and confirmed per-model duration/reference limits are in `model-catalog.json`. Do not infer options from names, pricing expressions, or another model's profile.
- Each model uses the ratio values declared in its verified profile.
- `seedance-2.0` supports 480p/720p/1080p/4K for 4–15 seconds. `seedance-2.5-draft` is 480p-only; `seedance-2.5-flash` supports 480p/720p; `seedance-2.5` supports through 4K. All three 2.5 profiles run 4–30 seconds and use the same five ratios.
- `wan3.0-official` accepts 2–30 seconds, `-1` for automatic duration, 480p/720p/1080p, the seven documented ratios (`adaptive`, `21:9`, `16:9`, `4:3`, `1:1`, `3:4`, `9:16`), up to 10 images, 5 videos, and 5 audio references, and the optional `prompt_extend`, `watermark`, `generate_audio`, and `seed` fields.
- `muse-video-2.0` takes 4–30 seconds and `muse-video-2.0-60s` takes 4–60 seconds. Both output 720p. The 20-image limit includes the first and last frames, and both models also accept up to 5 video and 5 audio references.

## Task Safety

Before a video POST, persist the `submitting` state. Once a request may have reached the gateway, do not submit again automatically, including on timeout, network error, `429`, or `5xx`. Retain the state for task-ID recovery. Polling and downloading the same task can be retried; the skill never creates a second task to recover a lost response.

Status and content requests use the same selected group's key as creation. Redirects are not followed, preventing bearer-token forwarding. MP4 output is capped at 512 MiB and is created exclusively, so an existing output file is not overwritten.

Before an audio POST, persist the `submitting` state. A timeout, network error, `429`, or `5xx` moves the workflow to an uncertain state and never triggers an automatic second submission. Audio output files are capped at 512 MiB and are created exclusively.
