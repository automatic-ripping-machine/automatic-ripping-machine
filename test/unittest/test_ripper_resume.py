import os
import shutil
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, '/opt/arm')

from arm.ripper import resume  # noqa: E402
from arm.models.job import JobState, JobStep  # noqa: E402


def make_job(base, **overrides):
    """A failed-at-transcode job with real raw/transcode folders under base"""
    raw_root = os.path.join(base, "raw")
    transcode_root = os.path.join(base, "transcode")
    raw_path = os.path.join(raw_root, "Movie")
    transcode_path = os.path.join(transcode_root, "movies", "Movie (2020)")
    os.makedirs(raw_path)
    os.makedirs(transcode_path)
    with open(os.path.join(raw_path, "title_t00.mkv"), "w") as raw_file:
        raw_file.write("raw")
    config = SimpleNamespace(RAW_PATH=raw_root, TRANSCODE_PATH=transcode_root, SKIP_TRANSCODE=False)
    job = SimpleNamespace(
        status=JobState.FAILURE.value, last_step=JobStep.TRANSCODE.value, config=config,
        raw_path=raw_path, transcode_path=transcode_path, path=os.path.join(base, "completed", "Movie"),
        tracks=[], errors="boom", stop_time=1, job_length="0:01:00", start_time=None,
        get_pid=mock.Mock())
    for key, value in overrides.items():
        setattr(job, key, value)
    return job


class TestCheckResumable(unittest.TestCase):
    def setUp(self):
        self.base = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.base, ignore_errors=True)

    def test_resumable(self):
        self.assertEqual(resume.check_resumable(make_job(self.base)), (True, ""))

    def test_missing_job(self):
        self.assertFalse(resume.check_resumable(None)[0])

    def test_not_failed(self):
        job = make_job(self.base, status=JobState.TRANSCODE_ACTIVE.value)
        self.assertFalse(resume.check_resumable(job)[0])

    def test_failed_in_other_step(self):
        for step in (JobStep.RIP.value, JobStep.FINALIZE.value, None):
            job = make_job(self.base, last_step=step)
            self.assertFalse(resume.check_resumable(job)[0], step)
            shutil.rmtree(self.base)
            os.makedirs(self.base)

    def test_no_config(self):
        self.assertFalse(resume.check_resumable(make_job(self.base, config=None))[0])

    def test_skip_transcode(self):
        job = make_job(self.base)
        job.config.SKIP_TRANSCODE = True
        self.assertFalse(resume.check_resumable(job)[0])

    def test_missing_paths(self):
        for key in ("raw_path", "transcode_path", "path"):
            job = make_job(self.base, **{key: None})
            self.assertFalse(resume.check_resumable(job)[0], key)
            shutil.rmtree(self.base)
            os.makedirs(self.base)

    def test_raw_files_gone(self):
        job = make_job(self.base)
        shutil.rmtree(job.raw_path)
        self.assertEqual(resume.check_resumable(job), (False, "Raw files no longer exist"))

    def test_empty_raw_folder(self):
        job = make_job(self.base)
        os.remove(os.path.join(job.raw_path, "title_t00.mkv"))
        self.assertFalse(resume.check_resumable(job)[0])

    def test_paths_outside_config_are_rejected(self):
        job = make_job(self.base)
        job.transcode_path = job.config.TRANSCODE_PATH  # the root itself
        self.assertFalse(resume.check_resumable(job)[0])
        job.transcode_path = os.path.join(job.config.TRANSCODE_PATH, "..", "raw")  # traversal
        self.assertFalse(resume.check_resumable(job)[0])
        job.transcode_path = os.path.join(job.config.TRANSCODE_PATH, "movies", "Movie (2020)")
        job.raw_path = "/etc"
        self.assertFalse(resume.check_resumable(job)[0])


class TestPrepareResume(unittest.TestCase):
    def setUp(self):
        self.base = tempfile.mkdtemp()
        self.job = make_job(self.base)
        self.partial = os.path.join(self.job.transcode_path, "partial.mp4")
        with open(self.partial, "w") as partial_file:
            partial_file.write("half")

    def tearDown(self):
        shutil.rmtree(self.base, ignore_errors=True)

    def test_partial_output_deleted_and_state_reset(self):
        renamed = SimpleNamespace(filename="title_t00.mp4", orig_filename="title_t00.mkv")
        untouched = SimpleNamespace(filename="title_t01.mkv", orig_filename=None)
        self.job.tracks = [renamed, untouched]
        with mock.patch.object(resume, "db"):
            resume.prepare_resume(self.job)
        self.assertTrue(os.path.isdir(self.job.transcode_path))
        self.assertEqual(os.listdir(self.job.transcode_path), [])
        # the raw rip is never touched
        self.assertTrue(os.path.isfile(os.path.join(self.job.raw_path, "title_t00.mkv")))
        self.assertEqual((renamed.filename, renamed.orig_filename), ("title_t00.mkv", None))
        self.assertEqual((untouched.filename, untouched.orig_filename), ("title_t01.mkv", None))
        self.assertEqual(self.job.status, JobState.IDLE.value)
        self.assertIsNone(self.job.errors)
        self.assertIsNone(self.job.stop_time)
        self.job.get_pid.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
