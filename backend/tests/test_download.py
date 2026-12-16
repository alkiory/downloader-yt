import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import app


class SanitizeFilenameTest(unittest.TestCase):
    def test_removes_invalid_characters(self):
        self.assertEqual(
            app.sanitize_filename('a<b>c:d"e/f\\g|h?i*j'), "abcdefghij"
        )

    def test_strips_leading_and_trailing_dots_and_spaces(self):
        self.assertEqual(app.sanitize_filename("  title... "), "title")

    def test_truncates_long_names(self):
        self.assertEqual(len(app.sanitize_filename("x" * 300)), 200)


class GetYdlOptsTest(unittest.TestCase):
    def test_postprocessor_pipeline(self):
        opts = app.get_ydl_opts()
        keys = [pp["key"] for pp in opts["postprocessors"]]
        self.assertEqual(
            keys, ["FFmpegExtractAudio", "EmbedThumbnail", "FFmpegMetadata"]
        )
        audio = opts["postprocessors"][0]
        self.assertEqual(audio["preferredcodec"], "mp3")
        self.assertEqual(audio["preferredquality"], app.BITRATE)
        self.assertTrue(opts["writethumbnail"])

    def test_ignoreerrors_is_set(self):
        # ignoreerrors lets playlist extraction skip a bad entry instead of
        # aborting the whole run.
        for opts in (app.get_ydl_opts(), app.get_info_opts()):
            self.assertTrue(opts["ignoreerrors"])

    def test_fragment_and_size_limits(self):
        opts = app.get_ydl_opts()
        self.assertTrue(opts["skip_unavailable_fragments"])
        self.assertEqual(opts["max_filesize"], app.MAX_FILE_SIZE_MB * 1024 * 1024)

    def test_does_not_force_player_client_or_skip_formats(self):
        # Hardcoding old YouTube clients/formats breaks extraction when
        # YouTube changes its streaming setup. Let yt-dlp choose defaults.
        for opts in (app.get_ydl_opts(), app.get_info_opts()):
            self.assertNotIn("extractor_args", opts)

    def test_info_opts_flattens_playlist(self):
        self.assertEqual(app.get_info_opts()["extract_flat"], "in_playlist")

    def test_info_opts_selects_audio_only(self):
        # Cached info is reused by the download worker, so it must select the
        # same audio-only format as the download options.
        self.assertEqual(app.get_info_opts()["format"], "bestaudio/best")

    def test_outtmpl_defaults_to_download_folder(self):
        self.assertEqual(
            app.get_ydl_opts()["outtmpl"],
            str(app.DOWNLOAD_FOLDER / "%(title)s.%(ext)s"),
        )

    def test_outtmpl_uses_provided_output_path(self):
        target = Path("/tmp/out/%(title)s.%(ext)s")
        self.assertEqual(app.get_ydl_opts(target)["outtmpl"], str(target))


class GetMediaDurationTest(unittest.TestCase):
    def test_returns_duration_on_success(self):
        probe = mock.Mock(returncode=0, stdout="4342.0\n")
        with mock.patch.object(app.subprocess, "run", return_value=probe):
            self.assertEqual(app.get_media_duration("podcast.mp3"), 4342.0)

    def test_returns_none_when_probe_fails(self):
        probe = mock.Mock(returncode=1, stdout="")
        with mock.patch.object(app.subprocess, "run", return_value=probe):
            self.assertIsNone(app.get_media_duration("podcast.mp3"))

    def test_returns_none_on_exception(self):
        with mock.patch.object(app.subprocess, "run", side_effect=OSError("boom")):
            self.assertIsNone(app.get_media_duration("podcast.mp3"))


class ConvertToMp3Test(unittest.TestCase):
    def test_returns_true_on_success(self):
        result = mock.Mock(returncode=0)
        with mock.patch.object(app.subprocess, "run", return_value=result):
            self.assertTrue(app.convert_to_mp3("in.webm", "out.mp3"))

    def test_returns_false_on_failure(self):
        result = mock.Mock(returncode=1)
        with mock.patch.object(app.subprocess, "run", return_value=result):
            self.assertFalse(app.convert_to_mp3("in.webm", "out.mp3"))

    def test_returns_false_on_exception(self):
        with mock.patch.object(app.subprocess, "run", side_effect=OSError("boom")):
            self.assertFalse(app.convert_to_mp3("in.webm", "out.mp3"))


class FindMp3Test(unittest.TestCase):
    def test_returns_mp3_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)
            mp3 = path / "song.mp3"
            mp3.touch()
            (path / "cover.jpg").touch()
            self.assertEqual(app.find_mp3(path), mp3)

    def test_returns_none_when_no_mp3(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)
            (path / "cover.jpg").touch()
            self.assertIsNone(app.find_mp3(path))


class _FakeYDL:
    def __init__(self, result):
        self._result = result
        self.extract_calls = []
        self.process_calls = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def extract_info(self, url, download=False):
        self.extract_calls.append((url, download))
        if isinstance(self._result, Exception):
            raise self._result
        return self._result

    def process_info(self, info):
        self.process_calls.append(info)
        if isinstance(self._result, Exception):
            raise self._result
        return False


class DownloadSingleVideoTest(unittest.TestCase):
    def setUp(self):
        app.download_jobs.clear()
        app.download_history.clear()

    def tearDown(self):
        app.download_jobs.clear()
        app.download_history.clear()

    def test_success_marks_job_completed(self):
        app.download_jobs["job"] = {"status": "queued", "progress": 0}
        with mock.patch.object(
            app.yt_dlp, "YoutubeDL", return_value=_FakeYDL({"title": "My Song"})
        ), mock.patch.object(
            app, "find_mp3", return_value=Path("/tmp/fake/song.mp3")
        ), mock.patch.object(app.shutil, "move") as move_mock, mock.patch.object(
            app, "record_download"
        ) as record_mock:
            app.download_single_video("https://youtu.be/x", "job", "1.2.3.4")

        self.assertEqual(app.download_jobs["job"]["status"], "completed")
        self.assertTrue(app.download_jobs["job"]["file"].endswith("My Song.mp3"))
        self.assertEqual(app.download_jobs["job"]["filename"], "My Song.mp3")
        move_mock.assert_called_once()
        record_mock.assert_called_once_with("1.2.3.4")

    def test_missing_mp3_marks_job_failed(self):
        app.download_jobs["job"] = {"status": "queued", "progress": 0}
        with mock.patch.object(
            app.yt_dlp, "YoutubeDL", return_value=_FakeYDL({"title": "My Song"})
        ), mock.patch.object(app, "find_mp3", return_value=None):
            app.download_single_video("https://youtu.be/x", "job", "1.2.3.4")

        self.assertEqual(app.download_jobs["job"]["status"], "failed")
        self.assertEqual(
            app.download_jobs["job"]["error"], "Failed to download video"
        )

    def test_reuses_cached_info_without_extraction(self):
        app.download_jobs["job"] = {"status": "queued", "progress": 0}
        cached = {"title": "My Song"}
        fake = _FakeYDL(cached)
        with mock.patch.object(
            app.yt_dlp, "YoutubeDL", return_value=fake
        ), mock.patch.object(
            app, "find_mp3", return_value=Path("/tmp/fake/song.mp3")
        ), mock.patch.object(app.shutil, "move"), mock.patch.object(
            app, "record_download"
        ):
            app.download_single_video(
                "https://youtu.be/x", "job", "1.2.3.4", cached_info=cached
            )

        self.assertEqual(app.download_jobs["job"]["status"], "completed")
        self.assertEqual(fake.extract_calls, [])
        self.assertEqual(len(fake.process_calls), 1)

    def test_cached_info_failure_falls_back_to_extraction(self):
        app.download_jobs["job"] = {"status": "queued", "progress": 0}
        cached = {"title": "Old"}

        class FailingProcessYDL(_FakeYDL):
            def process_info(self, info):
                self.process_calls.append(info)
                raise RuntimeError("stale cached info")

        fake = FailingProcessYDL({"title": "Fresh"})
        with mock.patch.object(
            app.yt_dlp, "YoutubeDL", return_value=fake
        ), mock.patch.object(
            app, "find_mp3", return_value=Path("/tmp/fake/song.mp3")
        ), mock.patch.object(app.shutil, "move"), mock.patch.object(
            app, "record_download"
        ):
            app.download_single_video(
                "https://youtu.be/x", "job", "1.2.3.4", cached_info=cached
            )

        self.assertEqual(app.download_jobs["job"]["status"], "completed")
        self.assertEqual(len(fake.process_calls), 1)
        self.assertEqual(fake.extract_calls, [("https://youtu.be/x", True)])
        self.assertEqual(app.download_jobs["job"]["filename"], "Fresh.mp3")


class InfoCacheTest(unittest.TestCase):
    def setUp(self):
        with app.info_cache_lock:
            app.info_cache.clear()

    def tearDown(self):
        with app.info_cache_lock:
            app.info_cache.clear()

    def test_extract_info_cached_reuses_result(self):
        fake = _FakeYDL({"title": "Song"})
        with mock.patch.object(app.yt_dlp, "YoutubeDL", return_value=fake):
            first = app.extract_info_cached("https://youtu.be/x")
            second = app.extract_info_cached("https://youtu.be/x")

        self.assertEqual(len(fake.extract_calls), 1)
        self.assertEqual(first["title"], "Song")
        self.assertEqual(second["title"], "Song")

    def test_cached_info_returns_copy(self):
        fake = _FakeYDL({"title": "Song"})
        with mock.patch.object(app.yt_dlp, "YoutubeDL", return_value=fake):
            first = app.extract_info_cached("https://youtu.be/x")
            first["title"] = "Changed"
            second = app.extract_info_cached("https://youtu.be/x")

        self.assertEqual(len(fake.extract_calls), 1)
        self.assertEqual(second["title"], "Song")

    def test_equal_cache_keys_for_playlist_forms(self):
        fake = _FakeYDL({"title": "Playlist", "_type": "playlist", "entries": []})
        with mock.patch.object(app.yt_dlp, "YoutubeDL", return_value=fake):
            app.extract_info_cached(
                "https://www.youtube.com/watch?v=abc&list=PL1"
            )
            app.extract_info_cached("https://www.youtube.com/playlist?list=PL1")

        self.assertEqual(len(fake.extract_calls), 1)

    def test_expired_entry_is_removed(self):
        fake = _FakeYDL({"title": "Old"})
        with mock.patch.object(app.yt_dlp, "YoutubeDL", return_value=fake):
            app.extract_info_cached("https://youtu.be/x")
            with app.info_cache_lock:
                for entry in app.info_cache.values():
                    entry["timestamp"] -= app.INFO_CACHE_TTL_SECONDS + 1
            app.extract_info_cached("https://youtu.be/x")

        self.assertEqual(len(fake.extract_calls), 2)

    def test_caching_new_entry_prunes_expired_entries(self):
        with mock.patch.object(
            app.yt_dlp, "YoutubeDL", return_value=_FakeYDL({"title": "Old"})
        ):
            app.extract_info_cached("https://youtu.be/old")
        with app.info_cache_lock:
            for entry in app.info_cache.values():
                entry["timestamp"] -= app.INFO_CACHE_TTL_SECONDS + 1
        with mock.patch.object(
            app.yt_dlp, "YoutubeDL", return_value=_FakeYDL({"title": "New"})
        ):
            app.extract_info_cached("https://youtu.be/new")

        with app.info_cache_lock:
            self.assertEqual(list(app.info_cache.keys()), ["https://youtu.be/new"])


class DownloadFlowReuseTest(unittest.TestCase):
    def setUp(self):
        app.download_jobs.clear()
        app.download_history.clear()
        with app.info_cache_lock:
            app.info_cache.clear()
        self.client = app.app.test_client()

    def tearDown(self):
        app.download_jobs.clear()
        app.download_history.clear()
        with app.info_cache_lock:
            app.info_cache.clear()

    def test_info_then_download_extracts_once_and_passes_info(self):
        info = {
            "_type": "video",
            "id": "abc",
            "title": "Song",
            "duration": 100,
            "thumbnail": "",
            "uploader": "Artist",
            "formats": [],
        }
        fake = _FakeYDL(info)
        with mock.patch.object(
            app, "validate_youtube_url", return_value=(True, "")
        ), mock.patch.object(
            app, "clean_old_downloads"
        ), mock.patch.object(
            app.yt_dlp, "YoutubeDL", return_value=fake
        ), mock.patch.object(
            app.download_executor, "submit"
        ) as submit_mock:
            info_resp = self.client.post(
                "/api/info", json={"url": "https://youtu.be/abc"}
            )
            download_resp = self.client.post(
                "/api/download", json={"url": "https://youtu.be/abc"}
            )

        self.assertEqual(info_resp.status_code, 200)
        self.assertEqual(info_resp.get_json()["title"], "Song")
        self.assertEqual(download_resp.status_code, 202)
        self.assertEqual(len(fake.extract_calls), 1)
        submit_mock.assert_called_once()
        args = submit_mock.call_args.args
        self.assertIs(args[0], app.download_single_video)
        self.assertEqual(args[4]["title"], "Song")

    def test_playlist_worker_uses_passed_info(self):
        app.download_jobs["job"] = {"status": "queued", "progress": 0}
        playlist_info = {
            "_type": "playlist",
            "title": "My Playlist",
            "entries": [
                {"url": "https://youtu.be/a", "title": "A"},
            ],
        }
        fake = _FakeYDL({"title": "A"})
        with mock.patch.object(
            app.yt_dlp, "YoutubeDL", return_value=fake
        ), mock.patch.object(
            app, "find_mp3", return_value=Path("/tmp/fake/a.mp3")
        ), mock.patch.object(app.shutil, "move"), mock.patch.object(
            app, "record_download"
        ):
            app.download_playlist(
                "https://www.youtube.com/playlist?list=PL1",
                "job",
                "1.2.3.4",
                playlist_info=playlist_info,
            )

        self.assertEqual(app.download_jobs["job"]["status"], "completed")
        self.assertEqual(fake.extract_calls, [("https://youtu.be/a", True)])

    def test_playlist_worker_skips_missing_entries(self):
        app.download_jobs["job"] = {"status": "queued", "progress": 0}
        playlist_info = {
            "_type": "playlist",
            "title": "My Playlist",
            "entries": [
                None,
                {"url": "https://youtu.be/a", "title": "A"},
            ],
        }
        fake = _FakeYDL({"title": "A"})
        with mock.patch.object(
            app.yt_dlp, "YoutubeDL", return_value=fake
        ), mock.patch.object(
            app, "find_mp3", return_value=Path("/tmp/fake/a.mp3")
        ), mock.patch.object(app.shutil, "move"), mock.patch.object(
            app, "record_download"
        ):
            app.download_playlist(
                "https://www.youtube.com/playlist?list=PL1",
                "job",
                "1.2.3.4",
                playlist_info=playlist_info,
            )

        self.assertEqual(app.download_jobs["job"]["status"], "completed")
        self.assertEqual(fake.extract_calls, [("https://youtu.be/a", True)])


class DownloadStatusEndpointTest(unittest.TestCase):
    def setUp(self):
        self.client = app.app.test_client()

    def tearDown(self):
        app.download_jobs.clear()

    def test_unknown_job_is_404(self):
        self.assertEqual(self.client.get("/api/download/missing").status_code, 404)

    def test_queued_job_reports_progress(self):
        app.download_jobs["job1"] = {"status": "queued", "progress": 0}
        data = self.client.get("/api/download/job1").get_json()
        self.assertEqual(data["status"], "queued")
        self.assertEqual(data["progress"], 0)

    def test_completed_job_includes_download_url(self):
        app.download_jobs["job1"] = {
            "status": "completed",
            "progress": 100,
            "file": "x",
            "filename": "song.mp3",
        }
        data = self.client.get("/api/download/job1").get_json()
        self.assertEqual(data["status"], "completed")
        self.assertEqual(data["download_url"], "/api/download/job1/file")
        self.assertEqual(data["filename"], "song.mp3")

    def test_failed_job_includes_error(self):
        app.download_jobs["job1"] = {
            "status": "failed",
            "progress": 0,
            "error": "Download failed",
        }
        data = self.client.get("/api/download/job1").get_json()
        self.assertEqual(data["status"], "failed")
        self.assertEqual(data["error"], "Download failed")


class SsrfGuardActivationTest(unittest.TestCase):
    def test_app_installs_ssrf_guard_on_startup(self):
        import url_validator

        self.assertTrue(url_validator._SSRF_GUARD_INSTALLED)


class FileEndpointTest(unittest.TestCase):
    OWNER_IP = "127.0.0.1"

    def setUp(self):
        self.client = app.app.test_client()
        fd, self.tmp_file = tempfile.mkstemp(suffix=".mp3")
        os.write(fd, b"fake-mp3")
        os.close(fd)

    def tearDown(self):
        app.download_jobs.clear()
        if os.path.exists(self.tmp_file):
            os.unlink(self.tmp_file)

    def _completed_job(self):
        return {
            "status": "completed",
            "progress": 100,
            "file": self.tmp_file,
            "filename": "x.mp3",
            "ip": self.OWNER_IP,
        }

    def test_completed_job_returns_file(self):
        app.download_jobs["job-file"] = self._completed_job()
        resp = self.client.get(
            "/api/download/job-file/file",
            environ_base={"REMOTE_ADDR": self.OWNER_IP},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, b"fake-mp3")

    def test_other_ip_is_forbidden(self):
        app.download_jobs["job-file"] = self._completed_job()
        resp = self.client.get(
            "/api/download/job-file/file",
            environ_base={"REMOTE_ADDR": "10.0.0.5"},
        )
        self.assertEqual(resp.status_code, 403)
        self.assertNotIn(b"fake-mp3", resp.data)

    def test_missing_owner_ip_is_forbidden(self):
        job = self._completed_job()
        del job["ip"]
        app.download_jobs["job-file"] = job
        resp = self.client.get(
            "/api/download/job-file/file",
            environ_base={"REMOTE_ADDR": self.OWNER_IP},
        )
        self.assertEqual(resp.status_code, 403)

    def test_not_ready_job_is_404(self):
        app.download_jobs["job-file"] = {
            "status": "processing",
            "progress": 0,
            "ip": self.OWNER_IP,
        }
        resp = self.client.get(
            "/api/download/job-file/file",
            environ_base={"REMOTE_ADDR": self.OWNER_IP},
        )
        self.assertEqual(resp.status_code, 404)

    def test_missing_file_is_404(self):
        app.download_jobs["job-file"] = {
            "status": "completed",
            "progress": 100,
            "file": "/nonexistent/file.mp3",
            "filename": "x.mp3",
            "ip": self.OWNER_IP,
        }
        resp = self.client.get(
            "/api/download/job-file/file",
            environ_base={"REMOTE_ADDR": self.OWNER_IP},
        )
        self.assertEqual(resp.status_code, 404)


if __name__ == "__main__":
    unittest.main()
