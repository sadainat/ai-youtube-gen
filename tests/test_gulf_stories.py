"""Gulf stories conversion: plan, fixed narrator, unified font."""
import json
import unittest
from pathlib import Path

from src.cinematic import (
    ARABIC_FONT_FAMILY,
    ARABIC_FONT_STATIC_FILENAME,
    arabic_font_family,
    build_ass_captions,
    lesson_content_prompt,
)

ROOT = Path(__file__).resolve().parent.parent

EXPECTED_TITLES = [
    "الطنطل الذي طرق الباب ثلاث مرات",
    "بو درياه وسرّ الغواص الذي عاد وحده",
    "السعلاة وبئر القرية المهجورة",
    "أم حمار وسكة الظلام",
    "كنز الوادي الذي لا يظهر إلا في الليالي المقمرة",
    "البيت الطيني الذي لم ينطفئ فانوسه",
    "الغريب الذي طلب الماء عند البئر",
    "سفينة اللؤلؤ التي تأخرت عن موسمها",
    "صوت الوادي في ليالي الشتاء",
    "حزاية الجدة الأخيرة",
]


class TestStoryPlan(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lessons = json.loads(
            (ROOT / "content_plan.json").read_text(encoding="utf-8")
        )["lessons"]

    def test_published_archive_preserved(self):
        complete = [l for l in self.lessons if l["status"] == "complete"]
        self.assertEqual(len(complete), 11)
        self.assertEqual(complete[-1]["youtube_id"], "GNH5FFqVqk0")
        self.assertTrue(all(l.get("youtube_id") for l in complete))

    def test_ten_stories_pending_in_order(self):
        pending = [l for l in self.lessons if l["status"] == "pending"]
        self.assertEqual([l["title"] for l in pending], EXPECTED_TITLES)
        for story in pending:
            self.assertEqual(story["kind"], "gulf_story")
            self.assertTrue(story["thumbnail_text"])
            self.assertTrue(story["hook"])
            self.assertTrue(story["story_brief"])
            self.assertFalse(story.get("youtube_id"))


class TestStoryPrompt(unittest.TestCase):
    def test_folklore_framing_and_hook(self):
        prompt = lesson_content_prompt(
            EXPECTED_TITLES[0], "لا تفتح الباب", "صبي وجدته")
        for needle in ("يُروى أن", "لا ادعاءات غيبية", "عبرة",
                       "بيوت طينية", "لا تفتح الباب", "600 و700",
                       "التراث الخليجي المتداول", "فصحى مبسطة",
                       "تجنّب اللهجة الكويتية"):
            self.assertIn(needle, prompt)


class TestFixedNarrator(unittest.TestCase):
    def test_general_gulf_narrator_slow_deep_no_random(self):
        generator = (ROOT / "src/generator.py").read_text(encoding="utf-8")
        main = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn('"ar-SA-HamedNeural"', generator)
        self.assertNotIn('"ar-KW-FahedNeural"', generator)
        self.assertIn('"-8%"', generator)
        self.assertIn('"-6Hz"', generator)
        self.assertIn("selected_voice_ar = NARRATOR_VOICE", main)
        self.assertNotIn("random.choice(ARABIC_VOICES)", main)


class TestUnifiedFont(unittest.TestCase):
    def test_static_font_family_matches_captions(self):
        self.assertEqual(
            arabic_font_family(Path("/x") / ARABIC_FONT_STATIC_FILENAME),
            ARABIC_FONT_FAMILY,
        )
        ass = build_ass_captions([("يُروى أن الطنطل طرق الباب", 5.0)])
        self.assertIn(f"Style: Default,{ARABIC_FONT_FAMILY},", ass)

    def test_static_instantiation_code_present(self):
        cinematic = (ROOT / "src/cinematic.py").read_text(encoding="utf-8")
        self.assertIn("instantiateVariableFont", cinematic)
        self.assertIn('"wght": 800', cinematic)
        self.assertIn("fonttools", (ROOT / "requirements.txt").read_text())


if __name__ == "__main__":
    unittest.main()
