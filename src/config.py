"""Shared project paths and environment loading."""

import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")


def env_flag(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() not in {"0", "false", "no", "off"}


REQUIRE_REAL_VIDEO = env_flag("REQUIRE_REAL_VIDEO", default=True)
REQUIRE_FACEBOOK_UPLOAD = env_flag("REQUIRE_FACEBOOK_UPLOAD", default=True)


# Cinematic generated scenes are the default visual source. Stock footage
# (Pexels) remains the logged fallback unless generated scenes are required.
GENERATED_SCENES = env_flag("GENERATED_SCENES", default=True)
REQUIRE_GENERATED_SCENES = env_flag("REQUIRE_GENERATED_SCENES", default=False)
GEMINI_IMAGE_MODEL = (
    os.getenv("GEMINI_IMAGE_MODEL", "gemini-nano-banana-2.1").strip()
    or "gemini-nano-banana-2.1"
)
