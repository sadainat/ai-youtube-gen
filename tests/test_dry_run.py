"""Unit tests for DRY_RUN: full production, zero uploads, plan untouched.

Heavy third-party modules (moviepy, google clients, dotenv) are stubbed
before importing main so these tests run anywhere; main's own logic --
the part that decides whether to upload -- is exercised for real with
the production/upload functions replaced by mocks.
"""

import copy
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


def _stub(name, **attrs):
    module = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    return module


_saved = {}
for _name in ("dotenv", "src.generator", "src.uploader"):
    _saved[_name] = sys.modules.get(_name)

sys.modules["dotenv"] = _stub("dotenv", load_dotenv=lambda *a, **k: None)
sys.modules["src.generator"] = _stub(
    "src.generator",
    generate_curriculum=Mock(),
    generate_lesson_content=Mock(),
    text_to_speech=Mock(),
    generate_visuals=Mock(),
    get_pexels_video=Mock(),
    create_video=Mock(),
    YOUR_NAME="test",
    ARABIC_VOICES=["ar-SA-HamedNeural"],
)
sys.modules["src.uploader"] = _stub(
    "src.uploader",
    facebook_upload_configured=Mock(return_value=True),
    upload_to_facebook=Mock(),
    upload_to_instagram=Mock(),
    upload_to_youtube=Mock(),
)

import main  # noqa: E402

# Restore the real modules for any later test files; main already holds
# its own references, which the tests below patch directly.
for _name, _module in _saved.items():
    if _module is None:
        sys.modules.pop(_name, None)
    else:
        sys.modules[_name] = _module


def make_lesson():
    return {
        "chapter": 1,
        "part": 2,
        "title": "مكتبة الحكمة المحترقة",
        "status": "pending",
    }


def make_content():
    return {
        "long_form_slides": [
            {
                "title": "القسم الأول",
                "content": " ".join(
                    f"في بغداد ازدهرت مكتبة عظيمة جمعت علماء العالم وترجمت كتب الحضارات في المرحلة {index}."
                    for index in range(8)
                ),
                "image_prompt": "ancient library hall at dawn",
                "search_query": "ancient library",
            }
        ],
        "arabic_highlight": "ملخص قصير",
        "short_form_highlight": "ملخص قصير",
        "arabic_title": "مكتبة الحكمة المحترقة",
        "arabic_description": "وصف الدرس",
        "arabic_tags": "تاريخ,قصص",
        "hashtags": "#تاريخ",
    }


class DryRunTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        output = Path(self.tmp.name) / "output"
        output.mkdir(parents=True)
        self.plan_file = Path(self.tmp.name) / "content_plan.json"
        plan = {"lessons": [make_lesson()]}
        self.plan_file.write_text(
            json.dumps(plan, ensure_ascii=False), encoding="utf-8"
        )
        self.plan_bytes_before = self.plan_file.read_bytes()

        def fake_tts(script, path, voice=None):
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_bytes(b"audio")
            return Path(path)

        def fake_scene(prompt, cache_dir):
            path = Path(cache_dir) / "scene.jpg"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"image")
            return path

        def fake_visuals(output_dir, video_type, **kwargs):
            path = Path(output_dir) / f"thumb_{video_type}.jpg"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"thumb")
            return path

        def fake_create_video(slides, audios, out, kind, **kwargs):
            Path(out).parent.mkdir(parents=True, exist_ok=True)
            Path(out).write_bytes(b"video")
            return Path(out)

        patches = {
            "OUTPUT_DIR": output,
            "CONTENT_OUTPUT_DIR": output / "content",
            "CONTENT_PLAN_FILE": self.plan_file,
            "text_to_speech": Mock(side_effect=fake_tts),
            "generate_scene_image": Mock(side_effect=fake_scene),
            "generate_visuals": Mock(side_effect=fake_visuals),
            "create_video": Mock(side_effect=fake_create_video),
            "get_pexels_video": Mock(return_value=None),
            "upload_to_youtube": Mock(return_value="yt-id"),
            "upload_to_facebook": Mock(return_value="fb-id"),
            "upload_to_instagram": Mock(return_value="ig-id"),
        }
        self.mocks = patches
        for name, value in patches.items():
            patcher = patch.object(main, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)


class TestDryRun(DryRunTestBase):
    def test_dry_run_produces_without_uploading_or_touching_plan(self):
        lesson = make_lesson()
        before = copy.deepcopy(lesson)
        save_state = Mock()

        result = main.produce_lesson_videos(
            lesson,
            lesson_content=make_content(),
            run_id="drytest",
            save_state=save_state,
            dry_run=True,
        )

        # Full production happened, including generated scenes.
        self.assertTrue(self.mocks["generate_scene_image"].called)
        self.assertEqual(self.mocks["create_video"].call_count, 2)
        long_call, short_call = self.mocks["create_video"].call_args_list
        # Intro title card, and no duplicated title caption at the bottom.
        self.assertEqual(long_call.kwargs["title_card"], "مكتبة الحكمة المحترقة")
        self.assertEqual(long_call.kwargs["captions"][0], "")
        # Short is multi-segment (30-45s), not one 10-second clip.
        short_slides, short_audios = short_call.args[0], short_call.args[1]
        self.assertGreaterEqual(len(short_slides), 2)
        self.assertEqual(len(short_slides), len(short_audios))
        self.assertEqual(len(short_slides), len(short_call.kwargs["captions"]))
        self.assertTrue(Path(result["long_video"]).is_file())
        self.assertTrue(Path(result["short_video"]).is_file())
        self.assertTrue(Path(result["long_thumbnail"]).is_file())
        self.assertTrue(Path(result["metadata_file"]).is_file())
        metadata = json.loads(
            Path(result["metadata_file"]).read_text(encoding="utf-8")
        )
        self.assertTrue(metadata["dry_run"])
        self.assertEqual(metadata["arabic_title"], "مكتبة الحكمة المحترقة")

        # Nothing uploaded, lesson unmarked, plan byte-identical.
        self.mocks["upload_to_youtube"].assert_not_called()
        self.mocks["upload_to_facebook"].assert_not_called()
        self.mocks["upload_to_instagram"].assert_not_called()
        save_state.assert_not_called()
        self.assertEqual(lesson, before)
        self.assertEqual(self.plan_file.read_bytes(), self.plan_bytes_before)

    def test_dry_run_production_failure_still_raises(self):
        self.mocks["create_video"].side_effect = RuntimeError("ffmpeg boom")
        with self.assertRaises(RuntimeError):
            main.produce_lesson_videos(
                make_lesson(),
                lesson_content=make_content(),
                run_id="dryfail",
                dry_run=True,
            )
        self.mocks["upload_to_youtube"].assert_not_called()

    def test_publish_run_still_uploads(self):
        lesson = make_lesson()
        with patch.object(main.time, "sleep", lambda *_: None):
            video_id = main.produce_lesson_videos(
                lesson,
                lesson_content=make_content(),
                run_id="pubtest",
                save_state=Mock(),
                dry_run=False,
            )
        self.assertEqual(video_id, "yt-id")
        self.assertEqual(self.mocks["upload_to_youtube"].call_count, 2)
        self.assertTrue(self.mocks["upload_to_facebook"].called)
        self.assertEqual(lesson["youtube_id"], "yt-id")


class TestDryRunFlag(unittest.TestCase):
    def test_env_flag_parsing(self):
        from src.config import env_flag

        with patch.dict("os.environ", {"DRY_RUN": "true"}):
            self.assertTrue(env_flag("DRY_RUN", default=False))
        with patch.dict("os.environ", {"DRY_RUN": "false"}):
            self.assertFalse(env_flag("DRY_RUN", default=False))
        with patch.dict("os.environ", {"DRY_RUN": ""}):
            self.assertFalse(env_flag("DRY_RUN", default=False))


if __name__ == "__main__":
    unittest.main()
