# Gemini YouTube Automation

The project includes a GitHub Actions workflow that runs daily at 06:00 UTC. It:
- Generates a 600-700 word Arabic lesson script (7-9 sections) using Gemini, targeting a 4-5 minute video.
- Generates a cinematic scene image per section in one fixed visual style (Cloudflare Workers AI free allowance by default), animates it with a slow camera move, and falls back to Pexels stock footage (logged) if image generation fails.
- Burns large Arabic captions into the video and mixes low dramatic music under the narration (synthesized locally unless `assets/music/drama.mp3` or `MUSIC_PATH` provides a track).
- Produces long-form and short videos and uploads them to YouTube, Facebook and Instagram, deduplicating every platform id and saving `content_plan.json` atomically after each upload.

## Project Structure
```text
gemini-youtube-automation/
├── .github/
│   └── workflows/
│       └── generate-and-publish.yml  # Daily publishing workflow
├── src/                     # Source directory for Python modules
│   ├── cinematic.py     # Generated scenes, captions, music, publish state
│   ├── generator.py         # Code for generating content and video
│   └── uploader.py          # Code for uploading to YouTube
├── .gitignore               # Files and directories to ignore in version control
├── content_plan.json        # Contains topics for moving forward.
├── main.py                  # Main entry point to run the application
└── requirements.txt         # List of Python packages needed
```

## Setup Instructions

1. **Clone the repository** and open a terminal in the project root (the folder that contains `main.py`).

2. **Create the Python 3.12 environment and install dependencies**:
   ```bash
   python3.12 -m venv venv
   source venv/bin/activate
   python -m pip install -r requirements.txt
   ```

3. **Environment variables**
    - **`GOOGLE_API_KEY`** (required): Google AI / Gemini API key.
    - **`GEMINI_MODEL`** (optional): Gemini model name. Defaults to `gemini-3.6-flash`.
      - **`GEMINI_FALLBACK_MODELS`** (optional): Comma-separated models tried after repeated temporary server errors. Defaults to `gemini-3.8-flash,gemini-3.5-flash`.
    - **`PEXELS_API_KEY`** (required when `REQUIRE_REAL_VIDEO=true`): Pexels API key used to download real video clips.
    - **`REQUIRE_REAL_VIDEO`** (optional): Defaults to `true`; set to `false` only if image-slide fallback is intentional.
    - **`REQUIRE_FACEBOOK_UPLOAD`** (optional): Defaults to `true`; set to `false` only when Facebook publishing is intentionally disabled.
    - **`ARABIC_VOICE`** (optional): Neural Arabic voice name. Defaults to `ar-SA-HamedNeural` (Saudi Arabic male voice).
    - **`FACEBOOK_PAGE_ID`** (required when Facebook upload is enabled): ID of the Facebook Page used for publishing.
    - **`FACEBOOK_PAGE_ACCESS_TOKEN`** (required when Facebook upload is enabled): Long-lived Page access token. Keep it secret.
    - **`META_GRAPH_VERSION`** (optional): Meta Graph API version. Defaults to `v23.0`.
    - **`YOUTUBE_CREDENTIALS_JSON`** (optional): Complete OAuth credentials JSON for GitHub Actions.

4. **YouTube upload (local)**
   - Create a YouTube Data API OAuth **Desktop app** client in Google Cloud and download the JSON as `client_secrets.json` in the project root.
   - On the first run, the app opens a browser to complete OAuth and writes `credentials.json` for later runs.

## Execution methods

### Run locally

From any directory, after activating the project environment and setting the required variables:

```bash
python /path/to/ai-youtube-gen/main.py
```

The application resolves project files from its own root. With `REQUIRE_REAL_VIDEO=true`, a missing or invalid Pexels clip stops the run instead of silently producing a still-image video. Set it to `false` only when that fallback is acceptable.

On Windows, if `python` is not on your PATH, try `py main.py`.

This loads or creates `content_plan.json`, produces up to one pending lesson (long + short video), uploads to YouTube, updates lesson status, and writes artifacts under `output/`. Ensure [FFmpeg](https://ffmpeg.org/) is available for MoviePy and audio conversion. YouTube OAuth uses local `client_secrets.json`/`credentials.json`, or restores `YOUTUBE_CREDENTIALS_JSON` in automation.

When the Facebook Page variables are configured, the same long-form and Shorts videos are also published to that Page through the Meta Graph API.

### Run on GitHub Actions (scheduled)

The repo is intended to run on a **daily schedule** (for example **7:00 AM UTC**) via a workflow under `.github/workflows/` (for example `main.yml`). Typical setup:

1. In **Settings → Secrets and variables → Actions**, add these repository secrets:
   - `GOOGLE_API_KEY`
   - `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_API_TOKEN` (free generated scenes)
   - `PEXELS_API_KEY`
   - `FACEBOOK_PAGE_ID`
   - `FACEBOOK_PAGE_ACCESS_TOKEN`
   - `YOUTUBE_CREDENTIALS_JSON`: the complete contents of your local `credentials.json`.
2. The workflow in `.github/workflows/generate-and-publish.yml` installs Python and FFmpeg, runs `python main.py`, and commits the updated `content_plan.json` so the next run selects the next pending lesson.
3. Push the workflow to the default branch, then use **Actions → Generate and publish Arabic video → Run workflow** for the first test: leave **publish** unchecked (the default) for a safe dry run that produces the lesson without publishing, download the `generated-video-<run>` artifact to preview it, and only re-run with **publish** checked when you want it public. Scheduled runs execute at 06:00 UTC and publish as usual.

Keep all API keys and OAuth files in GitHub Secrets. Do not commit `.env`, `credentials.json`, or client secrets.

### Repair the first Facebook upload

The first run may have uploaded the two videos to YouTube while Facebook rejected them because the Page token had expired. After replacing `FACEBOOK_PAGE_ACCESS_TOKEN` in `.env` with a valid long-lived Page token, repair the existing files without regenerating or uploading to YouTube:

```bash
cd /Users/mac/Documents/ai/ai-youtube-gen
source venv/bin/activate
python repair_facebook_upload.py --chapter 1 --part 2 --run-id 20260825
```

Add `--force` only when you intentionally want to publish duplicate Facebook videos. The repair command stores `facebook_id` and `facebook_short_id` in `content_plan.json` after each successful upload.

### Retry YouTube thumbnails

If a video was uploaded but its thumbnail hit YouTube's size or rate limit, retry only the thumbnails without uploading duplicate videos:

```bash
python repair_youtube_thumbnails.py --chapter 1 --part 2
```

The script compresses oversized PNG files to JPEG automatically. If YouTube returns `uploadRateLimitExceeded`, it stops after the first affected thumbnail so it does not waste another request; wait about 24 hours and run the same command again. YouTube's API does not expose an exact reset time.

Adjust steps to match your actual workflow file once it is committed.

### Generate a standalone Arabic story

To create an extra story without replacing or advancing a lesson in `content_plan.json`, run:

```bash
cd /Users/mac/Documents/ai/ai-youtube-gen
source venv/bin/activate
python generate_story.py
```

The selected story is **قصة ليان والروبوت الذي تعلّم من أخطائه**. The command generates Arabic narration, validated real Pexels video clips, a long-form video, and a short video, then publishes both to the configured YouTube channel and Facebook Page. Each run is recorded under `output/stories/`; the course plan remains unchanged. If the process is interrupted after the long video is uploaded, use `repair_story_upload.py` with that run ID instead of running `generate_story.py` again.

To resume a cancelled or partially published story without re-uploading an existing YouTube video:

```bash
python repair_story_upload.py --run-id story_YYYYMMDD_HHMMSS_layan_robot
```

The repair command reads recorded IDs, uploads only missing destinations, and updates the story manifest after each successful upload. It does not modify `content_plan.json`.


## Safe trial run (dry run, no publishing)

Set `DRY_RUN=true` (or run the workflow manually from **Actions → Generate
and publish Arabic video → Run workflow** with **publish** left unchecked,
which is the default) to produce the next pending lesson completely --
real generated scenes, long-form and Shorts videos, thumbnails and
metadata under `output/` -- while uploading nothing to YouTube, Facebook
or Instagram and leaving `content_plan.json` untouched, so the same
lesson is selected again by the next run. Production failures still fail
the run loudly. In GitHub Actions, download the `generated-video-<run>`
artifact from the finished run to preview the videos. Scheduled runs
always publish; a manual run publishes only when **publish** is checked
explicitly.

## Cinematic generated scenes

By default (`GENERATED_SCENES=true`) each lesson section gets its own
generated scene image in one fixed cinematic style. The provider is
selected with `IMAGE_PROVIDER=cloudflare|gemini|pexels`:

- **`cloudflare` (default when configured, free):** Cloudflare Workers AI
  model `@cf/black-forest-labs/flux-1-schnell` (FLUX.1 [schnell],
  Apache-2.0, commercial use allowed). Workers AI includes a free
  allowance of 10,000 Neurons per day on the Free plan (resets 00:00
  UTC); one lesson needs roughly 9-11 images, far below that allowance,
  so no billing or payment card is required. Set
  `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_API_TOKEN` (token with the
  Workers AI permission) as GitHub Actions secrets. The token is sent
  only in the `Authorization` header and redacted from logs.
- **`gemini` (paid, explicit opt-in only):** `GEMINI_IMAGE_MODEL`
  (default `gemini-nano-banana-2.1`) using `GOOGLE_API_KEY`; image
  generation is a paid-tier Gemini capability and needs billing enabled.
  It is never used as an automatic fallback, so a Cloudflare failure
  cannot create charges.
- **`pexels`:** stock footage only, no generated scenes.

Images are cached under `output/scene_cache/` by prompt hash (per
provider/model). If image generation fails, the run logs the failure and
falls back to Pexels stock footage so publishing continues. Set
`REQUIRE_GENERATED_SCENES=true` to make generated scenes mandatory
instead. `REQUIRE_REAL_VIDEO=true` now only applies when generated
scenes are disabled.

Captions are burned in at `CAPTION_FONT_SIZE` (default 64) in **Cairo
ExtraBold** (SIL OFL), which the code downloads at runtime from the
official `google/fonts` repository, verifies against a pinned SHA-256,
and caches under `output/font_cache/` -- no workflow or system font
install is needed, and any download failure falls back to a system
Arabic font instead of failing the run (`ARABIC_FONT_PATH` /
`FONT_CACHE_DIR` override the location). The same font is used for the
centred intro title card (kept clear of the caption zone; the title is
not duplicated as a bottom caption) and for thumbnails, which use the
brightest/most contrasty generated scene, brightened and contrast-
enhanced, with a large auto-fitted Arabic title and a per-lesson file
name. Arabic text is shaped exactly once: logical order with
Pillow/libraqm when available, `arabic_reshaper` + `python-bidi`
otherwise. Scene prompts enforce a historically authentic
pre-industrial setting (no chimneys, modern objects, wizard hats or
fantasy). The Short is a real 30-45 second vertical video: the hook
highlight plus lesson sentences when needed, split into per-scene
segments with rotating generated scenes, narration and captions.

Publish reliability: every platform id (`youtube_id`,
`youtube_short_id`, `facebook_id`, `facebook_short_id`, `instagram_id`)
is checked before uploading and saved to `content_plan.json`
atomically and immediately after each successful upload. The workflow
saves the plan even when a run fails (`if: always()`), a required
platform failure exits non-zero and leaves the lesson incomplete, and
Meta tokens are sent in the `Authorization` header, never in URLs.

## Gulf heritage stories (قصص الخليج والتراث)

The channel now publishes Gulf folk tales (حزاوي وسوالف) instead of
lessons: ten approved stories in `content_plan.json` after the
already-published archive, told as transmitted folklore («يُروى أن…»)
with a moral, never as confirmed fact. One fixed general-Gulf
narrator (`ar-SA-HamedNeural`, rate -8%, pitch -6Hz) tells every
story in simplified Modern Standard Arabic with a general Gulf
flavour, avoiding any single country's local dialect.
Captions, title card and thumbnail all use the same Cairo ExtraBold
font: the code downloads the variable font, verifies its SHA-256, and
instantiates a static ExtraBold TTF (family literally
"Cairo ExtraBold") so libass captions match the Pillow-rendered title.
