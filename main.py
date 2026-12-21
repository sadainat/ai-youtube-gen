import datetime
import json
import os
import random
import shutil
import sys
import time
import traceback
from pathlib import Path

from src.cinematic import (
    atomic_write_json,
    choose_thumbnail_scene,
    estimate_speech_seconds,
    generate_scene_image,
    is_lesson_complete,
    mark_published,
    pending_publish_fields,
    pick_evenly_spaced,
    plan_short_segments,
    redact_secrets,
    resolve_image_provider,
)
from src.config import (
    DRY_RUN,
    GENERATED_SCENES,
    PROJECT_ROOT,
    REQUIRE_FACEBOOK_UPLOAD,
    REQUIRE_GENERATED_SCENES,
    REQUIRE_REAL_VIDEO,
)
from src.generator import (
    generate_curriculum,
    generate_lesson_content,
    text_to_speech,
    generate_visuals,
    get_pexels_video,
    create_video,
    YOUR_NAME,
    NARRATOR_VOICE,
)
from src.uploader import (
    facebook_upload_configured,
    upload_to_facebook,
    upload_to_instagram,
    upload_to_youtube,
)

CONTENT_PLAN_FILE = PROJECT_ROOT / "content_plan.json"
OUTPUT_DIR = PROJECT_ROOT / "output"
CONTENT_OUTPUT_DIR = OUTPUT_DIR / "content"
LESSONS_PER_RUN = 1


def validate_runtime():
    """Fail early when required tools or real-video credentials are missing."""
    missing = []
    if not os.getenv("GOOGLE_API_KEY", "").strip():
        missing.append("GOOGLE_API_KEY")
    if REQUIRE_REAL_VIDEO and not GENERATED_SCENES and not os.getenv("PEXELS_API_KEY", "").strip():
        missing.append("PEXELS_API_KEY (مطلوب للفيديو الحقيقي)")
    if GENERATED_SCENES and not os.getenv("PEXELS_API_KEY", "").strip():
        print("ℹ️ PEXELS_API_KEY غير مضبوط: لا يوجد رجوع احتياطي لمقاطع حقيقية عند فشل توليد المشاهد.")
    if GENERATED_SCENES:
        try:
            provider = resolve_image_provider()
        except ValueError as error:
            missing.append(str(error))
        else:
            print(f"🖼️ Image provider: {provider}")
            if provider == "cloudflare" and not (
                os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
                and os.getenv("CLOUDFLARE_API_TOKEN", "").strip()
            ):
                print("⚠️ IMAGE_PROVIDER=cloudflare لكن CLOUDFLARE_ACCOUNT_ID/CLOUDFLARE_API_TOKEN غير مضبوطين: سيرجع كل مشهد إلى Pexels.")
    if not shutil.which("ffmpeg"):
        missing.append("ffmpeg")
    if REQUIRE_REAL_VIDEO and not shutil.which("ffprobe"):
        missing.append("ffprobe (مطلوب للتحقق من الفيديو الحقيقي)")
    if DRY_RUN:
        print("🧪 DRY_RUN مفعّل: تشغيل تجريبي دون نشر — لن يُرفع شيء إلى "
              "YouTube/Facebook/Instagram ولن يتغيّر content_plan.json.")
    elif REQUIRE_FACEBOOK_UPLOAD and not facebook_upload_configured():
        missing.append("FACEBOOK_PAGE_ID وFACEBOOK_PAGE_ACCESS_TOKEN")
    if missing:
        raise RuntimeError("متطلبات التشغيل غير مكتملة: " + ", ".join(missing))
def upload_facebook_or_raise(video_path, title, description, thumbnail_path=None):
    """Publish to Facebook; a required failure must fail the run loudly."""
    facebook_id = upload_to_facebook(
        video_path, title, description, thumbnail_path=thumbnail_path
    )
    if not facebook_id:
        raise RuntimeError("Facebook upload returned no video ID.")
    return facebook_id





def get_content_plan():
    if not CONTENT_PLAN_FILE.exists():
        if DRY_RUN:
            raise RuntimeError(
                "DRY_RUN: content_plan.json غير موجود، ولن يُنشأ في وضع التجربة."
            )
        print("📄 content_plan.json not found. Generating new plan...")
        new_plan = generate_curriculum()
        atomic_write_json(CONTENT_PLAN_FILE, new_plan)
        print(f"✅ New curriculum saved to {CONTENT_PLAN_FILE}")
        return new_plan
    try:
        with open(CONTENT_PLAN_FILE, 'r', encoding='utf-8') as f:
            plan = json.load(f)
        if not plan.get("lessons") or not isinstance(plan["lessons"], list):
            raise ValueError("Invalid or empty lesson plan detected.")
        return plan
    except Exception as error:
        # Never silently regenerate: that would erase publish ids and
        # republish old lessons. Back the corrupt file up and stop.
        if DRY_RUN:
            raise RuntimeError(
                f"content_plan.json is corrupt ({redact_secrets(error)}); "
                "DRY_RUN leaves it untouched -- restore it before rerunning."
            ) from error
        backup = CONTENT_PLAN_FILE.with_name(
            f"content_plan.corrupt-{datetime.datetime.now().strftime('%Y%m%d%H%M%S')}.json"
        )
        CONTENT_PLAN_FILE.replace(backup)
        raise RuntimeError(
            f"content_plan.json is corrupt ({redact_secrets(error)}). "
            f"Backed up to {backup}; restore it before rerunning so "
            "published lessons are not duplicated."
        ) from error


def update_content_plan(plan):
    atomic_write_json(CONTENT_PLAN_FILE, plan)


def save_lesson_content(lesson, lesson_content):
    CONTENT_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    content_file = CONTENT_OUTPUT_DIR / f"lesson_{lesson['chapter']}_{lesson['part']}.json"
    content_file.write_text(
        json.dumps(
            {
                "chapter": lesson["chapter"],
                "part": lesson["part"],
                "title": lesson["title"],
                "content": lesson_content,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"📝 Arabic lesson content saved to: {content_file}")
    return content_file



def produce_lesson_videos(lesson, lesson_content=None, run_id=None,
                          save_state=None, dry_run=None):
    """Produce one lesson and publish it, deduplicating every platform.

    ``save_state`` is called immediately after each successful upload so a
    later failure can never lose a published id and cause a duplicate.
    With ``dry_run`` the full lesson is produced (real generated scenes,
    long + short video, thumbnails, metadata) but nothing is uploaded,
    the lesson is not marked published, and ``save_state`` is never
    called; the produced file paths are printed and returned as a dict.
    Production failures still raise, exactly as in a publishing run.
    """
    if dry_run is None:
        dry_run = DRY_RUN
    print(f"\n▶️ Starting production for Lesson: '{lesson['title']}'")
    if dry_run:
        print("🧪 DRY RUN: تجربة دون نشر — إنتاج كامل، بلا أي رفع، "
              "وبلا تعديل على content_plan.json.")
    if not dry_run and is_lesson_complete(
            lesson, require_facebook=REQUIRE_FACEBOOK_UPLOAD) \
            and lesson.get("instagram_id"):
        print("ℹ️ Lesson already published everywhere; skipping production.")
        return lesson["youtube_id"]
    unique_id = run_id or f"{datetime.datetime.now().strftime('%Y%m%d')}_{lesson['chapter']}_{lesson['part']}"

    if lesson_content is None:
        print("\n--- Creating Arabic Lesson Content ---")
        lesson_content = generate_lesson_content(
            lesson['title'], lesson.get('hook', ''), lesson.get('story_brief', '')
        )
    else:
        print("\n--- Using prepared Arabic Story Content ---")
    save_lesson_content(lesson, lesson_content)

    # Fixed Gulf narrator for every story (no random voice per video).
    selected_voice_ar = NARRATOR_VOICE
    print(f"🎙️ Narrator voice (fixed): {selected_voice_ar}")

    print("\n--- Producing Long-Form Video (Arabic) ---")
    intro_slide = {
        "title": lesson['title'], "content": "",
        "search_query": lesson['title'],
        "image_prompt": (
            "grand cinematic establishing scene in an old Gulf coastal town, introducing the folk tale of "
            f"{lesson['title']}, ancient architecture and warm dawn light"
        ),
    }
    outro_slide = {
        "title": "شكرًا على المشاهدة!",
        "content": "اشترك في القناة واضغط زر الإعجاب!",
        "search_query": "subscribe channel",
        "image_prompt": (
            "peaceful cinematic sunrise over an old Gulf harbour and mud-brick houses, "
            "golden light through tall arched windows, hopeful mood"
        ),
    }
    all_slides = [intro_slide] + lesson_content['long_form_slides'] + [outro_slide]
    slide_scripts_ar = [
        lesson['title'],
        *[s['content'] for s in lesson_content['long_form_slides']],
        "شكرًا على المشاهدة. اشترك في القناة واضغط زر الإعجاب لمزيد من المحتوى."
    ]
    slide_audio_paths_ar = []
    for i, script in enumerate(slide_scripts_ar):
        audio_path = OUTPUT_DIR / f"audio_slide_{i+1}_{unique_id}_ar.mp3"
        slide_audio_paths_ar.append(
            text_to_speech(script, audio_path, voice=selected_voice_ar)
        )
    print(f"🎧 Total slide audios (AR): {len(slide_audio_paths_ar)}")

    slide_dir = OUTPUT_DIR / f"slides_long_{unique_id}"
    scene_cache_dir = OUTPUT_DIR / "scene_cache"
    slide_paths = []
    scene_images = []
    for i, slide in enumerate(all_slides):
        generated_scene = None
        if GENERATED_SCENES:
            try:
                generated_scene = generate_scene_image(
                    slide.get("image_prompt")
                    or f"cinematic historical scene about {slide.get('title', lesson['title'])}",
                    scene_cache_dir,
                )
            except Exception as error:
                message = redact_secrets(error)
                if REQUIRE_GENERATED_SCENES:
                    raise RuntimeError(
                        f"Generated scene failed for section {i + 1} and "
                        f"REQUIRE_GENERATED_SCENES=true: {message}"
                    ) from error
                # Fallback is Pexels stock footage only -- never paid
                # Gemini -- so a free-provider failure cannot bill us.
                print(
                    f"⚠️ Generated scene failed for section {i + 1} "
                    f"({message}); falling back to Pexels stock footage."
                )
        if generated_scene:
            slide_paths.append(generated_scene)
            scene_images.append(generated_scene)
            continue
        fallback_path = None
        if not REQUIRE_REAL_VIDEO:
            fallback_path = generate_visuals(
                output_dir=slide_dir, video_type="long", slide_content=slide,
                slide_number=i + 1, total_slides=len(all_slides),
            )
        video_path = OUTPUT_DIR / "media" / f"long_{unique_id}_{i + 1}.mp4"
        real_video_path = get_pexels_video(
            slide.get("search_query") or slide.get("title", lesson["title"]),
            "long", video_path,
        )
        if real_video_path:
            slide_paths.append(real_video_path)
        elif REQUIRE_REAL_VIDEO:
            raise RuntimeError(
                f"لم يتم العثور على مقطع فيديو حقيقي للشريحة {i + 1}: {slide.get('title', '')}"
            )
        else:
            slide_paths.append(fallback_path)

    long_video_path = OUTPUT_DIR / f"long_video_{unique_id}.mp4"
    print(f"🎥 Creating long video at: {long_video_path}")
    # The intro shows a centred title card, so its caption slot stays
    # empty: the title is never duplicated at the bottom over subtitles.
    long_captions = ["", *slide_scripts_ar[1:]]
    create_video(
        slide_paths, slide_audio_paths_ar, long_video_path, 'long',
        captions=long_captions, allow_images=True,
        title_card=lesson['title'],
    )
    thumbnail_scene = choose_thumbnail_scene(scene_images)
    long_thumb_path = generate_visuals(
        output_dir=OUTPUT_DIR, video_type='long',
        thumbnail_title=lesson.get('thumbnail_text') or lesson['title'],
        background_path=thumbnail_scene,
        output_name=unique_id,
    )

    print("\n--- Producing Short Video ---")
    # 30-45 second short: hook highlight plus lesson sentences when the
    # highlight alone is too short, split into per-scene segments each
    # with its own narration, caption chunk and vertical scene.
    short_segments = plan_short_segments(
        lesson_content.get('arabic_highlight')
        or lesson_content.get('short_form_highlight', ''),
        [slide.get('content', '') for slide in lesson_content['long_form_slides']],
    )
    short_script_ar = " ".join(short_segments)
    print(
        f"⏱️ Short script: {len(short_segments)} segments, "
        f"~{estimate_speech_seconds(short_script_ar):.0f}s estimated"
    )
    short_audio_paths = [
        text_to_speech(
            segment,
            OUTPUT_DIR / f"short_audio_{unique_id}_{index + 1}_ar.mp3",
            voice=selected_voice_ar,
        )
        for index, segment in enumerate(short_segments)
    ]
    if scene_images:
        # Rotate several generated scenes, cover-cropped to vertical.
        short_media_paths = pick_evenly_spaced(
            scene_images, len(short_segments)
        )
    else:
        short_slide_path = None
        if not REQUIRE_REAL_VIDEO:
            short_slide_path = generate_visuals(
                output_dir=OUTPUT_DIR / f"slides_short_{unique_id}",
                video_type="short",
                slide_content={
                    "title": "نصيحة سريعة",
                    "content": lesson_content['short_form_highlight'],
                },
                slide_number=1, total_slides=1,
            )
        short_visual_path = OUTPUT_DIR / "media" / f"short_{unique_id}.mp4"
        short_media_path = get_pexels_video(lesson["title"], "short", short_visual_path)
        if not short_media_path:
            if REQUIRE_REAL_VIDEO:
                raise RuntimeError(
                    f"لم يتم العثور على مقطع فيديو حقيقي للفيديو القصير: {lesson['title']}"
                )
            short_media_path = short_slide_path
        short_media_paths = [short_media_path] * len(short_segments)
    short_video_path = OUTPUT_DIR / f"short_video_{unique_id}.mp4"
    print(f"🎥 Creating short video at: {short_video_path}")
    create_video(
        short_media_paths, short_audio_paths, short_video_path, 'short',
        captions=short_segments, allow_images=True,
    )
    short_thumb_path = generate_visuals(
        output_dir=OUTPUT_DIR, video_type='short',
        thumbnail_title=lesson.get('thumbnail_text') or lesson['title'],
        background_path=thumbnail_scene,
        output_name=unique_id,
    )

    hashtags = lesson_content.get("hashtags", "#قصص_خليجية #حزاوي #تراث_الخليج")
    arabic_title = lesson_content.get("arabic_title") or lesson["title"]
    arabic_desc = lesson_content.get("arabic_description") or lesson["title"]
    if "تراث" not in arabic_desc:
        arabic_desc += ("\n\nحكاية من التراث الخليجي المتداول، تُروى "
                        "للعبرة والمتعة، وليست واقعة مؤكدة.")
    arabic_tags = lesson_content.get("arabic_tags") or "قصص خليجية,حزاوي,تراث الخليج,قصص الجن,حكايات شعبية"
    if dry_run:
        metadata = {
            "dry_run": True,
            "lesson_title": lesson["title"],
            "arabic_title": arabic_title,
            "arabic_description": arabic_desc,
            "arabic_tags": arabic_tags,
            "hashtags": hashtags,
            "long_video": str(long_video_path),
            "short_video": str(short_video_path),
            "long_thumbnail": str(long_thumb_path) if long_thumb_path else None,
            "short_thumbnail": str(short_thumb_path) if short_thumb_path else None,
        }
        CONTENT_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        metadata_file = CONTENT_OUTPUT_DIR / f"dry_run_metadata_{unique_id}.json"
        metadata_file.write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print("\n🧪 DRY RUN اكتمل: أُنتج الدرس كاملاً دون نشر أي شيء.")
        print(f"🎥 Long video: {long_video_path}")
        print(f"🎥 Short video: {short_video_path}")
        print(f"🖼️ Long thumbnail: {long_thumb_path}")
        print(f"🖼️ Short thumbnail: {short_thumb_path}")
        print(f"📝 Metadata: {metadata_file}")
        print("ℹ️ لم يُعلَّم الدرس منشوراً ولم يتغيّر content_plan.json؛ "
              "التشغيل التالي سيختار الدرس نفسه.")
        return {**metadata, "metadata_file": str(metadata_file)}

    print("\n📤 Publishing (deduplicated per platform)...")
                            DESCRIPTION_FOOTER    =    "\n\nإفصاح:    تم    إنتاج    هذا    المحتوى    بمساعدة    الذكاء    الاصطناعي    في    النص    والصوت    والصورة،    مع    مراجعة    بشرية    قبل    النشر.\nقناتنا    على    YouTube:    https://www.youtube.com/@sardTime"
    long_desc = f"{arabic_desc}\n\n{hashtags}"    +    DESCRIPTION_FOOTER
    highlight = " ".join(
        (lesson_content.get('arabic_highlight')
         or lesson_content.get('short_form_highlight') or '').split()
    ) or f"نصيحة سريعة: {lesson['title']}"
    short_suffix = " #مقاطع_قصيرة"
    short_title = f"{highlight[:100 - len(short_suffix)].rstrip()}{short_suffix}"

    def record(field, value):
        return mark_published(lesson, field, value, save_state=save_state)

    if lesson.get('youtube_id'):
        print(f"ℹ️ Long YouTube already published: {lesson['youtube_id']}")
    else:
        record('youtube_id', upload_to_youtube(
            long_video_path, arabic_title, long_desc, arabic_tags, long_thumb_path
        ) or _raise_missing_id("YouTube long video"))
    long_video_id = lesson['youtube_id']

    if REQUIRE_FACEBOOK_UPLOAD:
        if lesson.get('facebook_id'):
            print(f"ℹ️ Long Facebook already published: {lesson['facebook_id']}")
        else:
            record('facebook_id', upload_facebook_or_raise(
                long_video_path, arabic_title, long_desc,
                thumbnail_path=long_thumb_path,
            ))

    short_desc = (
        f"{lesson_content.get('arabic_highlight', highlight)}\n\n"
        f"شاهد الفيديو الكامل: https://www.youtube.com/watch?v={long_video_id}\n\n"
        f"{hashtags}"
    )    +    DESCRIPTION_FOOTER
    if lesson.get('youtube_short_id'):
        print(f"ℹ️ YouTube Short already published: {lesson['youtube_short_id']}")
    else:
        print("⏳ Waiting 30 seconds before uploading the short...")
        time.sleep(30)
        record('youtube_short_id', upload_to_youtube(
            short_video_path, f"{arabic_title[:90]} #Shorts",
            short_desc, arabic_tags, short_thumb_path,
        ) or _raise_missing_id("YouTube Short"))

    if REQUIRE_FACEBOOK_UPLOAD:
        if lesson.get('facebook_short_id'):
            print(f"ℹ️ Facebook Short already published: {lesson['facebook_short_id']}")
        else:
            record('facebook_short_id', upload_facebook_or_raise(
                short_video_path, short_title.strip(), short_desc,
                thumbnail_path=short_thumb_path,
            ))

    if lesson.get('instagram_id'):
        print(f"ℹ️ Instagram already published: {lesson['instagram_id']}")
    else:
        try:
            instagram_id = upload_to_instagram(
                short_video_path, f"{short_title}\n\n{hashtags}"    +    DESCRIPTION_FOOTER,
                thumbnail_path=short_thumb_path,
            )
            if instagram_id:
                record('instagram_id', instagram_id)
            else:
                print("ℹ️ Instagram skipped (not configured); lesson can still complete.")
        except Exception as error:
            # Instagram is optional: log loudly, do not fail the lesson,
            # and leave instagram_id empty so a later run retries it.
            print(f"⚠️ Instagram upload failed (optional): {redact_secrets(error)}")

    if not is_lesson_complete(lesson, require_facebook=REQUIRE_FACEBOOK_UPLOAD):
        missing = pending_publish_fields(lesson, required_only=True)
        raise RuntimeError(
            f"Lesson is not complete; missing required uploads: {missing}"
        )
    return long_video_id


def _raise_missing_id(platform):
    raise RuntimeError(f"{platform} upload returned no ID.")


def main():
    print("🚀 Starting Autonomous AI Course Generator")
    print(f"📁 Current working dir: {os.getcwd()}")
    print(f"📁 OUTPUT_DIR: {OUTPUT_DIR.resolve()}")

    validate_runtime()
    run_failed = False
    try:
        OUTPUT_DIR.mkdir(exist_ok=True)
        print(f"📁 Created output folder: {OUTPUT_DIR.exists()}")
        plan = get_content_plan()
        pending = [(i, lesson) for i, lesson in enumerate(plan['lessons']) if lesson['status'] == 'pending']

        if not pending and DRY_RUN:
            print("🧪 DRY RUN: لا دروس معلّقة، ولن يُولَّد مخطط جديد في وضع التجربة.")
            return
        if not pending:
            print("🎉 All lessons produced! Generating new content plan to restart from scratch...")

            previous_titles = [lesson['title'] for lesson in plan['lessons']]
            new_plan = generate_curriculum(previous_titles=previous_titles)  # 🔁 Pass prior titles
            update_content_plan(new_plan)
            plan = new_plan
            pending = [(i, lesson) for i, lesson in enumerate(new_plan['lessons']) if lesson['status'] == 'pending']
            if not pending:
                print("⚠️ Curriculum generated but no valid lessons found.")
                return

        for lesson_index, lesson in pending[:LESSONS_PER_RUN]:
            try:
                video_id = produce_lesson_videos(
                    lesson, save_state=lambda: update_content_plan(plan)
                )
                if DRY_RUN:
                    # Trial only: lesson stays pending, plan untouched.
                    print(f"🧪 DRY RUN انتهى للدرس: {lesson['title']} "
                          "(دون نشر، ودون تعديل الخطة)")
                elif video_id and is_lesson_complete(
                    lesson, require_facebook=REQUIRE_FACEBOOK_UPLOAD
                ):
                    lesson['status'] = 'complete'
                    print(f"✅ Completed lesson: {lesson['title']}")
                else:
                    run_failed = True
                    print(
                        f"❌ Lesson incomplete, missing: "
                        f"{pending_publish_fields(lesson, required_only=True)}"
                    )
            except Exception as e:
                run_failed = True
                print(f"❌ Failed producing lesson: {lesson['title']}")
                traceback.print_exc()
            finally:
                if DRY_RUN:
                    print("🧪 DRY RUN: تُرك content_plan.json كما هو دون أي تعديل.")
                else:
                    update_content_plan(plan)
                    print("📦 Content plan updated.")
                    print(f"✅ Updated content plan for lesson: {lesson['title']}")
    except Exception as e:
        run_failed = True
        print("❌ Critical error in main()")
        traceback.print_exc()

    try:
        for file in OUTPUT_DIR.glob("*.wav"):
            file.unlink()
            print(f"🧹 Deleted: {file}")
    except Exception as e:
        print(f"⚠️ Could not clean up .wav files: {e}")

    if run_failed:
        sys.exit(1)

if __name__ == "__main__":
    main()
