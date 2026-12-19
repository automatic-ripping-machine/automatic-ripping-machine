"""
Opening or ejecting a tray fires the same udev "change" event as inserting a
disc. ARM should exit quietly when there is no disc, not send a "fatal error"
notification.
"""
import unittest
from argparse import Namespace
from unittest.mock import MagicMock, patch

from arm.models.system_drives import CDS
from arm.ripper import main as ripper_main


def fake_drive(status):
    drive = MagicMock()
    drive.mount = "/dev/sr1"
    drive.tray = status
    drive.ready = status == CDS.DISC_OK
    return drive


class TestSetupWithoutDisc(unittest.TestCase):

    def run_setup(self, status):
        drives = MagicMock()
        drives.filter_by.return_value.one.return_value = fake_drive(status)
        with patch.object(ripper_main, "entry", return_value=Namespace(devpath="sr1", syslog=False)), \
                patch.object(ripper_main.logger, "create_early_logger"), \
                patch.object(ripper_main.utils, "arm_setup"), \
                patch.object(ripper_main.SystemDrives, "query", drives), \
                patch.object(ripper_main.time, "sleep"):
            ripper_main.setup()

    def test_tray_open_is_drive_empty(self):
        """CHECK an open tray (eject) raises DriveEmptyException"""
        with self.assertRaises(ripper_main.utils.DriveEmptyException):
            self.run_setup(CDS.TRAY_OPEN)

    def test_no_disc_is_drive_empty(self):
        """CHECK a closed, empty drive raises DriveEmptyException"""
        with self.assertRaises(ripper_main.utils.DriveEmptyException):
            self.run_setup(CDS.NO_DISC)

    def test_drive_not_ready_is_still_an_error(self):
        """CHECK a disc that never becomes ready is still a setup failure"""
        with self.assertRaises(ripper_main.utils.RipperException) as raised:
            self.run_setup(CDS.DRIVE_NOT_READY)
        self.assertNotIsInstance(raised.exception, ripper_main.utils.DriveEmptyException)

    def test_full_devpath_is_not_double_prefixed(self):
        """CHECK -d /dev/disk2 and -d /dev/rdisk2 normalize to /dev/disk2 without /dev//dev/"""
        for raw_arg in ("/dev/disk2", "/dev/rdisk2"):
            drives = MagicMock()
            drive = fake_drive(CDS.TRAY_OPEN)
            drive.mount = "/dev/disk2"
            drives.filter_by.return_value.one.return_value = drive
            with patch.object(ripper_main, "entry", return_value=Namespace(devpath=raw_arg, syslog=False)), \
                    patch.object(ripper_main.logger, "create_early_logger"), \
                    patch.object(ripper_main.utils, "arm_setup"), \
                    patch.object(ripper_main.SystemDrives, "query", drives), \
                    patch.object(ripper_main.time, "sleep"):
                with self.assertRaises(ripper_main.utils.DriveEmptyException):
                    ripper_main.setup()
            drives.filter_by.assert_called_with(mount="/dev/disk2")


class TestRunNotifications(unittest.TestCase):

    def run_with_setup_error(self, error):
        with patch.object(ripper_main, "setup", side_effect=error), \
                patch.object(ripper_main, "main") as main, \
                patch.object(ripper_main.utils, "notify") as notify:
            ripper_main.run()
        main.assert_not_called()
        return notify

    def test_empty_drive_sends_no_notification(self):
        """CHECK an eject doesn't produce a 'fatal error during job setup' notification"""
        notify = self.run_with_setup_error(ripper_main.utils.DriveEmptyException("No disc"))
        notify.assert_not_called()

    def test_setup_failure_still_notifies(self):
        """CHECK real setup failures still send the notification"""
        notify = self.run_with_setup_error(ripper_main.utils.RipperException("Timed out"))
        notify.assert_called_once()
        self.assertIn("fatal error during job setup", notify.call_args.args[2])


if __name__ == '__main__':
    unittest.main()
