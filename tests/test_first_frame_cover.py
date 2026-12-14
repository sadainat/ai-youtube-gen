"""First frame must not be black; FB/IG get custom covers.

Run 157's poster on Facebook/Instagram was pure black because every
clip had fadein(0.4), including the first, and no custom cover was
uploaded to Meta platforms. These tests pin the fix.
"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from src.generator import apply_edge_fades
from src import uploader


class FakeClip:
    def __init__(self):
        self.calls = []

    def fadein(self, duration):
        self.calls.append(("fadein", duration))
        return self

    def fadeout(self, duration):
        self.calls.append(("fadeout", duration))
        return self


class TestEdgeFades(unittest.TestCase):
    def test_first_clip_has_no_fadein(self):
        clip = apply_edge_fades(FakeClip(), index=0, total=8)
        self.assertEqual(clip.calls, [("fadeout", 0.4)])

    def test_last_clip_has_no_fadeout(self):
        clip = apply_edge_fades(FakeClip(), index=7, total=8)
        self.assertEqual(clip.calls, [("fadein", 0.4)])

    def test_middle_clip_keeps_both_fades(self):
        clip = apply_edge_fades(FakeClip(), index=3, total=8)
        self.assertEqual(clip.calls, [("fadein", 0.4), ("fadeout", 0.4)])

    def test_single_clip_has_no_fades(self):
        clip = apply_edge_fades(FakeClip(), index=0, total=1)
        self.assertEqual(clip.calls, [])


class TestFacebookThumbnail(unittest.TestCase):
    def _thumb_file(self):
        handle = tempfile.NamedTemporaryFile(suffix=".jpg", delete=False)
        handle.write(b"\xff\xd8fake-jpeg")
        handle.close()
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def test_posts_preferred_thumbnail(self):
        response = Mock(status_code=200, text="{}")
        response.raise_for_status = Mock()
        with patch.object(uploader.requests, "post", return_value=response) as post:
            ok = uploader._set_facebook_thumbnail(
                "12345", self._thumb_file(), {"Authorization": "Bearer x"})
        self.assertTrue(ok)
        url = post.call_args.args[0]
        self.assertTrue(url.endswith("/12345/thumbnails"))
        self.assertEqual(post.call_args.kwargs["data"], {"is_preferred": "true"})
        self.assertIn("source", post.call_args.kwargs["files"])

    def test_thumbnail_failure_is_not_fatal(self):
        with patch.object(uploader.requests, "post",
                          side_effect=RuntimeError("refused")):
            ok = uploader._set_facebook_thumbnail(
                "12345", self._thumb_file(), {"Authorization": "Bearer x"})
        self.assertFalse(ok)

    def test_missing_thumbnail_skips(self):
        with patch.object(uploader.requests, "post") as post:
            self.assertFalse(uploader._set_facebook_thumbnail(
                "12345", None, {}))
        post.assert_not_called()


class TestInstagramCover(unittest.TestCase):
    def _run_upload(self, thumbnail_path):
        video = tempfile.NamedTemporaryFile(suffix=".mp4", delete=False)
        video.write(b"video")
        video.close()
        self.addCleanup(os.unlink, video.name)
        env = {"INSTAGRAM_ACCOUNT_ID": "999",
               "FACEBOOK_PAGE_ACCESS_TOKEN": "token"}
        container = Mock(status_code=200, text="{}")
        container.raise_for_status = Mock()
        container.json = Mock(return_value={"id": "container-1"})
        status = Mock()
        status.json = Mock(return_value={"status_code": "FINISHED"})
        publish = Mock(status_code=200, text="{}")
        publish.raise_for_status = Mock()
        publish.json = Mock(return_value={"id": "media-1"})
        blobs = iter(["https://blob/video.mp4", "https://blob/cover.jpg"])
        with patch.dict(os.environ, env), \
                patch.object(uploader, "_upload_to_vercel_blob",
                             side_effect=lambda p: next(blobs)), \
                patch.object(uploader, "_delete_vercel_blob"), \
                patch.object(uploader.requests, "post",
                             side_effect=[container, publish]) as post, \
                patch.object(uploader.requests, "get", return_value=status), \
                patch("time.sleep"):
            media_id = uploader.upload_to_instagram(
                video.name, "caption", thumbnail_path=thumbnail_path)
        self.assertEqual(media_id, "media-1")
        return post.call_args_list[0].kwargs["data"]

    def test_cover_url_sent_when_thumbnail_exists(self):
        thumb = tempfile.NamedTemporaryFile(suffix=".jpg", delete=False)
        thumb.write(b"\xff\xd8fake-jpeg")
        thumb.close()
        self.addCleanup(os.unlink, thumb.name)
        data = self._run_upload(thumb.name)
        self.assertEqual(data["cover_url"], "https://blob/cover.jpg")
        self.assertNotIn("thumb_offset", data)

    def test_thumb_offset_fallback_without_thumbnail(self):
        data = self._run_upload(None)
        self.assertEqual(data["thumb_offset"], 1000)
        self.assertNotIn("cover_url", data)


if __name__ == "__main__":
    unittest.main()
