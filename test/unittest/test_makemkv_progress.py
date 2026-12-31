import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, '/opt/arm')
import arm.config.config as cfg  # noqa: E402
from arm.ripper import makemkv  # noqa: E402
from arm.ui import json_api  # noqa: E402


def _write_progress_log(logpath, job_id, lines):
    progress_dir = os.path.join(logpath, "progress")
    os.makedirs(progress_dir, exist_ok=True)
    with open(os.path.join(progress_dir, f"{job_id}.log"), "w", encoding="utf-8") as progress_log:
        progress_log.write("\n".join(lines))


def _write_batch_info(logpath, job_id, contents):
    progress_dir = os.path.join(logpath, "progress")
    os.makedirs(progress_dir, exist_ok=True)
    with open(os.path.join(progress_dir, f"{job_id}.log.batchinfo"), "w", encoding="utf-8") as batch_info:
        batch_info.write(contents)


def _job(job_id=184):
    return SimpleNamespace(job_id=job_id, progress=None, progress_round=None, eta=None, stage=None)


class TestMakeMKVProgressParsing(unittest.TestCase):
    def _process(self, logpath, job):
        with patch.dict(cfg.arm_config, {"LOGPATH": logpath}), \
                patch.object(json_api.db.session, "commit"):
            return json_api.process_makemkv_logfile(job, {})

    def test_whole_job_progress_uses_total_over_max(self):
        job = _job()
        with tempfile.TemporaryDirectory() as logpath:
            _write_progress_log(logpath, job.job_id, [
                'PRGC:42,0,"Copying files"',
                # The first value is the current sub-operation and can reset;
                # the second value is the whole-job progress.
                "PRGV:65536,32768,65536",
            ])
            results = self._process(logpath, job)
        self.assertEqual(results["progress"], "50.00")
        self.assertEqual(job.progress_round, 50.0)

    def test_low_value_progress_lines_match(self):
        job = _job()
        with tempfile.TemporaryDirectory() as logpath:
            _write_progress_log(logpath, job.job_id, [
                'PRGC:42,0,"Copying files"',
                "PRGV:0,0,65536",
            ])
            results = self._process(logpath, job)
        self.assertEqual(results["progress"], "0.00")
        self.assertEqual(job.eta, "Unknown")

    def test_missing_or_malformed_batch_info_falls_back_to_stage_name(self):
        for batch_contents in (None, "this is not batch info\nBINF:1700000000,1,1,0000junk"):
            with self.subTest(batch_contents=batch_contents), tempfile.TemporaryDirectory() as logpath:
                job = _job()
                _write_progress_log(logpath, job.job_id, [
                    'PRGC:42,0,"Copying files"',
                    "PRGV:0,32768,65536",
                ])
                if batch_contents is not None:
                    _write_batch_info(logpath, job.job_id, batch_contents)
                results = self._process(logpath, job)
                self.assertEqual(results["stage"], "Copying files")
                self.assertEqual(job.stage, "Copying files")
                self.assertEqual(job.eta, "Unknown")
                self.assertNotIn("NoneType", job.stage)

    def test_valid_batch_info_still_prefixes_track_position(self):
        job = _job()
        with tempfile.TemporaryDirectory() as logpath:
            _write_progress_log(logpath, job.job_id, [
                'PRGC:42,0,"Copying files"',
                "PRGV:0,32768,65536",
            ])
            _write_batch_info(logpath, job.job_id, "BINF:1700000000,2,5,0000")
            results = self._process(logpath, job)
        self.assertEqual(results["stage"], "Track 2/5<br>Copying files")

    def test_batch_update_preserves_start_time_and_keeps_eta_computable(self):
        job = _job()
        with tempfile.TemporaryDirectory() as logpath:
            _write_progress_log(logpath, job.job_id, [
                'PRGC:42,0,"Copying files"',
                "PRGV:0,32768,65536",
            ])
            _write_batch_info(logpath, job.job_id, "BINF:1700000000,1,1,0000")
            with patch.object(json_api, "time", return_value=1700000030):
                self._process(logpath, job)
            batch_path = os.path.join(logpath, "progress", f"{job.job_id}.log.batchinfo")
            with open(batch_path, encoding="utf-8") as batch_info:
                lines = batch_info.read().splitlines()
        self.assertEqual(lines, [
            "BINF:1700000000,1,1,0000",
            "BINF:1700000000,1,1,42",
        ])
        self.assertEqual(job.eta, "00h00m30s")

    def test_timestamp_sentinel_is_not_exposed_when_prgc_leaves_log_tail(self):
        job = _job()
        job.stage = "179875056992"
        progress_lines = ['PRGC:42,0,"Copying files"']
        progress_lines.extend(f"PRGV:{index},{index},65536" for index in range(100))
        with tempfile.TemporaryDirectory() as logpath:
            _write_progress_log(logpath, job.job_id, progress_lines)
            results = self._process(logpath, job)
        self.assertEqual(results["stage"], "Ripping")
        self.assertEqual(job.stage, "Ripping")

    def test_previous_stage_is_retained_when_prgc_leaves_log_tail(self):
        job = _job()
        job.stage = "Copying files"
        progress_lines = ['PRGC:42,0,"Copying files"']
        progress_lines.extend(f"PRGV:{index},{index},65536" for index in range(100))
        with tempfile.TemporaryDirectory() as logpath:
            _write_progress_log(logpath, job.job_id, progress_lines)
            results = self._process(logpath, job)
        self.assertEqual(results["stage"], "Copying files")
        self.assertEqual(job.stage, "Copying files")


class TestMakeMKVBatchInfoCreation(unittest.TestCase):
    def _job(self, logpath):
        return SimpleNamespace(
            job_id=184,
            devpath="/dev/sr0",
            drive=SimpleNamespace(mdisc=0),
            config=SimpleNamespace(LOGPATH=logpath, MKV_ARGS="", MINLENGTH=600,
                                   MAXLENGTH=99999, MAINFEATURE=False),
        )

    def test_backup_writes_a_one_item_batch_info_file(self):
        with tempfile.TemporaryDirectory() as logpath:
            progress_dir = os.path.join(logpath, "progress")
            os.makedirs(progress_dir)
            progress_log = os.path.join(progress_dir, "184.log")
            job = self._job(logpath)
            with patch.object(makemkv, "progress_log", return_value=progress_log), \
                    patch.object(makemkv, "run", return_value=iter([])):
                makemkv.makemkv_backup(job, "/home/arm/media/raw/movie")
            with open(progress_log + ".batchinfo", encoding="utf-8") as batch_info:
                contents = batch_info.read()
        self.assertRegex(contents, r"^BINF:\d{10},1,1,0000$")

    def test_mkv_all_writes_a_one_item_batch_info_file(self):
        with tempfile.TemporaryDirectory() as logpath:
            progress_dir = os.path.join(logpath, "progress")
            os.makedirs(progress_dir)
            progress_log = os.path.join(progress_dir, "184.log")
            job = self._job(logpath)
            with patch.object(makemkv, "progress_log", return_value=progress_log), \
                    patch.object(makemkv.utils, "get_drive_mode", return_value="auto"), \
                    patch.object(makemkv, "get_track_info"), \
                    patch.object(makemkv, "run", return_value=iter([])):
                makemkv.makemkv_mkv(job, "/home/arm/media/raw/movie")
            with open(progress_log + ".batchinfo", encoding="utf-8") as batch_info:
                contents = batch_info.read()
        self.assertRegex(contents, r"^BINF:\d{10},1,1,0000$")

    def test_single_command_batch_info_replaces_a_stale_file(self):
        with tempfile.TemporaryDirectory() as logpath:
            progress_dir = os.path.join(logpath, "progress")
            os.makedirs(progress_dir)
            progress_log = os.path.join(progress_dir, "184.log")
            with open(progress_log + ".batchinfo", "w", encoding="utf-8") as batch_info:
                batch_info.write("stale")
            job = self._job(logpath)
            with patch.object(makemkv, "progress_log", return_value=progress_log):
                makemkv.write_batch_info(job)
            with open(progress_log + ".batchinfo", encoding="utf-8") as batch_info:
                contents = batch_info.read()
        self.assertRegex(contents, r"^BINF:\d{10},1,1,0000$")

    def test_per_title_batch_info_appends(self):
        with tempfile.TemporaryDirectory() as logpath:
            progress_dir = os.path.join(logpath, "progress")
            os.makedirs(progress_dir)
            progress_log = os.path.join(progress_dir, "184.log")
            job = self._job(logpath)
            with patch.object(makemkv, "progress_log", return_value=progress_log):
                makemkv.write_batch_info(job, 1, 2, append=True)
                makemkv.write_batch_info(job, 2, 2, append=True)
            with open(progress_log + ".batchinfo", encoding="utf-8") as batch_info:
                lines = batch_info.read().splitlines()
        self.assertRegex(lines[0], r"^BINF:\d{10},1,2,0000$")
        self.assertRegex(lines[1], r"^BINF:\d{10},2,2,0000$")


if __name__ == '__main__':
    unittest.main()
