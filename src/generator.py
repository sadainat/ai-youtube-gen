import asyncio
import json
import os
import re
import random
import shutil
import subprocess
import time
from io import BytesIO
from pathlib import Path

import arabic_reshaper
import edge_tts
import requests
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from bidi.algorithm import get_display
from gtts import gTTS
from moviepy.config import change_settings
from moviepy.editor import (
    AudioFileClip,
    CompositeAudioClip,
    CompositeVideoClip,
    ImageClip,
    VideoFileClip,
    concatenate_videoclips,
    vfx,
)
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, features
from pydub import AudioSegment

from src.cinematic import (
    arabic_font_family,
    build_ass_captions,
    cover_crop,
    ensure_arabic_font,
    finalize_video,
    lesson_content_prompt,
    resolve_music_path,
    title_card_layout,
    validate_lesson_content,
)
from src.config import PROJECT_ROOT, REQUIRE_REAL_VIDEO

ASSETS_PATH = PROJECT_ROOT / "assets"
FONT_FILE = ASSETS_PATH / "fonts" / "arial.ttf"
BACKGROUND_MUSIC_PATH = ASSETS_PATH / "music" / "bg_music.mp3"
YOUR_NAME = "SARD"
MODEL_NAME = os.getenv("GEMINI_MODEL", "gemini-3.6-flash").strip() or "gemini-3.6-flash"
FALLBACK_MODEL_NAMES = tuple(
    model_name.strip()
    for model_name in os.getenv(
        "GEMINI_FALLBACK_MODELS", "gemini-3.8-flash,gemini-3.5-flash"
    ).split(",")
    if model_name.strip()
)
# One fixed Gulf narrator for every story, so the channel is recognised
# by its voice. ar-SA-HamedNeural is a Gulf male edge-tts voice
# understood across the Gulf (already used successfully by this
# project before the Kuwaiti voice was briefly tried and rejected
# by the channel owner, who wants a general Gulf voice only);
# the workflow's legacy
# ARABIC_VOICE env is deliberately not honoured for narration, only an
# explicit STORY_NARRATOR_VOICE override changes the narrator.
NARRATOR_VOICE = (
    os.getenv("STORY_NARRATOR_VOICE", "").strip() or "ar-SA-HamedNeural"
)
ARABIC_VOICE = NARRATOR_VOICE
ARABIC_VOICES = [NARRATOR_VOICE]
# Storytelling delivery: slower and deeper than the old lesson pace
# (+5% / -3Hz), with natural pauses added between sentences.
NARRATOR_RATE = os.getenv("STORY_NARRATOR_RATE", "").strip() or "-8%"
NARRATOR_PITCH = os.getenv("STORY_NARRATOR_PITCH", "").strip() or "-6Hz"
ENGLISH_VOICES = [
    "en-US-GuyNeural",
    "en-US-JennyNeural",
    "en-GB-RyanNeural",
    "en-GB-SoniaNeural",
    "en-AU-WilliamNeural",
    "en-AU-NatashaNeural",
]
_GEMINI_CLIENT = None
_GEMINI_MAX_ATTEMPTS = 4
_GEMINI_RETRYABLE_STATUS_CODES = {500, 502, 503, 504}

if os.name == "posix" and Path("/usr/bin/convert").exists():
    change_settings({"IMAGEMAGICK_BINARY": "/usr/bin/convert"})


def _model():
    global _GEMINI_CLIENT
    if _GEMINI_CLIENT is not None:
        return _GEMINI_CLIENT

    api_key = (os.getenv("GOOGLE_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError("لم يتم ضبط GOOGLE_API_KEY. ضع مفتاح Gemini الحقيقي في الطرفية ثم أعد التشغيل.")
    if api_key in {"مفتاحك_الجديد", "your_api_key", "YOUR_API_KEY"} or not api_key.isascii():
        raise RuntimeError("قيمة GOOGLE_API_KEY غير صالحة. استبدل النص التجريبي بمفتاح Gemini حقيقي من Google AI Studio.")
    _GEMINI_CLIENT = genai.Client(api_key=api_key)
    return _GEMINI_CLIENT


def _generate_content(prompt, model_name):
    for attempt in range(1, _GEMINI_MAX_ATTEMPTS + 1):
        try:
            return _model().models.generate_content(
                model=model_name,
                contents=prompt,
                config=types.GenerateContentConfig(response_mime_type="application/json"),
            )
        except genai_errors.APIError as error:
            if error.code not in _GEMINI_RETRYABLE_STATUS_CODES or attempt == _GEMINI_MAX_ATTEMPTS:
                raise
            delay = min(30, 5 * (2 ** (attempt - 1)))
            print(
                f"⚠️ Gemini API returned HTTP {error.code}; "
                f"retrying in {delay}s (attempt {attempt + 1}/{_GEMINI_MAX_ATTEMPTS})."
            )
            time.sleep(delay)


def _extract_json(text):
    """Try multiple strategies to extract a valid JSON object or array from text."""
    text = (text or "").strip()

    # 1. Strip markdown code fences (```json ... ``` or ``` ... ```)
    if text.startswith("```"):
        text = text.split("\n", 1)[1].rsplit("```", 1)[0].strip()

    # 2. Try the cleaned text as-is
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # 3. Try to find the outermost JSON object/array by scanning for { or [
    for start_char, end_char in (("{", "}"), ("[", "]")):
        start = text.find(start_char)
        if start == -1:
            continue
        end = text.rfind(end_char)
        if end != -1 and end > start:
            candidate = text[start:end + 1]
            try:
                return json.loads(candidate)
            except json.JSONDecodeError:
                pass

    raise json.JSONDecodeError("No valid JSON found in response", text, 0)


def _generate_json(prompt):
    model_names = list(dict.fromkeys((MODEL_NAME, *FALLBACK_MODEL_NAMES)))
    last_error = None
    for index, model_name in enumerate(model_names):
        try:
            response = _generate_content(prompt, model_name)
        except genai_errors.APIError as error:
            if error.code not in _GEMINI_RETRYABLE_STATUS_CODES or index == len(model_names) - 1:
                raise
            print(
                f"⚠️ Gemini model {model_name} remained unavailable after "
                f"{_GEMINI_MAX_ATTEMPTS} attempts; switching to {model_names[index + 1]}."
            )
            continue

        try:
            return _extract_json(response.text)
        except json.JSONDecodeError as error:
            last_error = error
            if index < len(model_names) - 1:
                print(
                    f"⚠️ Gemini model {model_name} returned invalid JSON; "
                    f"switching to {model_names[index + 1]}."
                )

    raise ValueError("Gemini returned invalid JSON after all models were tried.") from last_error


CATEGORIES = [
    "قصص تاريخية وحضارات",
    "قصص إسلامية وأنبياء",
    "أسرار وغموض وحقائق مذهلة",
    "نصائح مالية وتطوير ذات",
    "حقائق عن دول وشعوب",
]


def generate_curriculum(previous_titles=None):
    history = ""
    if previous_titles:
        history = "العناوين السابقة:\n" + "\n".join(f"- {title}" for title in previous_titles)
    categories_str = "\n".join(f"- {c}" for c in CATEGORIES)
    prompt = f"""أنشئ منهجًا عربيًا من 20 حلقة لقناة يوتيوب عربية متنوعة تقدمها {YOUR_NAME}.
وزّع الحلقات بالتساوي بين هذه المحاور بالتناوب:
{categories_str}
اجعل العناوين مثيرة وجذابة وتشوّق المشاهد. تجنب هذه العناوين السابقة:
{history}
أعد كائن JSON صحيحًا فقط يحتوي على قائمة lessons. يجب أن تكون قيم chapter وpart رقمية، وأن يكون title عربيًا بالكامل، وأن تكون status مساوية للنص pending وأن تكون youtube_id مساوية للقيمة null."""
    curriculum = _generate_json(prompt)
    lessons = curriculum.get("lessons") if isinstance(curriculum, dict) else None
    if not isinstance(lessons, list) or not lessons:
        raise ValueError("Gemini returned an invalid curriculum.")
    for lesson in lessons:
        if not isinstance(lesson, dict) or not str(lesson.get("title", "")).strip():
            raise ValueError("Gemini returned a lesson without a title.")
        if lesson.get("status") != "pending" or lesson.get("youtube_id") is not None:
            raise ValueError("Gemini returned a lesson with invalid upload state.")
    return curriculum


def _validate_generated_content(content):
    """Strict structural validation (7-9 sections, 600-700 words target)."""
    return validate_lesson_content(content)


def generate_lesson_content(lesson_title, hook="", story_brief=""):
    return _validate_generated_content(
        _generate_json(lesson_content_prompt(lesson_title, hook, story_brief))
    )


def generate_story_content(story_title, hook="", story_brief=""):
    return generate_lesson_content(story_title, hook, story_brief)


def text_to_speech(text, output_path, voice=None):
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_mp3 = output_path.with_name(output_path.stem + "_temp.mp3")
    wav_path = output_path.with_suffix(".wav")
    clean_text = str(text).replace("#", "").replace("*", "").strip()
    selected_voice = voice or NARRATOR_VOICE
    # Natural storytelling pauses: a breath after sentence punctuation.
    clean_text = re.sub(r"([.!؟?؛])\s+", r"\1 … ", clean_text)
    try:
        asyncio.run(edge_tts.Communicate(clean_text, selected_voice, rate=NARRATOR_RATE, pitch=NARRATOR_PITCH).save(str(temporary_mp3)))
        AudioSegment.from_mp3(temporary_mp3).export(wav_path, format="wav", codec="pcm_s16le")
        return wav_path
    except Exception as error:
        print(f"Warning: Gulf neural voice unavailable, using Arabic fallback: {error}")
        gTTS(text=clean_text, lang="ar", slow=False).save(str(temporary_mp3))
        AudioSegment.from_mp3(temporary_mp3).export(wav_path, format="wav", codec="pcm_s16le")
        return wav_path
    finally:
        if temporary_mp3.exists():
            temporary_mp3.unlink()


def get_pexels_image(query, video_type):
    api_key = (os.getenv("PEXELS_API_KEY") or "").strip()
    if not api_key:
        return None
    try:
        response = requests.get(
            "https://api.pexels.com/v1/search",
            headers={"Authorization": api_key},
            params={
                "query": query,
                "per_page": 1,
                "orientation": "portrait" if video_type == "short" else "landscape",
            },
            timeout=15,
        )
        response.raise_for_status()
        photos = response.json().get("photos", [])
        if not photos:
            return None
        image_response = requests.get(photos[0]["src"]["large2x"], timeout=15)
        image_response.raise_for_status()
        return Image.open(BytesIO(image_response.content)).convert("RGBA")
    except (requests.RequestException, OSError, ValueError, KeyError) as error:
        print(f"Warning: Pexels image unavailable, using fallback: {error}")
        return None


def _is_valid_video(path):
    """Return whether ffprobe can find a video stream in ``path``."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return False
    try:
        result = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=codec_type",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0 and "video" in result.stdout.lower().split()


def get_archive_video(query, output_path):
    """Download a free Public Domain video from Internet Archive as fallback."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        response = requests.get(
            "https://archive.org/advancedsearch.php",
            params={
                "q": f"{query} mediatype:movies",
                "fl": "identifier",
                "rows": 5,
                "output": "json",
            },
            timeout=15,
        )
        response.raise_for_status()
        docs = response.json().get("response", {}).get("docs", [])
        for doc in docs:
            identifier = doc.get("identifier")
            if not identifier:
                continue
            meta = requests.get(f"https://archive.org/metadata/{identifier}", timeout=15)
            meta.raise_for_status()
            files = meta.json().get("files", [])
            mp4_files = [f for f in files if f.get("name", "").endswith(".mp4")]
            if not mp4_files:
                continue
            url = f"https://archive.org/download/{identifier}/{mp4_files[0]['name']}"
            video_response = requests.get(url, timeout=120, stream=True)
            video_response.raise_for_status()
            temporary_path = output_path.with_name(f".{output_path.name}.part")
            try:
                with open(temporary_path, "wb") as f:
                    for chunk in video_response.iter_content(chunk_size=1024 * 1024):
                        f.write(chunk)
                if not _is_valid_video(temporary_path):
                    continue
                temporary_path.replace(output_path)
                print(f"✅ Internet Archive video downloaded: {identifier}")
                return output_path
            finally:
                temporary_path.unlink(missing_ok=True)
    except (requests.RequestException, OSError, ValueError, KeyError) as error:
        print(f"Warning: Internet Archive video unavailable: {error}")
    return None


def get_pexels_video(query, video_type, output_path):
    """Download and validate a real MP4 clip from Pexels, with Internet Archive fallback."""
    api_key = (os.getenv("PEXELS_API_KEY") or "").strip()
    if not api_key:
        return None

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    orientation = "portrait" if video_type == "short" else "landscape"
    target_width = 1080 if video_type == "short" else 1920
    search_queries = []
    for search_query in (str(query).strip(), "history documentary"):
        if search_query and search_query not in search_queries:
            search_queries.append(search_query)

    last_error = None
    for search_query in search_queries:
        try:
            response = requests.get(
                "https://api.pexels.com/videos/search",
                headers={"Authorization": api_key},
                params={
                    "query": search_query,
                    "per_page": 10,
                    "orientation": orientation,
                },
                timeout=15,
            )
            response.raise_for_status()
            videos = response.json().get("videos", [])
            if not videos:
                continue
            random.shuffle(videos)
            video = videos[0]

            files = [
                file
                for file in video.get("video_files", [])
                if file.get("link")
                and file.get("file_type", "video/mp4") == "video/mp4"
            ]
            files.sort(key=lambda file: abs((file.get("width") or 0) - target_width))
            if not files:
                continue

            video_response = requests.get(files[0]["link"], timeout=120)
            video_response.raise_for_status()
            if not video_response.content:
                continue

            temporary_path = output_path.with_name(f".{output_path.name}.part")
            try:
                temporary_path.write_bytes(video_response.content)
                if not _is_valid_video(temporary_path):
                    continue
                temporary_path.replace(output_path)
                return output_path
            finally:
                temporary_path.unlink(missing_ok=True)
        except (requests.RequestException, OSError, ValueError, KeyError) as error:
            last_error = error

    if last_error:
        print(f"Warning: Pexels video unavailable: {last_error}")

    # Fallback to Internet Archive
    archive_query = search_queries[0] if search_queries else "technology"
    print(f"🔄 Trying Internet Archive for: {archive_query}")
    return get_archive_video(archive_query, output_path)


_ARABIC_FONT_PATH = None
_ARABIC_FONT_TRIED = False


def _arabic_font_path():
    """Resolve Cairo ExtraBold once (download+verify, cached, fallback)."""
    global _ARABIC_FONT_PATH, _ARABIC_FONT_TRIED
    if not _ARABIC_FONT_TRIED:
        _ARABIC_FONT_TRIED = True
        _ARABIC_FONT_PATH = ensure_arabic_font(
            cache_dir=PROJECT_ROOT / "output" / "font_cache"
        )
    return _ARABIC_FONT_PATH


def _font(size):
    font_path = _arabic_font_path()
    for candidate in (font_path, FONT_FILE):
        if candidate and Path(candidate).is_file():
            try:
                font = ImageFont.truetype(str(candidate), size)
            except OSError:
                continue
            # Cairo ships as a variable font; select ExtraBold explicitly.
            try:
                font.set_variation_by_name("ExtraBold")
            except Exception:
                pass
            return font
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


# Pillow builds with libraqm shape and reorder Arabic themselves; feeding
# them reshaped+bidi-reversed text double-reverses it (the reversed,
# disconnected thumbnail title). Only reshape when raqm is unavailable.
_HAS_RAQM = features.check("raqm")


def _rtl(text):
    """Display form for the current Pillow build (logical text if raqm)."""
    text = str(text)
    if _HAS_RAQM:
        return text
    return get_display(arabic_reshaper.reshape(text))


def _text_kwargs():
    return {"direction": "rtl", "language": "ar"} if _HAS_RAQM else {}


def _text_width(draw, text, font):
    box = draw.textbbox((0, 0), _rtl(text), font=font, **_text_kwargs())
    return box[2] - box[0]


def _draw_centered(draw, centre_x, y, text, font, **kwargs):
    draw.text(
        (centre_x, y), _rtl(text), font=font, anchor="ma",
        **_text_kwargs(), **kwargs,
    )


def _wrap(draw, text, font, max_width):
    """Wrap logical-order text; lines stay logical for _draw_centered."""
    lines, current = [], ""
    for word in str(text).split():
        candidate = f"{current} {word}".strip()
        if current and _text_width(draw, candidate, font) > max_width:
            lines.append(current)
            current = word
        else:
            current = candidate
    return lines + [current] if current else [""]


def _fit_title(draw, title, max_width, max_lines, start_size, min_size=54):
    """Largest font size whose wrapped title fits width and line count."""
    size = start_size
    while size > min_size:
        font = _font(size)
        lines = _wrap(draw, title, font, max_width)
        if len(lines) <= max_lines:
            return font, lines, size
        size -= 6
    font = _font(min_size)
    return font, _wrap(draw, title, font, max_width)[:max_lines], min_size


def enhance_thumbnail_background(image):
    """Lift dark scenes so thumbnails read at phone size."""
    gray = image.convert("L")
    histogram = gray.histogram()
    total = sum(histogram) or 1
    mean = sum(level * count for level, count in enumerate(histogram)) / total
    brightness = 1.45 if mean < 70 else 1.28 if mean < 105 else 1.12 if mean < 140 else 1.0
    enhanced = ImageEnhance.Brightness(image).enhance(brightness)
    enhanced = ImageEnhance.Contrast(enhanced).enhance(1.14)
    enhanced = ImageEnhance.Color(enhanced).enhance(1.10)
    return ImageEnhance.Sharpness(enhanced).enhance(1.15)


def render_title_card(background, title, width, height):
    """Centred, safe-area title card over a darkened scene.

    The title sits around 40% of the height inside a translucent panel
    with generous margins, well clear of the caption zone at the bottom,
    so it can never be cropped or overlap the burned-in subtitles.
    """
    image = cover_crop(background.convert("RGB"), width, height)
    image = ImageEnhance.Brightness(image).enhance(0.62)
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    font, lines, size = _fit_title(
        draw, title, width * 0.80, max_lines=3,
        start_size=112 if width >= height else 96,
    )
    left, top, right, bottom = title_card_layout(width, height, len(lines), size)
    pad_x, pad_y = int(width * 0.045), int(size * 0.55)
    draw.rounded_rectangle(
        (left - pad_x // 2, top - pad_y, right + pad_x // 2, bottom + pad_y // 2),
        radius=36, fill=(8, 6, 4, 165),
    )
    gold = (232, 184, 75, 255)
    rule_width = min(220, width // 6)
    draw.rectangle(
        ((width - rule_width) // 2, top - pad_y // 2,
         (width + rule_width) // 2, top - pad_y // 2 + 10),
        fill=gold,
    )
    line_height = int(size * 1.3)
    y = top + max(0, (bottom - top - line_height * len(lines)) // 2)
    for line in lines:
        _draw_centered(
            draw, width / 2, y, line, font, fill=(255, 255, 255, 255),
            stroke_width=3, stroke_fill=(0, 0, 0, 255),
        )
        y += line_height
    return Image.alpha_composite(image.convert("RGBA"), overlay).convert("RGB")


def _fallback_background(width, height, title):
    image = Image.new("RGBA", (width, height))
    pixels = image.load()
    seed = sum(ord(char) for char in title) % 80
    for y in range(height):
        ratio = y / max(height - 1, 1)
        color = (10 + int(18 * ratio), 34 + int(35 * ratio), 62 + int(70 * ratio), 255)
        for x in range(width):
            pixels[x, y] = color
    draw = ImageDraw.Draw(image)
    accent = (25 + seed, 145, 190, 150)
    for offset in range(-height, width, 150):
        draw.line((offset, height, offset + height, 0), fill=accent, width=5)
    for radius in range(80, min(width, height), 180):
        draw.ellipse((width - radius * 2 - 80, 90, width - 80, 90 + radius * 2), outline=(70, 210, 220, 80), width=4)
    draw.rectangle((int(width * 0.06), int(height * 0.1), int(width * 0.94), int(height * 0.9)), outline=(255, 255, 255, 35), width=3)
    return image


YOUTUBE_MAX_THUMBNAIL_BYTES = 1_900_000


def _save_thumbnail(image, path):
    """Save a readable JPEG small enough for YouTube's thumbnail limit."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    source = image.convert("RGB")
    for max_dimension in (1920, 1280, 960, 768):
        candidate = source.copy()
        candidate.thumbnail((max_dimension, max_dimension), Image.LANCZOS)
        for quality in (88, 78, 68, 58, 48, 40):
            candidate.save(
                path,
                format="JPEG",
                quality=quality,
                optimize=True,
                progressive=True,
            )
            if path.stat().st_size <= YOUTUBE_MAX_THUMBNAIL_BYTES:
                return path
    raise ValueError(f"Could not compress thumbnail below {YOUTUBE_MAX_THUMBNAIL_BYTES} bytes: {path}")


def generate_visuals(output_dir, video_type, slide_content=None, thumbnail_title=None,
                     slide_number=0, total_slides=0, background_path=None,
                     output_name=None):
    """Render a slide or a thumbnail.

    Thumbnails use a generated-scene background when provided and always
    carry a large Arabic title; the file name is unique per lesson/run so
    repair scripts can never upload another lesson's thumbnail.
    """
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    is_thumbnail = thumbnail_title is not None
    width, height = (1920, 1080) if video_type == "long" else (1080, 1920)
    title = thumbnail_title if is_thumbnail else (slide_content or {}).get("title", "")
    background = None
    if background_path and Path(background_path).is_file():
        try:
            background = Image.open(background_path).convert("RGBA")
        except OSError as error:
            print(f"Warning: generated scene background unreadable: {error}")
    if background is None:
        background = get_pexels_image(title, video_type) or _fallback_background(width, height, title)
    background = cover_crop(background, width, height)
    if is_thumbnail:
        # Brighten/contrast first (the chosen scene may still be moody),
        # then a gentler lower gradient so the scene stays visible.
        image = enhance_thumbnail_background(background.convert("RGB"))
        overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        overlay_draw = ImageDraw.Draw(overlay)
        gradient_top = int(height * 0.45)
        for y in range(gradient_top, height):
            alpha = int(175 * (y - gradient_top) / max(1, height - gradient_top))
            overlay_draw.line((0, y, width, y), fill=(0, 0, 0, alpha))
        image = Image.alpha_composite(image.convert("RGBA"), overlay).convert("RGB")
        draw = ImageDraw.Draw(image)
        title_font, lines, size = _fit_title(
            draw, title, width * 0.88, max_lines=3,
            start_size=118 if video_type == "long" else 104,
        )
        line_height = int(size * 1.28)
        y = height - 70 - line_height * len(lines)
        draw.rectangle((int(width * 0.06), y - 34, int(width * 0.06) + 180, y - 22),
                       fill=(232, 184, 75))
        for line in lines:
            _draw_centered(
                draw, width / 2, y, line, title_font, fill="white",
                stroke_width=4, stroke_fill=(0, 0, 0),
            )
            y += line_height
        suffix = f"_{output_name}" if output_name else f"_{int(time.time())}"
        return str(_save_thumbnail(image, output_dir / f"thumbnail_{video_type}{suffix}.jpg"))

    image = Image.alpha_composite(
        background.filter(ImageFilter.GaussianBlur(4)),
        Image.new("RGBA", (width, height), (0, 0, 0, 145)),
    ).convert("RGB")
    draw = ImageDraw.Draw(image)
    title_font = _font(80 if video_type == "long" else 90)
    content_font = _font(45 if video_type == "long" else 55)
    footer_font = _font(25 if video_type == "long" else 35)
    header_height = int(height * 0.2)
    draw.rectangle((0, 0, width, header_height), fill=(25, 40, 65))
    title_lines = _wrap(draw, title, title_font, width * 0.86)
    y = (header_height - len(title_lines) * 90) / 2
    for line in title_lines:
        _draw_centered(draw, width / 2, y, line, title_font, fill="white")
        y += 90
    y = header_height + 100
    for line in _wrap(draw, (slide_content or {}).get("content", ""), content_font, width * 0.84):
        _draw_centered(draw, width / 2, y, line, content_font, fill=(230, 230, 230))
        y += 60
    footer_height = int(height * 0.06)
    draw.rectangle((0, height - footer_height, width, height), fill=(25, 40, 65))
    draw.text((40, height - footer_height + 12), "SARD", font=footer_font, fill=(180, 180, 180))
    if total_slides:
        marker = f"الشريحة {slide_number} من {total_slides}"
        draw.text(
            (width - 40, height - footer_height + 12), _rtl(marker),
            font=footer_font, fill=(180, 180, 180), anchor="ra",
            **_text_kwargs(),
        )
    path = output_dir / f"slide_{slide_number:02d}.png"
    image.save(path)
    return str(path)


def _cover_clip(clip, width, height):
    """Scale a MoviePy clip to cover the frame, then centre-crop (no stretch)."""
    scale = max(width / clip.w, height / clip.h)
    resized = clip.resize(newsize=(round(clip.w * scale), round(clip.h * scale)))
    return resized.crop(x_center=resized.w / 2, y_center=resized.h / 2,
                        width=width, height=height)


def apply_edge_fades(clip, index, total, fade=0.4):
    """Fade only the internal edges of a clip sequence.

    The first clip gets no fade-in and the last no fade-out, so the
    video's first (and last) frame is a real lit scene instead of pure
    black. Facebook/Instagram use the first frame as the preview image
    when no custom cover is set, so a black first frame shows as a
    black poster before playback. Internal transitions keep their
    fades; a single-clip video gets no fades at all.
    """
    if index > 0:
        clip = clip.fadein(fade)
    if index < total - 1:
        clip = clip.fadeout(fade)
    return clip


def create_video(slide_paths, audio_paths, output_path, video_type,
                 captions=None, allow_images=False, background_music=True,
                 title_card=None):
    """Combine generated scenes (or stock clips) with narration.

    Images get a slow alternating zoom/pan, every clip is cover-cropped
    without aspect distortion, and a final ffmpeg pass burns large Arabic
    captions and ducks dramatic music under the voice.
    """
    if not slide_paths or len(slide_paths) != len(audio_paths):
        raise ValueError("Every slide must have exactly one audio clip.")

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    clips, sources, audio_clips, temp_images = [], [], [], []
    video = None
    durations = []
    try:
        width, height = (1920, 1080) if video_type == "long" else (1080, 1920)
        for index, (slide_path, audio_path) in enumerate(zip(slide_paths, audio_paths)):
            slide_path, audio_path = Path(slide_path), Path(audio_path)
            if not slide_path.is_file():
                raise FileNotFoundError(f"Slide media not found: {slide_path}")
            if not audio_path.is_file():
                raise FileNotFoundError(f"Narration audio not found: {audio_path}")
            audio = AudioFileClip(str(audio_path))
            audio_clips.append(audio)
            duration = audio.duration + 0.5
            if duration <= 0:
                raise ValueError(f"Narration audio is empty: {audio_path}")
            durations.append(duration)

            if slide_path.suffix.lower() in {".mp4", ".mov", ".webm", ".m4v"}:
                if not _is_valid_video(slide_path):
                    raise ValueError(f"Downloaded media is not a valid video: {slide_path}")
                source = VideoFileClip(str(slide_path)).without_audio()
                sources.append(source)
                clip = source.fx(vfx.loop, duration=duration) if source.duration < duration \
                    else source.subclip(0, duration)
                animated = _cover_clip(clip, width, height)
            else:
                if REQUIRE_REAL_VIDEO and not allow_images:
                    raise ValueError(
                        f"Image fallback is disabled for real-video mode: {slide_path}"
                    )
                with Image.open(slide_path) as scene:
                    if title_card and index == 0:
                        framed = render_title_card(
                            scene, title_card, width, height
                        )
                    else:
                        framed = cover_crop(scene.convert("RGB"), width, height)
                framed_path = output_path.parent / f".framed_{output_path.stem}_{index}.png"
                framed.save(framed_path)
                temp_images.append(framed_path)
                direction = 1 if index % 2 == 0 else -1
                zoom = 0.08 if index % 3 else 0.05
                base = (
                    ImageClip(str(framed_path))
                    .set_duration(duration)
                    .resize(lambda t, d=duration, z=zoom: 1.0 + z * t / d)
                )
                animated = CompositeVideoClip(
                    [base.set_position(
                        lambda t, d=duration, s=direction: (s * 18 * t / d - 9, "center")
                    )],
                    size=(width, height),
                ).set_duration(duration)
            clips.append(apply_edge_fades(
                animated.set_duration(duration).set_audio(audio),
                index, len(slide_paths),
            ))

        video = concatenate_videoclips(clips, method="compose")
        raw_path = output_path.with_name(f".{output_path.stem}.raw.mp4")
        video.write_videofile(
            str(raw_path), fps=24, codec="libx264", audio_codec="aac",
            audio_bitrate="192k", preset="medium", threads=4,
        )
        ass_path = None
        if captions:
            ass_path = output_path.with_suffix(".ass")
            sections = list(zip(captions, durations))
            ass_path.write_text(
                build_ass_captions(
                    sections, width=width, height=height,
                    font_name=arabic_font_family(_arabic_font_path()),
                ),
                encoding="utf-8",
            )
        music_path = None
        if background_music:
            music_path, synthesized = resolve_music_path(
                PROJECT_ROOT, sum(durations), output_path.parent
            )
            print(f"🎼 Dramatic music: {music_path} (synthesized={synthesized})")
        try:
            font_path = _arabic_font_path()
            finalize_video(
                raw_path, output_path, ass_path=ass_path,
                music_path=music_path,
                fonts_dir=font_path.parent if font_path else None,
            )
        finally:
            raw_path.unlink(missing_ok=True)
    finally:
        if video is not None:
            video.close()
        for clip in clips:
            clip.close()
        for source in sources:
            source.close()
        for audio in audio_clips:
            audio.close()
        for temp_image in temp_images:
            temp_image.unlink(missing_ok=True)
