"""Ripped files must not be deleted when they could not be moved to the completed folder."""
from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

import arm.config.config as cfg
import arm.models.job as job_module
from arm.ripper import arm_ripper, utils


class _Tracks(list):
    """Stand-in for the job.tracks query"""

    def filter_by(self, **kwargs):
        return _Tracks(track for track in self if all(getattr(track, key) == value for key, value in kwargs.items()))

    def count(self):
        return len(self)


def _set_attrs(values, job):
    for key, value in values.items():
        setattr(job, key, value)


@pytest.fixture
def series_job(tmp_path, monkeypatch):
    """A series Blu-ray ripped with MakeMKV to raw/, transcoding disabled"""
    raw_dir = tmp_path / "raw" / "Show_1"
    raw_dir.mkdir(parents=True)
    (raw_dir / "title_t00.mkv").write_bytes(b"ripped title")
    config = SimpleNamespace(TRANSCODE_PATH=str(tmp_path / "transcode"), COMPLETED_PATH=str(tmp_path / "completed"),
                             SKIP_TRANSCODE=True, NOTIFY_RIP=False, NOTIFY_TRANSCODE=False, MAINFEATURE=False,
                             RIPMETHOD="mkv", EXTRAS_SUB="extras", DEST_EXT="mkv")
    track = SimpleNamespace(filename="title_t00.mkv", source="MakeMKV", main_feature=False, ripped=True)
    job = SimpleNamespace(config=config, video_type="series", title="Show", title_manual=None, year="2020",
                          hasnicetitle=True, disctype="bluray", devpath="/dev/sr0", status="active",
                          path=None, tracks=_Tracks([track]))

    monkeypatch.setitem(cfg.arm_config, "DELRAWFILES", True)
    monkeypatch.setattr(utils, "check_for_dupe_folder", lambda _dupes, path, _job: path)
    monkeypatch.setattr(utils, "database_updater", _set_attrs)
    for name in ("save_disc_poster", "notify", "scan_emby", "set_permissions"):
        monkeypatch.setattr(utils, name, lambda *_args: None)
    monkeypatch.setattr(arm_ripper.db.session, "commit", lambda: None)
    monkeypatch.setattr(arm_ripper.makemkv, "makemkv", lambda _job: str(raw_dir))
    final_dir = tmp_path / "completed" / "tv" / "Show (2020)"
    return job, raw_dir, final_dir


def test_files_moved_then_raw_deleted(series_job):
    job, raw_dir, final_dir = series_job

    arm_ripper.rip_visual_media(False, job, "job.log", 0)

    assert (final_dir / "title_t00.mkv").read_bytes() == b"ripped title"
    assert not raw_dir.exists()


def test_destination_exists_keeps_raw_and_fails(series_job):
    job, raw_dir, final_dir = series_job
    final_dir.mkdir(parents=True)
    (final_dir / "title_t00.mkv").write_bytes(b"other disc")

    with pytest.raises(utils.RipperException, match="could not be moved"):
        arm_ripper.rip_visual_media(False, job, "job.log", 0)

    assert (raw_dir / "title_t00.mkv").read_bytes() == b"ripped title"
    assert (final_dir / "title_t00.mkv").read_bytes() == b"other disc"


@pytest.mark.parametrize("kind", ["directory", "dangling_symlink"])
def test_destination_entry_collision_keeps_raw_and_fails(series_job, kind):
    job, raw_dir, final_dir = series_job
    final_dir.mkdir(parents=True)
    destination = final_dir / "title_t00.mkv"
    if kind == "directory":
        destination.mkdir()
    else:
        destination.symlink_to(final_dir / "missing-target")

    with pytest.raises(utils.RipperException, match="could not be moved"):
        arm_ripper.rip_visual_media(False, job, "job.log", 0)

    assert (raw_dir / "title_t00.mkv").read_bytes() == b"ripped title"
    if kind == "directory":
        assert list(destination.iterdir()) == []
    else:
        assert destination.is_symlink()


@pytest.mark.parametrize("video_type", ["series", "movie"])
@pytest.mark.parametrize("filename", ["", None, "   "])
def test_missing_required_filename_keeps_raw_and_fails(series_job, video_type, filename):
    job, raw_dir, final_dir = series_job
    job.video_type = video_type
    job.tracks[0].filename = filename

    with pytest.raises(utils.RipperException, match="could not be moved"):
        arm_ripper.rip_visual_media(False, job, "job.log", 0)

    assert (raw_dir / "title_t00.mkv").read_bytes() == b"ripped title"


@pytest.mark.parametrize("video_type", ["series", "movie"])
@pytest.mark.parametrize("only_unripped", [False, True])
def test_no_ripped_tracks_keeps_raw_and_fails(series_job, video_type, only_unripped):
    job, raw_dir, final_dir = series_job
    job.video_type = video_type
    if only_unripped:
        job.tracks[0].ripped = False
    else:
        job.tracks.clear()

    with pytest.raises(utils.RipperException, match="could not be moved"):
        arm_ripper.rip_visual_media(False, job, "job.log", 0)

    assert (raw_dir / "title_t00.mkv").read_bytes() == b"ripped title"


def test_incomplete_track_list_keeps_all_sources_before_moving(series_job):
    job, raw_dir, final_dir = series_job
    job.tracks.append(SimpleNamespace(filename="", source="MakeMKV", main_feature=False, ripped=True))

    with pytest.raises(utils.RipperException, match="could not be moved"):
        arm_ripper.rip_visual_media(False, job, "job.log", 0)

    assert (raw_dir / "title_t00.mkv").read_bytes() == b"ripped title"
    assert not (final_dir / "title_t00.mkv").exists()


def test_a_single_movie_track_is_moved_before_cleanup(series_job):
    job, raw_dir, final_dir = series_job
    job.video_type = "movie"

    arm_ripper.rip_visual_media(False, job, "job.log", 0)

    assert (final_dir.parent.parent / "movies" / "Show (2020)" / "Show (2020).mkv").read_bytes() == b"ripped title"
    assert not raw_dir.exists()


def test_movie_keeps_failed_source_and_attempts_later_tracks(series_job):
    job, raw_dir, final_dir = series_job
    job.video_type = "movie"
    job.tracks[0].source = "HandBrake"
    job.tracks[0].main_feature = True
    job.tracks.append(SimpleNamespace(filename="bonus.mkv", source="HandBrake", main_feature=False, ripped=True))
    (raw_dir / "bonus.mkv").write_bytes(b"bonus title")
    movie_dir = final_dir.parent.parent / "movies" / "Show (2020)"
    movie_dir.mkdir(parents=True)
    destination = movie_dir / "Show (2020).mkv"
    destination.write_bytes(b"other disc")

    with pytest.raises(utils.RipperException, match="could not be moved"):
        arm_ripper.rip_visual_media(False, job, "job.log", 0)

    assert (raw_dir / "title_t00.mkv").read_bytes() == b"ripped title"
    assert destination.read_bytes() == b"other disc"
    assert (movie_dir / "extras" / "bonus.mkv").read_bytes() == b"bonus title"


@pytest.fixture
def data_job(tmp_path, monkeypatch):
    """A data disc labelled DATA whose dd rip writes b'new image'"""
    config = SimpleNamespace(RAW_PATH=str(tmp_path / "raw"), COMPLETED_PATH=str(tmp_path / "completed"),
                             LOGPATH=str(tmp_path))
    job = SimpleNamespace(label="DATA", video_type="unknown", devpath="/dev/sr0", logfile="job.log",
                          config=config, status="active", errors=None)
    monkeypatch.setitem(cfg.arm_config, "DATA_RIP_PARAMETERS", "")
    monkeypatch.setitem(cfg.arm_config, 'USE_REDUMPER', False)
    monkeypatch.setattr(utils, "database_updater", _set_attrs)

    def fake_dd(cmd, *, stdout, stderr, check):
        assert cmd[:2] == ['dd', 'if=/dev/sr0']
        assert cmd[2].startswith('of=')
        Path(cmd[2][3:]).write_bytes(b'new image')

    monkeypatch.setattr(utils.subprocess, 'run', Mock(side_effect=fake_dd))
    return job, tmp_path / "completed" / "unidentified"


def _write_redumper_output(cmd, iso_contents=b'redumper image', write_iso=True, **kwargs):
    options = dict(argument.split('=', 1) for argument in cmd if argument.startswith('--image-'))
    output_dir = Path(options['--image-path'])
    label = options['--image-name']
    (output_dir / f'{label}.log').write_bytes(b'redumper log')
    (output_dir / f'{label}.state').write_bytes(b'redumper state')
    if write_iso:
        (output_dir / f'{label}.iso').write_bytes(iso_contents)


def test_data_disc_same_label_gets_unique_name(data_job, tmp_path):
    job, completed = data_job
    earlier = completed / "DATA" / "DATA.iso"
    earlier.parent.mkdir(parents=True)
    earlier.write_bytes(b"earlier image")

    assert utils.rip_data(job) is True

    assert earlier.read_bytes() == b"earlier image"
    images = sorted(completed.glob("DATA_*/DATA.iso"))
    assert len(images) == 1
    assert images[0].read_bytes() == b"new image"
    assert not (tmp_path / "raw" / "DATA").exists()


def test_data_disc_failed_move_keeps_image_and_fails(data_job, tmp_path, monkeypatch):
    job, _completed = data_job
    monkeypatch.setattr(utils, "move_files_main", lambda *_args: False)

    assert utils.rip_data(job) is False

    assert job.status == "fail"
    assert (tmp_path / "raw" / "DATA" / "DATA.part").read_bytes() == b"new image"


@pytest.mark.parametrize('kind', ['disabled', 'cd', 'missing_binary', 'missing_sg', 'inaccessible_sg', 'quoted_false'])
def test_data_falls_back_to_dd(data_job, monkeypatch, kind):
    job, completed = data_job
    monkeypatch.setitem(cfg.arm_config, 'DATA_RIP_PARAMETERS', 'bs=1M conv=noerror,sync')
    if kind != 'disabled':
        monkeypatch.setitem(cfg.arm_config, 'USE_REDUMPER', True)
    if kind == 'quoted_false':
        monkeypatch.setitem(cfg.arm_config, 'USE_REDUMPER', 'false')
    job.is_dvd_or_bd = kind != 'cd'
    redumper_path = None if kind == 'missing_binary' else '/bin/redumper'
    monkeypatch.setattr(utils.shutil, 'which', lambda _name: redumper_path)
    entries = [] if kind == 'missing_sg' else [Path('sg3')]
    with patch.object(Path, 'glob', return_value=entries), \
            patch.object(utils.os, 'access', return_value=kind != 'inaccessible_sg'):
        assert utils.rip_data(job) is True

    run = utils.subprocess.run
    assert run.call_count == 1
    assert run.call_args.args[0][3:] == ['bs=1M', 'conv=noerror,sync']
    assert (completed / 'DATA' / 'DATA.iso').read_bytes() == b'new image'


@pytest.mark.parametrize('media', ['ID_CDROM_MEDIA_DVD', 'ID_CDROM_MEDIA_BD'])
def test_redumper_data_disc(data_job, tmp_path, monkeypatch, media):
    job, completed = data_job
    label = 'Game $(test); A'
    devices = SimpleNamespace(from_device_file=lambda _context, _path: {media: '1', 'ID_FS_LABEL': label})
    monkeypatch.setattr(job_module.pyudev, 'Context', lambda: object())
    monkeypatch.setattr(job_module.pyudev, 'Devices', devices)
    job_module.Job.parse_udev(job)
    mountpoint = tmp_path / 'mount'
    mountpoint.mkdir()
    job.mountpoint = str(mountpoint)
    job_module.Job.get_disc_type(job, False)
    assert job.disctype == 'data'
    assert job.is_dvd_or_bd is True

    monkeypatch.setitem(cfg.arm_config, 'USE_REDUMPER', True)
    monkeypatch.setattr(utils.shutil, 'which', lambda _name: '/bin/redumper')
    utils.subprocess.run.side_effect = _write_redumper_output
    with patch.object(Path, 'glob', autospec=True, return_value=[Path('sg3')]) as glob, \
            patch.object(utils.os, 'access', return_value=True) as access:
        assert utils.rip_data(job) is True
    glob.assert_called_once_with(Path('/sys/class/block/sr0/device/scsi_generic'), 'sg[0-9]*')
    access.assert_any_call(Path('/dev/sg3'), utils.os.R_OK | utils.os.W_OK)

    raw_dir = tmp_path / 'raw' / label
    expected_cmd = [
        'redumper', 'disc', f'--drive={str(Path("/dev/sg3"))}', '--retries=3',
        f'--image-path={raw_dir}', f'--image-name={label}',
    ]
    run = utils.subprocess.run
    assert run.call_count == 1
    assert run.call_args.args[0] == expected_cmd
    assert run.call_args.kwargs['check'] is True
    assert run.call_args.kwargs['stderr'] is subprocess.STDOUT
    assert 'shell' not in run.call_args.kwargs
    final_dir = completed / label
    assert (final_dir / f'{label}.iso').read_bytes() == b'redumper image'
    assert (final_dir / f'{label}.log').read_bytes() == b'redumper log'
    assert (final_dir / f'{label}.state').read_bytes() == b'redumper state'
    assert not raw_dir.exists()


@pytest.mark.parametrize('kind', ['nonzero', 'empty', 'missing', 'move'])
def test_redumper_failure_keeps_raw(data_job, tmp_path, monkeypatch, kind):
    job, _completed = data_job
    job.is_dvd_or_bd = True
    monkeypatch.setitem(cfg.arm_config, 'USE_REDUMPER', True)
    monkeypatch.setattr(utils, '_redumper_drive', lambda _job: '/dev/sg3')

    def fake_redumper(cmd, *, stdout, stderr, check):
        _write_redumper_output(cmd, iso_contents=b'' if kind == 'empty' else b'partial image',
                               write_iso=kind != 'missing')
        if kind == 'nonzero':
            raise subprocess.CalledProcessError(1, cmd)

    utils.subprocess.run.side_effect = fake_redumper
    if kind == 'move':
        monkeypatch.setattr(utils, 'move_files_main', lambda *_args: False)

    assert utils.rip_data(job) is False

    assert job.status == 'fail'
    assert utils.subprocess.run.call_count == 1
    raw_dir = tmp_path / 'raw' / 'DATA'
    assert (raw_dir / 'DATA.log').read_bytes() == b'redumper log'
    iso = raw_dir / 'DATA.iso'
    if kind == 'missing':
        assert not iso.exists()
    elif kind == 'empty':
        assert iso.read_bytes() == b''
    else:
        assert iso.read_bytes() == b'partial image'
    assert not list((tmp_path / 'completed').glob('**/DATA.iso'))


def test_data_label_path_escape_falls_back_to_safe_name(data_job, tmp_path):
    job, completed = data_job
    job.label = '../escape'

    assert utils.rip_data(job) is True

    assert job.label == 'data-disc'
    assert (completed / 'data-disc' / 'data-disc.iso').read_bytes() == b'new image'
    assert not (tmp_path / 'escape').exists()


def test_failed_dd_removes_partial_image(data_job, tmp_path):
    job, completed = data_job

    def fail(cmd, **kwargs):
        Path(cmd[2][3:]).write_bytes(b'partial')
        raise subprocess.CalledProcessError(1, cmd)

    utils.subprocess.run.side_effect = fail
    assert utils.rip_data(job) is False
    assert job.status == 'fail'
    assert not (tmp_path / 'raw' / 'DATA').exists()
    assert not (completed / 'DATA' / 'DATA.iso').exists()
