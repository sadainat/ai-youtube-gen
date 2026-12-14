"""Cinematic generated-scene pipeline helpers.

This module is deliberately import-light: heavy dependencies (Pillow,
google-genai, requests) are imported inside the functions that need them so
the pure helpers (validation, captions, publish state) can be unit tested
without network access or API keys.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import struct
import subprocess
import wave
from pathlib import Path

# One fixed visual identity for every generated scene, so a whole lesson
# looks like a single film instead of unrelated stock clips.
SCENE_STYLE = (
    "Cinematic film still, warm golden light, dark carved wood, rich "
    "historical detail, dramatic chiaroscuro lighting, shallow depth of "
    "field, photorealistic, 16:9 widescreen composition, historically "
    "authentic pre-industrial setting, period-accurate clothing and "
    "architecture, no text, no letters, no readable calligraphy, no "
    "watermark, no logo, no industrial chimneys, no smokestacks, no "
    "factories, no modern objects, no modern clothing, no electricity, "
    "no vehicles, no fantasy, no wizard hats, no pointed hats, no magic, "
    "no anachronisms"
)

PUBLISH_ID_FIELDS = (
    "youtube_id",
    "youtube_short_id",
    "facebook_id",
    "facebook_short_id",
    "instagram_id",
)

# Platforms that must succeed for a lesson to count as complete. Instagram
# is optional (it needs extra credentials) but is still deduplicated.
REQUIRED_PUBLISH_FIELDS = (
    "youtube_id",
    "youtube_short_id",
    "facebook_id",
    "facebook_short_id",
)


def build_image_prompt(scene_prompt: str) -> str:
    """Combine a per-section scene description with the fixed style."""
    scene = " ".join(str(scene_prompt or "").split()).strip(" .")
    if not scene:
        raise ValueError("image_prompt must not be empty")
    return f"{scene}. {SCENE_STYLE}."


def _word_count(text) -> int:
    return len(str(text or "").split())


def validate_lesson_content(content):
    """Strictly validate Gemini lesson JSON before any production spend.

    A lesson is 7-9 sections whose Arabic narration totals roughly
    600-700 words (accepted window 520-820 to avoid burning retries on
    near misses), each section carrying its own English image prompt.
    """
    if not isinstance(content, dict):
        raise ValueError("Gemini returned non-object lesson content.")
    slides = content.get("long_form_slides")
    if not isinstance(slides, list) or not 7 <= len(slides) <= 9:
        raise ValueError(
            f"Gemini returned {len(slides) if isinstance(slides, list) else 0} "
            "sections; expected 7-9."
        )
    total_words = 0
    for index, slide in enumerate(slides, start=1):
        if not isinstance(slide, dict):
            raise ValueError(f"Section {index} is not an object.")
        title = str(slide.get("title", "")).strip()
        narration = str(slide.get("content", "")).strip()
        image_prompt = str(slide.get("image_prompt", "")).strip()
        if not title or len(title) > 90:
            raise ValueError(f"Section {index} has a missing or overlong title.")
        words = _word_count(narration)
        if not 45 <= words <= 140:
            raise ValueError(
                f"Section {index} narration is {words} words; expected 45-140."
            )
        if not 8 <= _word_count(image_prompt) <= 70:
            raise ValueError(
                f"Section {index} image_prompt must be an English scene "
                "description of 8-70 words."
            )
        total_words += words
    if not 520 <= total_words <= 820:
        raise ValueError(
            f"Lesson narration totals {total_words} words; expected roughly "
            "600-700 (accepted 520-820) for a 4-5 minute video."
        )
    if not str(content.get("short_form_highlight", "")).strip():
        raise ValueError("Gemini returned no short-form highlight.")
    return content


def lesson_content_prompt(lesson_title: str, hook: str = "", story_brief: str = "") -> str:
    """Prompt for a Gulf heritage story episode (حزاية/سوالف تراثية)."""
    hook_line = f"ابدأ الحكاية بهذا الخطاف أو بصياغة قريبة منه: {hook!r}\n" if hook else ""
    brief_line = f"ملخص الحكاية المعتمد: {story_brief}\n" if story_brief else ""
    return f"""اكتب حكاية تراثية خليجية كاملة وجذابة بعنوان: {lesson_title!r}.
{hook_line}{brief_line}أسلوب السرد: راوٍ حكواتي يشد المشاهد من أول 10 ثوانٍ بخطاف غامض، ثم تصاعد وتشويق في المنتصف، ثم نهاية فيها عبرة إنسانية واضحة. لغة عربية فصحى مبسطة بنكهة خليجية عامة يفهمها أهل الخليج كلهم، مناسبة لصوت راوٍ قصصي هادئ، مع وقفات طبيعية بين الجمل. تجنّب اللهجة الكويتية والمفردات المحلية الخاصة ببلد خليجي بعينه، مع بقاء أجواء التراث الخليجي العام وأسماء الشخصيات التراثية كما هي.
قواعد التراث: تُروى الحكاية بصيغة «يُروى أن…» و«كان أهل الحي يقولون…»، لا بوصفها حقيقة مؤكدة. لا ادعاءات غيبية، لا تعليمات سحرية أو طقوس، لا إثارة خوف رخيصة، ولا اختراع أسماء أشخاص حقيقيين أو تواريخ. إن وُجد تفسير طبيعي محتمل للظاهرة الغامضة فاذكره بذكاء دون قتل التشويق.
أعد JSON صحيحًا فقط يحتوي على:
- long_form_slides: من 7 إلى 9 أقسام، مجموع كلمات حقل content فيها بين 600 و700 كلمة عربية (فيديو من 4 إلى 5 دقائق)، ولكل قسم:
  - title: عنوان عربي قصير للقسم (أقل من 90 حرفًا)
  - content: نص الراوي العربي للقسم (من 70 إلى 95 كلمة)، يبدأ القسم الأول بالخطاف
  - image_prompt: وصف مشهد بصري بالإنجليزية من 15 إلى 40 كلمة يصف بدقة ما يحدث في هذا القسم تحديدًا (المكان والشخصيات والحركة والإضاءة)، في خليج ما قبل النفط: بيوت طينية، فوانيس، سفن شراعية، آبار، صحراء وبحر، ملابس وعمارة مطابقة للعصر، دون أي نص مكتوب داخل الصورة، ودون عناصر حديثة أو صناعية أو كهرباء أو مركبات أو خيال
  - search_query: كلمة أو كلمتان بالإنجليزية للبحث عن فيديو خلفية احتياطي
- short_form_highlight: نص تعليق عربي جذاب للفيديو القصير من 80 إلى 95 كلمة (نحو 35 ثانية نطقًا)، يبدأ بخطّاف قوي ويدفع لمشاهدة الحكاية كاملة دون حرق النهاية
- hashtags: من 5 إلى 7 وسوم عربية مفصولة بمسافات، منها وسوم قصص وتراث خليجي
- arabic_title: عنوان يوتيوب عربي قصصي جذاب بحد أقصى 90 حرفًا، صادق غير مضلل
- arabic_description: وصف عربي من 3 إلى 4 جمل يوضح صراحة أنها حكاية من التراث الخليجي المتداول تُروى للعبرة والمتعة وليست واقعة مؤكدة
- arabic_tags: من 8 إلى 10 كلمات مفتاحية عربية مفصولة بفواصل عن القصص والتراث الخليجي
- arabic_highlight: نفس نص الفيديو القصير (80 إلى 95 كلمة) بصياغة جذابة
لا تكتب أي شيء خارج JSON."""


# --------------------------------------------------------------------------
# Publish state: deduplication and atomic persistence
# --------------------------------------------------------------------------

def pending_publish_fields(lesson, required_only=False):
    """Return publish-id fields that are still missing for a lesson."""
    fields = REQUIRED_PUBLISH_FIELDS if required_only else PUBLISH_ID_FIELDS
    return [field for field in fields if not str(lesson.get(field) or "").strip()]


def is_lesson_complete(lesson, require_facebook=True):
    required = ["youtube_id", "youtube_short_id"]
    if require_facebook:
        required += ["facebook_id", "facebook_short_id"]
    return all(str(lesson.get(field) or "").strip() for field in required)


def atomic_write_json(path, data) -> Path:
    """Write JSON via a temp file + rename so a crash cannot corrupt it."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    temporary.replace(path)
    return path


def mark_published(lesson, field, value, save_state=None):
    """Record one platform id and persist immediately after the upload."""
    if field not in PUBLISH_ID_FIELDS:
        raise ValueError(f"Unknown publish field: {field}")
    if not str(value or "").strip():
        raise ValueError(f"Refusing to record empty publish id for {field}")
    lesson[field] = value
    if save_state is not None:
        save_state()
    return value


_SECRET_PATTERNS = (
    re.compile(r"(access_token=)[^&\s'\"]+", re.IGNORECASE),
    re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]+", re.IGNORECASE),
)


def redact_secrets(text, extra_secrets=()) -> str:
    """Strip tokens from error text before it reaches logs or artifacts."""
    cleaned = str(text)
    for pattern in _SECRET_PATTERNS:
        cleaned = pattern.sub(r"\1<redacted>", cleaned)
    for secret in extra_secrets:
        secret = str(secret or "").strip()
        if len(secret) >= 8:
            cleaned = cleaned.replace(secret, "<redacted>")
    return cleaned


# --------------------------------------------------------------------------
# Arabic font: Cairo ExtraBold (OFL), fetched at runtime with a pinned hash
# --------------------------------------------------------------------------
# The workflow file cannot be changed from here and snapshot pushes cannot
# carry binary files, so the font is downloaded by the code itself from the
# official google/fonts repository, verified against a pinned SHA-256, and
# cached under output/font_cache/. Any failure falls back to a local system
# Arabic font (or libass/Pillow defaults) instead of failing the run.
ARABIC_FONT_FAMILY = "Cairo ExtraBold"
ARABIC_FONT_FILENAME = "Cairo[slnt,wght].ttf"
ARABIC_FONT_URL = (
    "https://raw.githubusercontent.com/google/fonts/main/ofl/cairo/"
    "Cairo%5Bslnt%2Cwght%5D.ttf"
)
ARABIC_FONT_SHA256 = (
    "667c987182391c91f4e57a2f455b1794fb5e3ee6ca4ef3383e86bb690fa9c964"
)
_SYSTEM_FONT_PATTERNS = (
    "/usr/share/fonts/**/NotoSansArabic-Bold.ttf",
    "/usr/share/fonts/**/NotoSansArabic-ExtraBold.ttf",
    "/usr/share/fonts/**/NotoNaskhArabic-Bold.ttf",
    "/usr/share/fonts/**/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/**/LiberationSans-Bold.ttf",
)


def _font_sha256_ok(path):
    try:
        digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return False
    return digest == ARABIC_FONT_SHA256


def ensure_arabic_font(cache_dir=None, downloader=None):
    """Return a local Cairo font path, downloading+verifying if needed.

    Resolution order: ``ARABIC_FONT_PATH`` override, a bundled
    ``assets/fonts/`` copy, the verified cache, a fresh verified download,
    then any system Arabic font. Returns ``None`` only when nothing at all
    is available (callers then use platform defaults).
    """
    override = os.getenv("ARABIC_FONT_PATH", "").strip()
    if override and Path(override).is_file():
        return Path(override)
    project_root = Path(__file__).resolve().parent.parent
    bundled = project_root / "assets" / "fonts" / ARABIC_FONT_FILENAME
    if bundled.is_file() and _font_sha256_ok(bundled):
        return _static_extrabold(bundled)
    cache = Path(
        cache_dir
        or os.getenv("FONT_CACHE_DIR", "").strip()
        or project_root / "output" / "font_cache"
    )
    cached = cache / ARABIC_FONT_FILENAME
    if cached.is_file() and _font_sha256_ok(cached):
        return _static_extrabold(cached)
    try:
        if downloader is None:
            import urllib.request

            def downloader(url):
                request = urllib.request.Request(
                    url, headers={"User-Agent": "ai-youtube-gen/1.0"}
                )
                with urllib.request.urlopen(request, timeout=30) as response:
                    return response.read()

        data = downloader(ARABIC_FONT_URL)
        if hashlib.sha256(data).hexdigest() != ARABIC_FONT_SHA256:
            raise ValueError("downloaded Cairo font failed SHA-256 check")
        cache.mkdir(parents=True, exist_ok=True)
        temporary = cached.with_name(f".{cached.name}.tmp")
        temporary.write_bytes(data)
        temporary.replace(cached)
        print(f"🔤 Arabic font ready: {ARABIC_FONT_FAMILY} ({cached})")
        return _static_extrabold(cached)
    except Exception as error:  # never fail production over a font
        print(f"⚠️⚠️ CAIRO FONT UNAVAILABLE ({redact_secrets(error)}); "
              "captions/title/thumbnail will NOT use Cairo ExtraBold -- "
              "falling back to a system Arabic font.")
    import glob

    for pattern in _SYSTEM_FONT_PATTERNS:
        for candidate in sorted(glob.glob(pattern, recursive=True)):
            if Path(candidate).is_file():
                return Path(candidate)
    return None

ARABIC_FONT_STATIC_FILENAME = "CairoExtraBold.ttf"


def _static_extrabold(variable_path):
    """Instantiate a static Cairo ExtraBold TTF from the variable font.

    Run #156 downloaded the variable font fine, and Pillow rendered the
    title card/thumbnail in ExtraBold by selecting the named instance --
    but libass (burned captions) matches fonts by family name, and the
    variable font's family is plain "Cairo", so captions silently fell
    back to a different font/weight than the title. A static instance
    whose family is literally "Cairo ExtraBold" makes captions, title
    card and thumbnail use the identical font. Falls back to the
    variable file (with a loud log) if fontTools is unavailable.
    """
    variable_path = Path(variable_path)
    static_path = variable_path.with_name(ARABIC_FONT_STATIC_FILENAME)
    if static_path.is_file() and static_path.stat().st_size > 10000:
        return static_path
    try:
        from fontTools import ttLib
        from fontTools.varLib.instancer import instantiateVariableFont

        font = ttLib.TTFont(str(variable_path))
        instantiateVariableFont(font, {"wght": 800, "slnt": 0}, inplace=True)
        name = font["name"]
        for name_id, value in (
            (1, ARABIC_FONT_FAMILY), (2, "Regular"),
            (4, ARABIC_FONT_FAMILY), (6, "CairoExtraBold"),
            (16, ARABIC_FONT_FAMILY), (17, "Regular"),
        ):
            name.setName(value, name_id, 3, 1, 0x409)
            name.setName(value, name_id, 1, 0, 0)
        if "OS/2" in font:
            font["OS/2"].usWeightClass = 800
        temporary = static_path.with_name(f".{static_path.name}.tmp")
        font.save(str(temporary))
        temporary.replace(static_path)
        print(f"🔤 Static {ARABIC_FONT_FAMILY} ready: {static_path}")
        return static_path
    except Exception as error:
        print(f"⚠️⚠️ Could not build static Cairo ExtraBold "
              f"({redact_secrets(error)}); captions may differ from title font.")
        return variable_path


def arabic_font_family(font_path):
    """ASS family name matching the resolved font file."""
    if font_path and Path(font_path).name in (
            ARABIC_FONT_FILENAME, ARABIC_FONT_STATIC_FILENAME):
        return ARABIC_FONT_FAMILY
    if font_path and "NotoNaskh" in Path(font_path).name:
        return "Noto Naskh Arabic"
    if font_path and "NotoSansArabic" in Path(font_path).name:
        return "Noto Sans Arabic"
    return "Arial"


# --------------------------------------------------------------------------
# Short-form planning: a real 30-45 second vertical video
# --------------------------------------------------------------------------

# Arabic neural TTS at the configured rate speaks roughly this fast; the
# old highlight alone (~25 words) produced only a ~10 second short.
WORDS_PER_SECOND = 2.45
SHORT_TARGET_WORDS = 92   # ~37 seconds
SHORT_MIN_WORDS = 74      # ~30 seconds
SHORT_MAX_WORDS = 110     # ~45 seconds


def estimate_speech_seconds(text):
    return _word_count(text) / WORDS_PER_SECOND


def _sentences(text):
    return [
        part.strip()
        for part in re.split(r"(?<=[.!؟?؛])\s+", " ".join(str(text or "").split()))
        if part.strip()
    ]


def plan_short_segments(highlight, section_texts=()):
    """Build a 30-45s short script split into per-scene segments.

    Starts from the highlight (the hook); if it is shorter than ~30s of
    speech, whole sentences from the lesson sections are appended until
    the target length is reached, never exceeding ~45s. Segments are
    grouped to roughly 9-13 seconds each so several scenes can rotate
    under the narration instead of one static image.
    """
    sentences = _sentences(highlight)
    seen = {sentence for sentence in sentences}
    words = sum(_word_count(sentence) for sentence in sentences)
    if words < SHORT_MIN_WORDS:
        for section in section_texts or ():
            for sentence in _sentences(section):
                if sentence in seen:
                    continue
                sentence_words = _word_count(sentence)
                if words + sentence_words > SHORT_MAX_WORDS and words >= SHORT_MIN_WORDS:
                    continue
                sentences.append(sentence)
                seen.add(sentence)
                words += sentence_words
                if words >= SHORT_TARGET_WORDS:
                    break
            if words >= SHORT_TARGET_WORDS:
                break
    if not sentences:
        sentences = ["قصة تاريخية مذهلة تستحق المشاهدة."]
    segments, current = [], []
    for sentence in sentences:
        candidate = current + [sentence]
        if current and estimate_speech_seconds(" ".join(candidate)) > 13:
            segments.append(" ".join(current))
            current = [sentence]
        else:
            current = candidate
    if current:
        segments.append(" ".join(current))
    return segments


def pick_evenly_spaced(items, count):
    """Pick ``count`` items spread across ``items`` (repeating if needed)."""
    items = list(items or ())
    if not items or count <= 0:
        return []
    if count == 1:
        return [items[len(items) // 2]]
    picked = []
    for index in range(count):
        position = round(index * (len(items) - 1) / (count - 1))
        picked.append(items[position])
    return picked


# --------------------------------------------------------------------------
# Thumbnail scene choice + title-card geometry
# --------------------------------------------------------------------------

def image_brightness_stats(path):
    """Return (mean luminance, contrast stddev) of an image, 0-255."""
    from PIL import Image

    with Image.open(path) as image:
        gray = image.convert("L")
        gray.thumbnail((160, 160))
        histogram = gray.histogram()
    total = sum(histogram) or 1
    mean = sum(level * count for level, count in enumerate(histogram)) / total
    variance = (
        sum(count * (level - mean) ** 2 for level, count in enumerate(histogram))
        / total
    )
    return mean, math.sqrt(variance)


def thumbnail_scene_score(path):
    """Higher is better: bright (capped, not blown out) and contrasty."""
    mean, stddev = image_brightness_stats(path)
    return 0.65 * min(mean, 185.0) + 0.55 * stddev


def choose_thumbnail_scene(paths):
    """Pick the brightest/most contrasty scene instead of the first one.

    The intro scene is often the darkest frame of the lesson, which made
    near-black thumbnails; unreadable candidates are skipped.
    """
    best, best_score = None, None
    for path in paths or ():
        if not path or not Path(path).is_file():
            continue
        try:
            score = thumbnail_scene_score(path)
        except Exception:
            continue
        if best_score is None or score > best_score:
            best, best_score = path, score
    return best


def title_card_layout(width, height, line_count, font_size):
    """Safe centred title-card block, clear of the caption zone.

    Returns (left, top, right, bottom) for the text block: horizontally
    centred with >=8% side margins, vertically centred around 40% of the
    height, and never extending below 68% so burned-in captions at the
    bottom can never overlap it.
    """
    line_height = int(font_size * 1.3)
    block_height = max(line_height, line_count * line_height)
    centre_y = int(height * 0.40)
    top = max(int(height * 0.10), centre_y - block_height // 2)
    bottom = min(top + block_height, int(height * 0.68))
    top = max(int(height * 0.08), bottom - block_height)
    margin = int(width * 0.08)
    return margin, top, width - margin, bottom


# --------------------------------------------------------------------------
# Captions: large burned-in Arabic subtitles (ASS)
# --------------------------------------------------------------------------

CAPTION_FONT_SIZE = int(os.getenv("CAPTION_FONT_SIZE", "64") or 64)


def split_caption_chunks(text, max_words=9):
    """Split narration into short caption chunks (max two display lines)."""
    sentences = re.split(r"(?<=[.!؟?؛])\s+", " ".join(str(text or "").split()))
    chunks = []
    for sentence in sentences:
        words = sentence.split()
        while words:
            chunks.append(" ".join(words[:max_words]))
            words = words[max_words:]
    return [chunk for chunk in chunks if chunk.strip()]


def _ass_timestamp(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = seconds % 60
    return f"{hours}:{minutes:02d}:{secs:05.2f}"


def build_ass_captions(sections, width=1920, height=1080, font_size=None,
                       font_name=ARABIC_FONT_FAMILY):
    """Build ASS subtitles from [(narration_text, duration_seconds), ...].

    Timing inside a section is proportional to chunk length. The style is
    deliberately large and bold with a dark outline/box so it stays
    readable on a phone.
    """
    font_size = int(font_size or CAPTION_FONT_SIZE)
    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {width}\n"
        f"PlayResY: {height}\n"
        "WrapStyle: 0\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
        "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Default,{font_name},{font_size},&H00FFFFFF,&H000000FF,"
        "&H00000000,&HA0000000,-1,0,0,0,100,100,0,0,1,4,2,2,60,60,80,1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, "
        "MarginV, Effect, Text\n"
    )
    events = []
    cursor = 0.0
    for text, duration in sections:
        duration = max(0.5, float(duration))
        chunks = split_caption_chunks(text)
        if not chunks:
            cursor += duration
            continue
        weights = [max(1, len(chunk)) for chunk in chunks]
        total = sum(weights)
        chunk_start = cursor
        for chunk, weight in zip(chunks, weights):
            chunk_duration = duration * weight / total
            safe = chunk.replace("{", "(").replace("}", ")").replace("\n", " ")
            events.append(
                "Dialogue: 0,"
                f"{_ass_timestamp(chunk_start)},"
                f"{_ass_timestamp(chunk_start + chunk_duration)},"
                f"Default,,0,0,0,,{safe}"
            )
            chunk_start += chunk_duration
        cursor += duration
    return header + "\n".join(events) + "\n"


# --------------------------------------------------------------------------
# Dramatic background music (synthesized locally, no copyrighted audio)
# --------------------------------------------------------------------------

# D minor progression (Hz): Dm - Bb - F - A, low strings register.
_CHORDS = (
    (73.42, 110.00, 146.83, 174.61),
    (58.27, 87.31, 116.54, 146.83),
    (87.31, 130.81, 174.61, 220.00),
    (55.00, 82.41, 110.00, 138.59),
)


def synthesize_drama_music(output_path, duration_seconds, sample_rate=22050):
    """Render a slow, tense orchestral-style bed as a WAV file.

    Layered detuned sine partials per chord with slow attacks, a soft low
    pulse on each bar, and a gentle overall crescendo. Entirely
    synthesized, so it carries no third-party rights.
    """
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    # Render at most a 32-second loop; finalize_video loops it under the
    # narration, so synthesis stays fast even for a 5-minute lesson.
    duration = min(32.0, max(10.0, float(duration_seconds)))
    total_samples = int(duration * sample_rate)
    bar_seconds = 4.0
    frames = bytearray()
    for index in range(total_samples):
        t = index / sample_rate
        chord = _CHORDS[int(t // bar_seconds) % len(_CHORDS)]
        bar_phase = (t % bar_seconds) / bar_seconds
        attack = min(1.0, bar_phase * 4.0)
        release = min(1.0, (1.0 - bar_phase) * 4.0)
        envelope = attack * release
        crescendo = 0.55 + 0.45 * min(1.0, t / max(duration * 0.7, 1.0))
        fade = min(1.0, t / 3.0, max(0.0, (duration - t) / 4.0))
        sample = 0.0
        for freq in chord:
            sample += 0.16 * math.sin(2 * math.pi * freq * t)
            sample += 0.05 * math.sin(2 * math.pi * freq * 2.003 * t)
            sample += 0.02 * math.sin(2 * math.pi * freq * 3.01 * t)
        # Soft low drum pulse at the start of each bar.
        pulse_phase = t % bar_seconds
        if pulse_phase < 0.35:
            sample += 0.22 * math.sin(2 * math.pi * 55.0 * pulse_phase) * (
                1.0 - pulse_phase / 0.35
            )
        value = int(32767 * max(-0.9, min(0.9, sample * envelope * crescendo * fade)))
        frames += struct.pack("<h", value)
    with wave.open(str(output_path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(bytes(frames))
    return output_path


def resolve_music_path(project_root, duration_seconds, work_dir):
    """Return (music_path, is_synthesized) honouring MUSIC_PATH overrides."""
    configured = os.getenv("MUSIC_PATH", "").strip()
    candidates = []
    if configured:
        candidates.append(Path(configured))
    candidates.append(Path(project_root) / "assets" / "music" / "drama.mp3")
    candidates.append(Path(project_root) / "assets" / "music" / "bg_music.mp3")
    for candidate in candidates:
        if candidate.is_file():
            return candidate, False
    generated = Path(work_dir) / "drama_music.wav"
    if not (generated.is_file() and generated.stat().st_size > 0):
        synthesize_drama_music(generated, duration_seconds)
    return generated, True


def music_volume() -> float:
    try:
        return max(0.0, min(0.6, float(os.getenv("MUSIC_VOLUME", "0.12"))))
    except ValueError:
        return 0.12


def finalize_video(input_path, output_path, ass_path=None, music_path=None,
                   volume=None, fonts_dir=None):
    """Burn captions and duck dramatic music under the narration.

    One ffmpeg pass: ASS subtitles on the video, sidechain compression so
    the music dips while the narrator speaks, gentle fades at both ends.
    """
    input_path, output_path = Path(input_path), Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    volume = music_volume() if volume is None else float(volume)
    command = ["ffmpeg", "-y", "-v", "error", "-i", str(input_path)]
    filters = []
    if ass_path and Path(ass_path).is_file():
        escaped = str(ass_path).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
        subtitle_filter = f"subtitles='{escaped}'"
        # Point libass at the downloaded Cairo font so captions render in
        # Cairo ExtraBold even though it is not installed system-wide.
        if fonts_dir is None:
            font_path = ensure_arabic_font(
                cache_dir=Path(output_path).parent / "font_cache"
            )
            fonts_dir = font_path.parent if font_path else None
        if fonts_dir and Path(fonts_dir).is_dir():
            escaped_dir = (
                str(fonts_dir).replace("\\", "/")
                .replace(":", "\\:").replace("'", "\\'")
            )
            subtitle_filter += f":fontsdir='{escaped_dir}'"
        filters.append(f"[0:v]{subtitle_filter}[vout]")
        video_map = "[vout]"
    else:
        video_map = "0:v"
    if music_path and Path(music_path).is_file() and volume > 0:
        command += ["-stream_loop", "-1", "-i", str(music_path)]
        filters.append(
            "[0:a]asplit=2[voice][voicekey];"
            f"[1:a]volume={volume:.3f},afade=t=in:st=0:d=3[music];"
            "[music][voicekey]sidechaincompress="
            "threshold=0.02:ratio=8:attack=80:release=600[ducked];"
            "[voice][ducked]amix=inputs=2:duration=first:dropout_transition=0,"
            "loudnorm=I=-16:TP=-1.5:LRA=11[aout]"
        )
        audio_map = "[aout]"
    else:
        audio_map = "0:a"
    if filters:
        command += ["-filter_complex", ";".join(filters)]
    command += [
        "-map", video_map, "-map", audio_map,
        "-c:v", "libx264", "-preset", "medium", "-crf", "20",
        "-c:a", "aac", "-b:a", "192k", "-shortest", str(output_path),
    ]
    result = subprocess.run(command, capture_output=True, text=True, timeout=1800)
    if result.returncode != 0:
        raise RuntimeError(
            "ffmpeg finalize failed: " + redact_secrets(result.stderr[-800:])
        )
    return output_path


# --------------------------------------------------------------------------
# Generated scene images (Cloudflare free / Gemini paid) with hash cache
# --------------------------------------------------------------------------

def scene_cache_path(cache_dir, prompt, model_name):
    digest = hashlib.sha256(f"{model_name}\n{prompt}".encode("utf-8")).hexdigest()
    return Path(cache_dir) / f"scene_{digest[:24]}.png"


def _extract_image_bytes(response):
    """Pull image bytes out of the several shapes the SDK may return."""
    output_image = getattr(response, "output_image", None)
    data = getattr(output_image, "data", None)
    if data:
        import base64

        return base64.b64decode(data) if isinstance(data, str) else bytes(data)
    candidates = getattr(response, "candidates", None) or []
    for candidate in candidates:
        parts = getattr(getattr(candidate, "content", None), "parts", None) or []
        for part in parts:
            inline = getattr(part, "inline_data", None)
            data = getattr(inline, "data", None)
            if data:
                import base64

                return base64.b64decode(data) if isinstance(data, str) else bytes(data)
            as_image = getattr(part, "as_image", None)
            if callable(as_image):
                try:
                    image = as_image()
                except Exception:
                    continue
                buffer = getattr(image, "_image_bytes", None)
                if buffer:
                    return bytes(buffer)
    return None


DEFAULT_CLOUDFLARE_IMAGE_MODEL = "@cf/black-forest-labs/flux-1-schnell"
DEFAULT_GEMINI_IMAGE_MODEL = "gemini-nano-banana-2.1"
IMAGE_PROVIDERS = ("cloudflare", "gemini", "pexels")


def cloudflare_credentials():
    return (
        os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip(),
        os.getenv("CLOUDFLARE_API_TOKEN", "").strip(),
    )


def resolve_image_provider(provider=None):
    """Resolve IMAGE_PROVIDER, defaulting to free Cloudflare when configured.

    Gemini (paid) is only ever used when explicitly selected; it is never
    an automatic fallback, so a Cloudflare failure cannot create charges.
    """
    selected = str(
        provider if provider is not None else os.getenv("IMAGE_PROVIDER", "")
    ).strip().lower()
    if selected:
        if selected not in IMAGE_PROVIDERS:
            raise ValueError(
                f"IMAGE_PROVIDER must be one of {IMAGE_PROVIDERS}, "
                f"got {selected!r}."
            )
        return selected
    account_id, api_token = cloudflare_credentials()
    return "cloudflare" if account_id and api_token else "pexels"


def _save_scene_bytes(cache_path, image_bytes, provider_label):
    temporary = cache_path.with_name(f".{cache_path.name}.tmp")
    temporary.write_bytes(image_bytes)
    temporary.replace(cache_path)
    print(f"🖼️ Generated cinematic scene ({provider_label}): {cache_path.name}")
    return cache_path


def _cloudflare_image_bytes(prompt, http_post=None):
    """Call Cloudflare Workers AI REST API for one FLUX.1 [schnell] image.

    Documented surface (developers.cloudflare.com/workers-ai/models/
    flux-1-schnell): POST /client/v4/accounts/{account_id}/ai/run/{model}
    with a Bearer token and JSON {"prompt": ..., "steps": ...}; the image
    comes back base64-encoded (result.image in the REST envelope). The
    token travels only in the Authorization header and is redacted from
    every error message.
    """
    account_id, api_token = cloudflare_credentials()
    if not account_id or not api_token:
        raise RuntimeError(
            "CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN are required "
            "for IMAGE_PROVIDER=cloudflare."
        )
    model_name = (
        os.getenv("CLOUDFLARE_IMAGE_MODEL", DEFAULT_CLOUDFLARE_IMAGE_MODEL)
        .strip()
        or DEFAULT_CLOUDFLARE_IMAGE_MODEL
    )
    try:
        steps = int(os.getenv("CLOUDFLARE_IMAGE_STEPS", "4") or 4)
    except ValueError:
        steps = 4
    steps = max(1, min(8, steps))  # documented maximum for flux-1-schnell
    url = (
        "https://api.cloudflare.com/client/v4/accounts/"
        f"{account_id}/ai/run/{model_name}"
    )
    if http_post is None:
        import requests

        http_post = requests.post
    try:
        response = http_post(
            url,
            headers={
                "Authorization": f"Bearer {api_token}",
                "Content-Type": "application/json",
            },
            json={"prompt": prompt[:2048], "steps": steps},
            timeout=120,
        )
    except Exception as error:
        raise RuntimeError(
            "Cloudflare Workers AI request failed: "
            + redact_secrets(error, extra_secrets=[api_token])
        ) from error
    status = int(getattr(response, "status_code", 0) or 0)
    if status != 200:
        detail = redact_secrets(
            getattr(response, "text", "") or "", extra_secrets=[api_token]
        )[:500]
        raise RuntimeError(
            f"Cloudflare Workers AI returned HTTP {status}: {detail}"
        )
    content_type = ""
    headers = getattr(response, "headers", None) or {}
    try:
        content_type = str(headers.get("Content-Type", "")).lower()
    except AttributeError:
        content_type = ""
    if content_type.startswith("image/") and getattr(response, "content", None):
        return bytes(response.content)
    try:
        payload = response.json()
    except Exception as error:
        raise RuntimeError(
            "Cloudflare Workers AI returned a non-JSON response."
        ) from error
    result = payload.get("result") if isinstance(payload, dict) else None
    encoded = None
    if isinstance(result, dict):
        encoded = result.get("image")
    if not encoded and isinstance(payload, dict):
        encoded = payload.get("image")
    if not encoded:
        detail = redact_secrets(payload, extra_secrets=[api_token])[:500]
        raise RuntimeError(
            f"Cloudflare Workers AI returned no image: {detail}"
        )
    import base64

    try:
        return base64.b64decode(encoded, validate=True)
    except Exception as error:
        raise RuntimeError(
            "Cloudflare Workers AI returned invalid base64 image data."
        ) from error


def generate_scene_image(scene_prompt, cache_dir, client=None, model_name=None,
                         provider=None, http_post=None):
    """Generate one cinematic scene image, cached by prompt hash.

    Provider selection: IMAGE_PROVIDER=cloudflare|gemini|pexels. Default
    is Cloudflare Workers AI (free daily allowance) when its credentials
    are configured, otherwise Pexels stock footage. Gemini is paid and is
    used only when explicitly selected -- a Cloudflare failure raises so
    the caller falls back to Pexels (logged), never to paid Gemini.
    Raises on failure; the caller decides whether to fall back to stock
    footage or abort (REQUIRE_GENERATED_SCENES).
    """
    # Backwards compatibility: an explicit client/model means Gemini.
    if provider is None and (client is not None or model_name):
        provider = "gemini"
    provider = resolve_image_provider(provider)
    if provider == "pexels":
        raise RuntimeError(
            "IMAGE_PROVIDER=pexels (or Cloudflare credentials are not "
            "configured); using Pexels stock footage instead of a "
            "generated scene."
        )
    if provider == "cloudflare":
        model_name = (
            os.getenv("CLOUDFLARE_IMAGE_MODEL", DEFAULT_CLOUDFLARE_IMAGE_MODEL)
            .strip()
            or DEFAULT_CLOUDFLARE_IMAGE_MODEL
        )
    else:
        model_name = (
            model_name
            or os.getenv("GEMINI_IMAGE_MODEL", DEFAULT_GEMINI_IMAGE_MODEL).strip()
            or DEFAULT_GEMINI_IMAGE_MODEL
        )
    prompt = build_image_prompt(scene_prompt)
    cache_path = scene_cache_path(cache_dir, prompt, f"{provider}:{model_name}")
    if cache_path.is_file() and cache_path.stat().st_size > 0:
        print(f"🖼️ Reusing cached generated scene: {cache_path.name}")
        return cache_path
    cache_path.parent.mkdir(parents=True, exist_ok=True)

    if provider == "cloudflare":
        return _save_scene_bytes(
            cache_path,
            _cloudflare_image_bytes(prompt, http_post=http_post),
            "cloudflare",
        )

    if client is None:
        from google import genai

        api_key = (
            os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY") or ""
        ).strip()
        if not api_key:
            raise RuntimeError(
                "GOOGLE_API_KEY/GEMINI_API_KEY is required for generated scenes."
            )
        client = genai.Client(api_key=api_key)

    image_bytes = None
    errors = []
    # Preferred: Interactions API (current documented surface).
    interactions = getattr(client, "interactions", None)
    if interactions is not None:
        try:
            response = interactions.create(
                model=model_name,
                input=prompt,
                response_format={
                    "type": "image",
                    "aspect_ratio": "16:9",
                    "image_size": "2K",
                },
            )
            image_bytes = _extract_image_bytes(response)
        except Exception as error:  # fall through to generate_content
            errors.append(f"interactions: {redact_secrets(error)}")
    if not image_bytes:
        try:
            from google.genai import types

            response = client.models.generate_content(
                model=model_name,
                contents=[prompt],
                config=types.GenerateContentConfig(
                    response_modalities=["IMAGE"],
                    image_config=types.ImageConfig(aspect_ratio="16:9"),
                ),
            )
            image_bytes = _extract_image_bytes(response)
        except Exception as error:
            errors.append(f"generate_content: {redact_secrets(error)}")
    if not image_bytes:
        raise RuntimeError(
            "Gemini image generation returned no image"
            + (f" ({'; '.join(errors)})" if errors else "")
        )
    return _save_scene_bytes(cache_path, image_bytes, "gemini")


def cover_crop(image, width, height):
    """Resize-and-centre-crop a PIL image to exactly width x height."""
    scale = max(width / image.width, height / image.height)
    resized = image.resize(
        (max(width, round(image.width * scale)),
         max(height, round(image.height * scale)))
    )
    left = (resized.width - width) // 2
    top = (resized.height - height) // 2
    return resized.crop((left, top, left + width, top + height))
