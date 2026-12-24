import sys
import unittest
from unittest import mock

sys.path.insert(0, '/opt/arm')

from arm.ui import json_api  # noqa: E402


class TestRestartTranscode(unittest.TestCase):
    def setUp(self):
        patches = {
            'Job': mock.patch.object(json_api, 'Job'),
            'db': mock.patch.object(json_api, 'db'),
            'Notifications': mock.patch.object(json_api, 'Notifications'),
            'Popen': mock.patch.object(json_api.subprocess, 'Popen'),
            'check': mock.patch('arm.ripper.resume.check_resumable'),
        }
        self.mocks = {name: patch.start() for name, patch in patches.items()}
        for patch in patches.values():
            self.addCleanup(patch.stop)

    def test_invalid_job_id(self):
        for bad in (None, "abc"):
            result = json_api.restart_transcode(bad)
            self.assertFalse(result['success'])
            self.assertEqual(result['Error'], "Not a valid job")
        self.mocks['Popen'].assert_not_called()

    def test_not_resumable_does_not_launch(self):
        self.mocks['check'].return_value = (False, "Raw files no longer exist")
        result = json_api.restart_transcode("7")
        self.assertFalse(result['success'])
        self.assertEqual(result['Error'], "Raw files no longer exist")
        self.mocks['Popen'].assert_not_called()

    def test_launches_detached_resume_process(self):
        self.mocks['check'].return_value = (True, "")
        result = json_api.restart_transcode("7")
        self.assertTrue(result['success'])
        self.assertEqual(result['mode'], 'restart_transcode')
        args, kwargs = self.mocks['Popen'].call_args
        self.assertEqual(args[0][0], sys.executable)
        self.assertTrue(args[0][1].endswith('arm/ripper/resume.py'))
        self.assertEqual(args[0][2:], ['--job-id', '7'])
        self.assertTrue(kwargs['start_new_session'])

    def test_popen_failure_is_reported(self):
        self.mocks['check'].return_value = (True, "")
        self.mocks['Popen'].side_effect = OSError("no such file")
        result = json_api.restart_transcode("7")
        self.assertFalse(result['success'])
        self.assertIn("no such file", result['Error'])


if __name__ == '__main__':
    unittest.main()
