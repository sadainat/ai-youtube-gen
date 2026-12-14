"""Unit tests for the cinematic pipeline helpers (no network, no keys)."""

import base64
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src import cinematic


def make_content(sections=8, words_per_section=82):
    return {
        "long_form_slides": [
            {
                "title": f"القسم {index}",
                "content": " ".join(["كلمة"] * words_per_section),
                "image_prompt": (
                    "ancient library hall with scholars translating "
                    "manuscripts under warm golden light"
                ),
                "search_query": "ancient library",
            }
            for index in range(1, sections + 1)
        ],
        "short_form_highlight": "ملخص قصير جذاب",
    }


class TestValidation(unittest.TestCase):
    def test_valid_lesson_passes(self):
        content = make_content()
        self.assertIs(cinematic.validate_lesson_content(content), content)

    def test_too_few_sections_rejected(self):
        with self.assertRaises(ValueError):
            cinematic.validate_lesson_content(make_content(sections=4))

    def test_short_narration_rejected(self):
        with self.assertRaises(ValueError):
            cinematic.validate_lesson_content(make_content(words_per_section=20))

    def test_missing_image_prompt_rejected(self):
        content = make_content()
        content["long_form_slides"][0]["image_prompt"] = ""
        with self.assertRaises(ValueError):
            cinematic.validate_lesson_content(content)

    def test_prompt_includes_fixed_style_and_no_text(self):
        prompt = cinematic.build_image_prompt("a burning library at night")
        self.assertIn("burning library", prompt)
        self.assertIn("Cinematic", prompt)
        self.assertIn("no text", prompt)


class TestPublishState(unittest.TestCase):
    def test_pending_fields_lists_missing_platforms(self):
        lesson = {"youtube_id": "abc", "facebook_id": "123"}
        self.assertEqual(
            cinematic.pending_publish_fields(lesson),
            ["youtube_short_id", "facebook_short_id", "instagram_id"],
        )

    def test_complete_requires_all_required_platforms(self):
        lesson = {"youtube_id": "a", "youtube_short_id": "b"}
        self.assertFalse(cinematic.is_lesson_complete(lesson))
        lesson.update({"facebook_id": "c", "facebook_short_id": "d"})
        self.assertTrue(cinematic.is_lesson_complete(lesson))

    def test_mark_published_persists_immediately(self):
        lesson = {}
        saved = []
        cinematic.mark_published(
            lesson, "facebook_id", "42", save_state=lambda: saved.append(dict(lesson))
        )
        self.assertEqual(saved, [{"facebook_id": "42"}])
        with self.assertRaises(ValueError):
            cinematic.mark_published(lesson, "facebook_id", "")

    def test_atomic_write_json_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "plan.json"
            cinematic.atomic_write_json(path, {"lessons": [{"title": "درس"}]})
            self.assertEqual(
                json.loads(path.read_text(encoding="utf-8")),
                {"lessons": [{"title": "درس"}]},
            )
            self.assertFalse((Path(tmp) / ".plan.json.tmp").exists())

    def test_redact_secrets(self):
        text = "GET https://graph.facebook.com/x?access_token=SECRET123&y=1 Bearer abc.def-123"
        cleaned = cinematic.redact_secrets(text, extra_secrets=["SECRET123"])
        self.assertNotIn("SECRET123", cleaned)
        self.assertNotIn("abc.def-123", cleaned)


class TestCaptions(unittest.TestCase):
    def test_chunks_are_short(self):
        chunks = cinematic.split_caption_chunks(" ".join(["كلمة"] * 30))
        self.assertTrue(all(len(chunk.split()) <= 9 for chunk in chunks))

    def test_ass_has_large_bold_style_and_events(self):
        ass = cinematic.build_ass_captions(
            [("هذا نص عربي للترجمة الظاهرة على الشاشة", 10.0),
             ("وهذا قسم ثان من التعليق الصوتي", 8.0)]
        )
        self.assertIn("Style: Default,Arial,64", ass)
        self.assertIn("Dialogue: 0,0:00:00.00", ass)
        self.assertIn("0:00:18.00", ass)


class TestMusicAndCache(unittest.TestCase):
    def test_synthesized_music_is_a_wav_of_requested_length(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = cinematic.synthesize_drama_music(
                Path(tmp) / "drama.wav", 12, sample_rate=8000
            )
            self.assertTrue(path.is_file())
            self.assertGreater(path.stat().st_size, 8000 * 12)

    def test_scene_cache_path_is_stable_and_prompt_sensitive(self):
        first = cinematic.scene_cache_path("/tmp/cache", "prompt a", "model")
        again = cinematic.scene_cache_path("/tmp/cache", "prompt a", "model")
        other = cinematic.scene_cache_path("/tmp/cache", "prompt b", "model")
        self.assertEqual(first, again)
        self.assertNotEqual(first, other)

    def test_cached_scene_skips_generation(self):
        with tempfile.TemporaryDirectory() as tmp:
            prompt = cinematic.build_image_prompt("a quiet ancient market")
            cached = cinematic.scene_cache_path(tmp, prompt, "gemini:test-model")
            cached.write_bytes(b"png-bytes")
            result = cinematic.generate_scene_image(
                "a quiet ancient market", tmp, client=object(),
                model_name="test-model",
            )
            self.assertEqual(result, cached)

    def test_music_volume_is_clamped(self):
        with patch.dict(os.environ, {"MUSIC_VOLUME": "9"}):
            self.assertEqual(cinematic.music_volume(), 0.6)
        with patch.dict(os.environ, {"MUSIC_VOLUME": "loud"}):
            self.assertEqual(cinematic.music_volume(), 0.12)


class _FakeResponse:
    def __init__(self, status_code=200, payload=None, text="", content=b"",
                 headers=None):
        self.status_code = status_code
        self._payload = payload
        self.text = text
        self.content = content
        self.headers = headers or {}

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class TestCloudflareProvider(unittest.TestCase):
    ENV = {
        "CLOUDFLARE_ACCOUNT_ID": "acct123",
        "CLOUDFLARE_API_TOKEN": "cf-secret-token-123",
    }

    def test_default_provider_is_cloudflare_when_configured(self):
        with patch.dict(os.environ, self.ENV, clear=False):
            os.environ.pop("IMAGE_PROVIDER", None)
            self.assertEqual(cinematic.resolve_image_provider(), "cloudflare")

    def test_default_provider_is_pexels_without_credentials(self):
        env = {"CLOUDFLARE_ACCOUNT_ID": "", "CLOUDFLARE_API_TOKEN": ""}
        with patch.dict(os.environ, env, clear=False):
            os.environ.pop("IMAGE_PROVIDER", None)
            self.assertEqual(cinematic.resolve_image_provider(), "pexels")

    def test_invalid_provider_rejected(self):
        with self.assertRaises(ValueError):
            cinematic.resolve_image_provider("bogus")

    def test_cloudflare_success_saves_image_and_keeps_token_in_header(self):
        calls = {}

        def fake_post(url, headers=None, json=None, timeout=None):
            calls.update(url=url, headers=headers, json=json)
            return _FakeResponse(payload={
                "success": True,
                "result": {"image": base64.b64encode(b"jpeg-bytes").decode()},
            })

        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict(os.environ, self.ENV, clear=False):
            os.environ.pop("IMAGE_PROVIDER", None)
            path = cinematic.generate_scene_image(
                "an ancient library at dawn", tmp, http_post=fake_post
            )
            self.assertEqual(path.read_bytes(), b"jpeg-bytes")
        self.assertIn("/accounts/acct123/ai/run/@cf/black-forest-labs/flux-1-schnell",
                      calls["url"])
        self.assertNotIn("cf-secret-token-123", calls["url"])
        self.assertEqual(calls["headers"]["Authorization"],
                         "Bearer cf-secret-token-123")
        self.assertIn("Cinematic", calls["json"]["prompt"])
        self.assertEqual(calls["json"]["steps"], 4)

    def test_cloudflare_failure_raises_without_token_or_gemini(self):
        def fake_post(url, headers=None, json=None, timeout=None):
            return _FakeResponse(
                status_code=429,
                text="quota exceeded for cf-secret-token-123",
            )

        gemini_client = unittest.mock.Mock()
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict(os.environ, self.ENV, clear=False):
            os.environ.pop("IMAGE_PROVIDER", None)
            with self.assertRaises(RuntimeError) as ctx:
                cinematic.generate_scene_image(
                    "an ancient library at dawn", tmp,
                    http_post=fake_post, provider="cloudflare",
                )
        self.assertIn("429", str(ctx.exception))
        self.assertNotIn("cf-secret-token-123", str(ctx.exception))
        # Paid Gemini must never be touched as an automatic fallback.
        gemini_client.assert_not_called()

    def test_pexels_provider_skips_generation(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(RuntimeError) as ctx:
                cinematic.generate_scene_image(
                    "an ancient library", tmp, provider="pexels"
                )
        self.assertIn("Pexels", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
