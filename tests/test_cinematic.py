"""Unit tests for the cinematic pipeline helpers (no network, no keys)."""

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
            cached = cinematic.scene_cache_path(tmp, prompt, "test-model")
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


if __name__ == "__main__":
    unittest.main()
