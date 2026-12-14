"""Shared project paths and environment loading."""

import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")


def env_flag(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    return value.strip().lower() not in {"0", "false", "no", "off"}


# Safe trial mode: produce the full lesson (videos, thumbnail, metadata,
# real generated scenes) but skip every upload and leave content_plan.json
# untouched, so the result can be previewed before anything goes public.
DRY_RUN = env_flag("DRY_RUN", default=False)

REQUIRE_REAL_VIDEO = env_flag("REQUIRE_REAL_VIDEO", default=True)
REQUIRE_FACEBOOK_UPLOAD = env_flag("REQUIRE_FACEBOOK_UPLOAD", default=True)


# Cinematic generated scenes are the default visual source. Stock footage
# (Pexels) remains the logged fallback unless generated scenes are required.
GENERATED_SCENES = env_flag("GENERATED_SCENES", default=True)
REQUIRE_GENERATED_SCENES = env_flag("REQUIRE_GENERATED_SCENES", default=False)

# Image provider: "cloudflare" (free Workers AI allowance, the default when
# its credentials are configured), "gemini" (paid tier, explicit opt-in
# only -- never an automatic fallback, so no surprise charges), or
# "pexels" (stock footage only). Empty = cloudflare if credentials exist,
# otherwise stock footage.
IMAGE_PROVIDER = os.getenv("IMAGE_PROVIDER", "").strip().lower()
CLOUDFLARE_ACCOUNT_ID = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
CLOUDFLARE_API_TOKEN = os.getenv("CLOUDFLARE_API_TOKEN", "").strip()
CLOUDFLARE_IMAGE_MODEL = (
    os.getenv(
        "CLOUDFLARE_IMAGE_MODEL", "@cf/black-forest-labs/flux-1-schnell"
    ).strip()
    or "@cf/black-forest-labs/flux-1-schnell"
)
GEMINI_IMAGE_MODEL = (
    os.getenv("GEMINI_IMAGE_MODEL", "gemini-nano-banana-2.1").strip()
    or "gemini-nano-banana-2.1"
)
