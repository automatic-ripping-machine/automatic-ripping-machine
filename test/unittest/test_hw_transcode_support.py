import unittest
from unittest.mock import patch

from arm.ui.settings import settings


class TestHardwareTranscodeSupport(unittest.TestCase):
    @patch.object(settings, "arm_subprocess")
    def test_amd_vcn_availability(self, handbrake):
        for message, available in (
            ("vcn: is available", True),
            ("vcn: is available on this system", True),
            ("vcn: not available on this system", False),
            ("vcn: is not available on this system", False),
            ("vcn: is unavailable on this system", False),
            ("vcn: not compiled into this build.", False),
            ("", False),
        ):
            with self.subTest(message=message):
                handbrake.return_value = (
                    "[00:29:13] nvenc: version 12.1 is available\n"
                    "[00:29:13] qsv: is available on this system\n"
                    f"[00:29:13] {message}"
                )
                self.assertEqual(settings.check_hw_transcode_support(),
                                 {"amd": available, "intel": True, "nvidia": True})
