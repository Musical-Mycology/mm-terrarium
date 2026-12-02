"""docker/terrarium-dev: the docker run it builds, and every preflight
refusal and warning. Drives the real script against a fake docker
(tests/launcher_fakes.py), so no Docker is needed."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.launcher_fakes import install_fake_docker, install_fake_wslinfo

LAUNCHER = Path(__file__).resolve().parent.parent / "docker" / "terrarium-dev"
IMAGE = "ghcr.io/musical-mycology/terrarium-dev"


@pytest.fixture
def h(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    install_fake_docker(bindir)
    avahi = tmp_path / "avahi"
    avahi.mkdir()
    (avahi / "socket").touch()
    wslg = tmp_path / "wslg"
    wslg.mkdir()
    (wslg / "PulseServer").touch()
    co = tmp_path / "co"
    (co / "control").mkdir(parents=True)
    (co / "terrarium.sh").touch()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    dbus = tmp_path / "dbus.sock"
    dbus.touch()
    env = {
        "PATH": f"{bindir}:/usr/bin:/bin",
        "HOME": str(tmp_path / "home"),
        "TD_CONFIG_DIR": str(tmp_path / "config"),
        "TD_AVAHI_DIR": str(avahi),
        "TD_DBUS_SOCKET": str(dbus),
        "TD_WSLG_DIR": str(wslg),
        "TD_RUNS_DIR": str(tmp_path / "runs"),
        "TD_UNAME": "Linux",
        # A WSL2-like host by default: no AppArmor. Hermetic, whatever the
        # machine running the tests has in /sys.
        "TD_APPARMOR_FLAG": str(tmp_path / "no-apparmor"),
        "FAKE_DOCKER_LOG": str(tmp_path / "docker.log"),
        "FAKE_DOCKER_RM_LOG": str(tmp_path / "docker-rm.log"),
    }
    return SimpleNamespace(tmp=tmp_path, bin=bindir, avahi=avahi, wslg=wslg,
                           co=co.resolve(), elsewhere=elsewhere, dbus=dbus,
                           env=env)


def launch(h, *args, cwd=None, **extra_env):
    env = {**h.env, **extra_env}
    return subprocess.run(["bash", str(LAUNCHER), *args], env=env,
                          cwd=cwd or h.co, capture_output=True, text=True)


def calls(h):
    log = Path(h.env["FAKE_DOCKER_LOG"])
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text().splitlines()]


def run_call(h):
    runs = [c for c in calls(h) if c[:1] == ["run"]]
    assert len(runs) == 1, calls(h)
    return runs[0]


def pairs(argv, flag):
    """Every value following `flag` in argv."""
    return [argv[i + 1] for i, a in enumerate(argv[:-1]) if a == flag]


def test_run_in_checkout_mounts_checkout_and_venv_volume(h):
    r = launch(h, "run", "--room", "TEST")
    assert r.returncode == 0, r.stderr
    argv = run_call(h)
    vols = pairs(argv, "-v")
    assert f"{h.co}:/work" in vols
    assert any(v.startswith("terrarium-venv-") and v.endswith(":/work/.venv")
               for v in vols)
    assert pairs(argv, "-w") == ["/work"]
    assert argv[-4:] == [f"{IMAGE}:main", "run", "--room", "TEST"]


def test_run_outside_checkout_uses_snapshot_and_persists_runs(h):
    r = launch(h, "run", cwd=h.elsewhere)
    assert r.returncode == 0, r.stderr
    argv = run_call(h)
    assert f"{h.env['TD_RUNS_DIR']}:/opt/mm/terrarium/runs" in pairs(argv, "-v")
    assert pairs(argv, "-w") == ["/opt/mm/terrarium"]
    assert not any(v.endswith(":/work") for v in pairs(argv, "-v"))


def test_run_uses_host_network_label_user_and_host_avahi(h):
    launch(h, "run")
    argv = run_call(h)
    assert argv[:3] == ["run", "--rm", "--init"]
    assert pairs(argv, "--network") == ["host"]
    assert pairs(argv, "--label") == ["mm.terrarium-dev=1"]
    assert len(pairs(argv, "--user")) == 1
    assert "HOME=/tmp" in pairs(argv, "-e")
    vols = pairs(argv, "-v")
    assert f"{h.dbus}:/run/dbus/system_bus_socket" in vols
    assert f"{h.avahi}:/run/avahi-daemon" in vols


def test_run_leaves_apparmor_alone_without_it(h):
    # WSL2 (and any Linux without AppArmor): the flag file is absent.
    launch(h, "run")
    assert "--security-opt" not in run_call(h)


def test_run_leaves_apparmor_alone_when_it_is_off(h):
    flag = h.tmp / "apparmor-enabled"
    flag.write_text("N\n")
    launch(h, "run", TD_APPARMOR_FLAG=str(flag))
    assert "--security-opt" not in run_call(h)


def test_run_unconfines_apparmor_so_arco_reaches_avahi(h):
    # Native Ubuntu: docker-default denies system D-Bus, so Arco's Avahi
    # client gets "Access denied" and never advertises.
    flag = h.tmp / "apparmor-enabled"
    flag.write_text("Y\n")
    launch(h, "run", TD_APPARMOR_FLAG=str(flag))
    assert pairs(run_call(h), "--security-opt") == ["apparmor=unconfined"]


def test_test_command_does_not_touch_apparmor(h):
    flag = h.tmp / "apparmor-enabled"
    flag.write_text("Y\n")
    launch(h, "test", TD_APPARMOR_FLAG=str(flag))
    assert "--security-opt" not in run_call(h)


def test_run_wires_wslg_audio(h):
    launch(h, "run")
    argv = run_call(h)
    assert f"{h.wslg}:/mnt/wslg" in pairs(argv, "-v")
    assert "PULSE_SERVER=unix:/mnt/wslg/PulseServer" in pairs(argv, "-e")


def test_run_wires_native_pulse_when_no_wslg(h):
    (h.wslg / "PulseServer").unlink()
    xdg = h.tmp / "xdg"
    (xdg / "pulse").mkdir(parents=True)
    (xdg / "pulse" / "native").touch()
    launch(h, "run", XDG_RUNTIME_DIR=str(xdg))
    argv = run_call(h)
    assert f"{xdg}/pulse/native:/run/pulse/native" in pairs(argv, "-v")
    assert "PULSE_SERVER=unix:/run/pulse/native" in pairs(argv, "-e")


@pytest.fixture
def listener():
    """A local TCP port with something listening, as a PulseAudio server."""
    import socket
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    yield sock.getsockname()[1]
    sock.close()


def test_run_wires_tcp_pulse_ahead_of_wslg(h, listener):
    server = f"tcp:127.0.0.1:{listener}"
    r = launch(h, "run", TD_PULSE_SERVER=server)
    assert r.returncode == 0, r.stderr
    argv = run_call(h)
    assert f"PULSE_SERVER={server}" in pairs(argv, "-e")
    assert not any(":/mnt/wslg" in v for v in pairs(argv, "-v"))
    assert not any("pulse/native" in v for v in pairs(argv, "-v"))


def test_tcp_pulse_refuses_when_nothing_listens(h, listener):
    import socket
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    closed = probe.getsockname()[1]
    probe.close()
    r = launch(h, "run", TD_PULSE_SERVER=f"tcp:127.0.0.1:{closed}")
    assert r.returncode != 0
    assert "nothing is listening" in r.stderr
    assert not [c for c in calls(h) if c[:1] == ["run"]]


@pytest.mark.parametrize("bad", ["unix:/tmp/pulse", "tcp:", "tcp:host:port"])
def test_tcp_pulse_refuses_a_malformed_server(h, bad):
    r = launch(h, "run", TD_PULSE_SERVER=bad)
    assert r.returncode != 0
    assert "TD_PULSE_SERVER" in r.stderr
    assert not [c for c in calls(h) if c[:1] == ["run"]]


def test_headless_ignores_tcp_pulse(h):
    r = launch(h, "--headless", "run", TD_PULSE_SERVER="tcp:127.0.0.1:1")
    assert r.returncode == 0, r.stderr
    assert not any(e.startswith("PULSE_SERVER=")
                   for e in pairs(run_call(h), "-e"))


def test_refuses_without_pulse_and_suggests_headless(h):
    (h.wslg / "PulseServer").unlink()
    r = launch(h, "run")
    assert r.returncode != 0
    assert "pass --headless before the command" in r.stderr
    assert "terrarium-dev --headless run" in r.stderr
    assert not [c for c in calls(h) if c[:1] == ["run"]]


def test_headless_skips_pulse_check_and_audio_mounts(h):
    (h.wslg / "PulseServer").unlink()
    r = launch(h, "--headless", "run")
    assert r.returncode == 0, r.stderr
    argv = run_call(h)
    assert not any("PULSE_SERVER" in e for e in pairs(argv, "-e"))
    assert not any(":/mnt/wslg" in v for v in pairs(argv, "-v"))


def test_refuses_without_avahi_socket_and_names_the_fix(h):
    (h.avahi / "socket").unlink()
    r = launch(h, "run")
    assert r.returncode != 0
    assert "avahi-daemon" in r.stderr and "systemctl enable" in r.stderr


def test_refuses_when_docker_unreachable(h):
    r = launch(h, "run", FAKE_DOCKER_INFO_FAIL="1")
    assert r.returncode != 0
    assert "Docker Engine" in r.stderr and "docker/README.md" in r.stderr


def test_refuses_when_a_stack_is_already_running(h):
    r = launch(h, "run", FAKE_DOCKER_PS="abc123")
    assert r.returncode != 0
    assert "8080" in r.stderr and "8788" in r.stderr and "8772" in r.stderr


def test_shell_ignores_a_running_stack(h):
    r = launch(h, "shell", FAKE_DOCKER_PS="abc123")
    assert r.returncode == 0, r.stderr
    assert run_call(h)[-1] == "shell"


def test_warns_on_wsl_nat(h):
    install_fake_wslinfo(h.bin, "nat")
    r = launch(h, "run")
    assert r.returncode == 0
    assert "NAT" in r.stderr and "mirrored" in r.stderr


def test_no_nat_warning_in_mirrored_mode(h):
    install_fake_wslinfo(h.bin, "mirrored")
    r = launch(h, "run")
    assert "NAT" not in r.stderr


def test_warns_on_macos(h):
    r = launch(h, "--headless", "test", TD_UNAME="Darwin")
    assert r.returncode == 0
    assert "amd64" in r.stderr


def test_tag_flag_selects_image(h):
    launch(h, "--tag", "v2026-10-01", "run")
    assert f"{IMAGE}:v2026-10-01" in run_call(h)


def test_use_saves_default_tag(h):
    assert launch(h, "use", "sha-abc1234").returncode == 0
    launch(h, "run")
    assert f"{IMAGE}:sha-abc1234" in run_call(h)


def test_explicit_tag_beats_saved_tag(h):
    launch(h, "use", "sha-abc1234")
    launch(h, "--tag", "local", "run")
    assert f"{IMAGE}:local" in run_call(h)


def test_test_command_runs_without_host_network_or_label(h):
    (h.avahi / "socket").unlink()
    (h.wslg / "PulseServer").unlink()
    r = launch(h, "test")
    assert r.returncode == 0, r.stderr
    argv = run_call(h)
    assert "--network" not in argv and "--label" not in argv
    assert argv[-1] == "test"


def test_selfcheck_runs_the_image_hermetically(h):
    r = launch(h, "selfcheck")
    assert r.returncode == 0, r.stderr
    assert run_call(h) == ["run", "--rm", f"{IMAGE}:main", "selfcheck"]


def test_checkout_flag_refuses_a_non_checkout(h):
    r = launch(h, "--checkout", str(h.elsewhere), "run")
    assert r.returncode != 0
    assert "not an mm-terrarium checkout" in r.stderr


def test_checkout_flag_mounts_that_checkout(h):
    r = launch(h, "--checkout", str(h.co), "run", cwd=h.elsewhere)
    assert r.returncode == 0, r.stderr
    assert f"{h.co}:/work" in pairs(run_call(h), "-v")


def test_unknown_command_fails(h):
    r = launch(h, "bogus")
    assert r.returncode != 0
    assert "unknown command: bogus" in r.stderr


def _vol_name(h):
    argv = run_call(h)
    return next(v.split(":")[0] for v in pairs(argv, "-v")
                if v.endswith(":/work/.venv"))


def test_creates_labelled_venv_volume_when_missing(h):
    r = launch(h, "run")
    assert r.returncode == 0, r.stderr
    vol = _vol_name(h)
    creates = [c for c in calls(h) if c[:2] == ["volume", "create"]]
    assert creates == [["volume", "create",
                        "--label", "mm.terrarium-dev.venv=1",
                        "--label", "mm.terrarium-dev.image=sha256:cur", vol]]


def test_keeps_venv_volume_stamped_with_current_image(h):
    launch(h, "run")                       # learn the volume name
    vol = _vol_name(h)
    Path(h.env["FAKE_DOCKER_LOG"]).unlink()
    launch(h, "run", FAKE_DOCKER_VOLUMES=f"{vol}=sha256:cur")
    assert not [c for c in calls(h) if c[:2] in (["volume", "create"],
                                                 ["volume", "rm"])]


def test_recreates_venv_volume_from_an_older_image(h):
    launch(h, "run")
    vol = _vol_name(h)
    Path(h.env["FAKE_DOCKER_LOG"]).unlink()
    launch(h, "run", FAKE_DOCKER_VOLUMES=f"{vol}=sha256:old")
    ops = [c[:2] for c in calls(h) if c[:1] == ["volume"]]
    assert ["volume", "rm"] in ops and ["volume", "create"] in ops
    assert ops.index(["volume", "rm"]) < ops.index(["volume", "create"])


def test_snapshot_mode_touches_no_volume(h):
    launch(h, "run", cwd=h.elsewhere)
    assert not [c for c in calls(h) if c[:1] == ["volume"]]


def test_update_pulls_then_prunes_volumes_from_other_images(h):
    r = launch(h, "update",
               FAKE_DOCKER_VOLUMES="terrarium-venv-1=sha256:old,terrarium-venv-2=sha256:cur")
    assert r.returncode == 0, r.stderr
    c = calls(h)
    assert ["pull", f"{IMAGE}:main"] in c
    rms = [x for x in c if x[:2] == ["volume", "rm"]]
    assert rms == [["volume", "rm", "terrarium-venv-1"]]


def test_refuses_to_mount_in_use_venv_volume(h):
    launch(h, "run")
    vol = _vol_name(h)
    Path(h.env["FAKE_DOCKER_LOG"]).unlink()
    r = launch(h, "run", FAKE_DOCKER_VOLUMES=f"{vol}=sha256:old",
               FAKE_DOCKER_RM_FAIL="1")
    assert r.returncode != 0
    assert "still in use" in r.stderr
    assert "docker ps -a --filter volume=" in r.stderr
    assert not [c for c in calls(h) if c[:2] == ["volume", "create"]]
    assert not [c for c in calls(h) if c[:1] == ["run"]]


def test_pull_failure_with_helpful_message(h):
    Path(h.env["FAKE_DOCKER_LOG"]).unlink(missing_ok=True)
    r = launch(h, "run", FAKE_DOCKER_IMAGE_ID="",
               FAKE_DOCKER_PULL_FAIL="1")
    assert r.returncode != 0
    assert "could not pull" in r.stderr
    assert "check your network" in r.stderr
    assert "terrarium-dev use TAG" in r.stderr


def test_empty_image_id_after_pull_raises_error(h):
    Path(h.env["FAKE_DOCKER_LOG"]).unlink(missing_ok=True)
    r = launch(h, "run", FAKE_DOCKER_IMAGE_ID="")
    assert r.returncode != 0
    assert "cannot read the image id" in r.stderr


def test_refuses_without_dbus_socket_and_names_the_fix(h):
    h.dbus.unlink()
    for cmd in ("run", "smoke", "shell"):
        r = launch(h, cmd)
        assert r.returncode != 0, cmd
        assert "D-Bus socket" in r.stderr and "systemctl enable" in r.stderr
    assert not [c for c in calls(h) if c[:1] == ["run"]]


def test_precreates_missing_venv_dir_in_checkout(h):
    assert not (h.co / ".venv").exists()
    r = launch(h, "run")
    assert r.returncode == 0, r.stderr
    assert (h.co / ".venv").is_dir()


def test_leaves_a_venv_symlink_untouched(h):
    target = h.tmp / "real-venv"
    target.mkdir()
    (h.co / ".venv").symlink_to(target)
    r = launch(h, "run")
    assert r.returncode == 0, r.stderr
    assert (h.co / ".venv").is_symlink()
    assert list(target.iterdir()) == []


def test_leaves_a_dangling_venv_symlink_untouched(h):
    (h.co / ".venv").symlink_to(h.tmp / "nowhere")
    r = launch(h, "run")
    assert r.returncode == 0, r.stderr
    assert (h.co / ".venv").is_symlink()


def test_clean_refuses_while_a_stack_is_live(h):
    r = launch(h, "clean", FAKE_DOCKER_PS="abc123 def456")
    assert r.returncode != 0
    assert "abc123" in r.stderr and "def456" in r.stderr
    assert "docker stop" in r.stderr
    assert not [c for c in calls(h) if c[:1] == ["run"]]


def test_clean_runs_when_no_stack_is_live(h):
    r = launch(h, "clean")
    assert r.returncode == 0, r.stderr
    assert run_call(h)[-1] == "clean"


def test_update_pull_failure_names_the_fix(h):
    r = launch(h, "update", FAKE_DOCKER_PULL_FAIL="1")
    assert r.returncode != 0
    assert "could not pull" in r.stderr
    assert "terrarium-dev use TAG" in r.stderr
