"""harness/run_stack.py: the supervisor, driven entirely against fake
children so it stays in the offline suite."""
from __future__ import annotations

import io
import signal
import time

import pytest

from control.arco_process import FakePopen
from harness import markers
from harness.run_stack import (PARENT_GONE, StackConfig, _dead_child,
                               _failed_marker, _hold, control_command,
                               device_command, parse_args, run)


class ScriptedPopen(FakePopen):
    """A FakePopen whose children also SPEAK. Boundary rule 5 again: the
    real Popen we pass stdout=PIPE hands back an object with a readable
    .stdout, and a double without one would let every test pass while the
    runner's entire readiness path went unexercised."""

    def __init__(self, scripts, *, ignores=()):
        super().__init__(ignores=ignores)
        self._scripts = list(scripts)
        self.children: list[FakePopen] = []

    def __call__(self, command, **kwargs):
        child = FakePopen(ignores=self._ignores)
        child(command, **kwargs)
        text = self._scripts.pop(0) if self._scripts else ""
        child.stdout = io.StringIO(text)
        self.commands.append(command)
        self.kwargs = kwargs
        self.children.append(child)
        return child


def _cfg(tmp_path, **kwargs):
    return StackConfig(arco_command="/bin/true", log_dir=str(tmp_path),
                       echo=False, seconds=0.0, **kwargs)


_CONTROL_OK = (f"{markers.CONTROL_ROOM_LOADED} TEST\n"
               f"{markers.CONTROL_TRANSPORT_READY} 'arco'\n"
               f"{markers.CONTROL_SETUP_HOLD} for 20s\n")
_DEVICE_OK = (f"{markers.DEVICE_CLOCK_SYNCED} 12.345\n"
              f"{markers.ROLE_GRANTED} ie1 scored player\n")


def test_a_clean_run_reports_success(tmp_path):
    popen = ScriptedPopen([_CONTROL_OK, _DEVICE_OK])
    result = run(_cfg(tmp_path), popen=popen, sleep=lambda _s: None)

    assert result.ok is True
    assert result.stage == "complete"


class _CrashingControlPopen(ScriptedPopen):
    """Models a Control that has already exited (crashed, or reaped dead)
    by the time the runner's hold loop looks at it -- the exact scenario
    the final review verified live: with a fake `control` child marked
    exited, run() still returned ok=True, stage="complete". Marking the
    child dead at construction time, rather than trying to time a crash
    mid-hold, keeps this deterministic: readiness still passes off the
    scripted stdout (readiness never inspects process state), so this only
    exercises the hold's own polling."""

    def __call__(self, command, **kwargs):
        child = super().__call__(command, **kwargs)
        if "harness.terrarium_boot" in command:
            child.returncode = 1
        return child


def test_a_crashed_child_fails_the_hold_instead_of_reporting_success(
        tmp_path):
    """Design spec section 3.4 promises --ci "exits non-zero on any unmet
    marker or non-zero child exit". Before this fix, _hold took a
    `control` ProcTee parameter and never read it, and nothing else polled
    any child's exit status during the hold, so this stayed ok=True,
    stage="complete" even with Control already dead.

    A finite, growing tick list rather than a constant clock: the old,
    unfixed _hold only ever watched clock() against the deadline, so a
    constant clock combined with a no-op sleep spun forever with this
    test's crashed-but-never-detected child -- confirmed by hand, and
    exactly the failure mode a committed regression test must not itself
    be vulnerable to. This list is generous enough that the FIXED code
    (which returns on the very first _dead_child check, before the
    deadline is even relevant) never comes close to exhausting it, while
    an unfixed _hold still terminates once the clock outruns cfg.seconds.

    Real time.sleep, not a no-op: this run has to win FOUR readiness
    races (control-ready, control-setup, device-sync, device-join) before
    it ever reaches _hold, and test_a_device_that_never_syncs_fails_
    bounded_and_names_the_defect (above) already measured that a no-op
    sleep never yields the GIL, needing a median ~170,000 busy-loop
    iterations for the reader thread to be scheduled at all -- no fixed
    tick list survives that. A real time.sleep yields every time.
    """
    popen = _CrashingControlPopen([_CONTROL_OK, _DEVICE_OK])
    cfg = StackConfig(arco_command="/bin/true", log_dir=str(tmp_path),
                      echo=False, seconds=5.0)
    ticks = iter([0.0] * 20 + [1_000_000.0 * (i + 1) for i in range(30)])
    result = run(cfg, popen=popen, clock=lambda: next(ticks),
                 sleep=time.sleep)

    assert result.ok is False
    assert result.stage == "child-exited"
    assert "control" in result.detail


def test_control_is_spawned_before_any_device(tmp_path):
    """A device that joins before registration opens is refused outright:
    TestBit's `player` is a SCORED role and RegistrationState.join()
    refuses those once RUNNING."""
    popen = ScriptedPopen([_CONTROL_OK, _DEVICE_OK])
    run(_cfg(tmp_path), popen=popen, sleep=lambda _s: None)

    assert "harness.terrarium_boot" in popen.commands[0]
    assert "harness.o2_shroom" in popen.commands[1]


def test_devices_are_stopped_before_control(tmp_path):
    """The ordering this whole slice exists for, at the runner's layer:
    every o2lite client stops before the process that owns the hub."""
    order = []

    class _RecordingPopen(ScriptedPopen):
        def __call__(self, command, **kwargs):
            child = super().__call__(command, **kwargs)
            label = "control" if "harness.terrarium_boot" in command else "device"
            original = child.send_signal

            def send_signal(sig, _label=label, _orig=original):
                if child.returncode is None:
                    order.append(_label)
                _orig(sig)

            child.send_signal = send_signal
            return child

    popen = _RecordingPopen([_CONTROL_OK, _DEVICE_OK])
    run(_cfg(tmp_path), popen=popen, sleep=lambda _s: None)

    assert order == ["device", "control"]


def test_children_are_spawned_in_their_own_session(tmp_path):
    """Without start_new_session, Ctrl-C in an interactive terminal is
    delivered to the whole foreground process group at once, every child
    gets SIGINT simultaneously, and the runner has no ordering left to
    enforce."""
    popen = ScriptedPopen([_CONTROL_OK, _DEVICE_OK])
    run(_cfg(tmp_path), popen=popen, sleep=lambda _s: None)

    for child in popen.children:
        assert child.kwargs["start_new_session"] is True


def test_a_device_carries_exit_with_parent(tmp_path):
    """A SIGKILLed runner would otherwise leave ie1 claimed on the hub, and
    the next run's own ie1 is refused by O2 silently."""
    popen = ScriptedPopen([_CONTROL_OK, _DEVICE_OK])
    run(_cfg(tmp_path), popen=popen, sleep=lambda _s: None, getpid=lambda: 4242)

    assert "--exit-with-parent" in popen.commands[1]
    assert "4242" in popen.commands[1]


def test_control_carries_exit_with_parent(tmp_path):
    """Symmetric with the device flag above, and for the same reason one
    layer up: terrarium_boot -- and through it Arco and the Room
    simulator -- must not outlive a SIGKILLed or OOM-killed run_stack
    un-signalled in their own session. See F5 in the final review."""
    popen = ScriptedPopen([_CONTROL_OK, _DEVICE_OK])
    run(_cfg(tmp_path), popen=popen, sleep=lambda _s: None, getpid=lambda: 4242)

    assert "--exit-with-parent" in popen.commands[0]
    assert "4242" in popen.commands[0]


def test_control_never_becoming_ready_fails_bounded(tmp_path):
    popen = ScriptedPopen(["nothing useful\n"])
    ticks = iter([0.0] + [1000.0] * 20)
    result = run(_cfg(tmp_path), popen=popen, clock=lambda: next(ticks),
                 sleep=lambda _s: None)

    assert result.ok is False
    assert result.stage == "control-room-loaded"


def test_a_device_that_never_syncs_fails_bounded_and_names_the_defect(tmp_path):
    """The documented upstream clock-sync defect. The runner cannot fix it;
    it must not hang on it, and it must point at o2debug.log, which tells
    the two documented symptoms apart.

    This test needs Control's stage to succeed for real (ProcTee's reader
    thread has to actually win a race against this test's busy-poll loop)
    and the device stage to fail via the scripted clock, in the same run.
    A no-op sleep defeats the first half: measured directly against
    ProcTee.wait_for, a `sleep=lambda _s: None` busy loop needs a MEDIAN of
    ~170,000 and a MAX of ~347,000 clock() calls across 300 trials before
    the reader thread gets scheduled at all, because nothing in the loop
    ever yields the GIL. No fixed list of scripted ticks can absorb that,
    and short lists (the 3 zeros first tried here) fail outright -- the
    control-ready stage loses the race almost every time and the test
    fails with stage == 'control-ready' instead of 'device-sync'. A real
    `time.sleep` yields the GIL on every poll, and the same measurement
    shows the reader thread then wins within exactly 2 calls, every time
    (300/300 trials). The 10 zeros of headroom below is 5x that, verified
    empirically at 300/300 successful runs; the growing tail after it
    means that however many of the 10 get consumed, the next few ticks
    still blow well past any of this run's timeouts rather than sitting
    flat at a value the deadline could out-crawl.
    """
    popen = ScriptedPopen([_CONTROL_OK, "watch at http://x\n"])
    ticks = iter([0.0] * 10 + [1_000_000.0 * (i + 1) for i in range(30)])
    result = run(_cfg(tmp_path), popen=popen, clock=lambda: next(ticks),
                 sleep=time.sleep)

    assert result.ok is False
    assert result.stage == "device-sync"
    assert "o2debug.log" in result.detail


def test_a_deny_is_informational_and_the_run_waits_for_the_jam_role(
        tmp_path):
    """An over-cap device is denied and becomes jam at start (spec
    2026-10-01 section 5.7): the deny must not fail the run."""
    popen = ScriptedPopen([_CONTROL_OK,
                           f"{markers.DEVICE_CLOCK_SYNCED} 1.0\n"
                           f"{markers.DEVICE_JOIN_DENIED} scored full (hint)\n"
                           f"{markers.ROLE_GRANTED} ie1 jam jammer\n"])
    result = run(_cfg(tmp_path), popen=popen, sleep=lambda _s: None)

    assert result.ok is True


def test_a_service_conflict_fails_immediately(tmp_path):
    popen = ScriptedPopen([_CONTROL_OK,
                           f"{markers.DEVICE_CLOCK_SYNCED} 1.0\n"
                           f"{markers.DEVICE_SERVICE_CONFLICT} 'ie1' is taken\n"])
    result = run(_cfg(tmp_path), popen=popen, sleep=lambda _s: None)

    assert result.ok is False
    assert result.stage == "device-join"


def test_a_marker_added_to_failure_markers_without_a_remedy_fails_loud(
        monkeypatch):
    """_failed_marker used to hand-check markers.DEVICE_JOIN_DENIED and
    markers.DEVICE_SERVICE_CONFLICT by value. A third marker landing in
    markers.FAILURE_MARKERS -- the dict that exists to be the single
    source of truth -- would have silently done nothing, regressing every
    device-join wait back to the full cfg.join_timeout: the exact bug
    class _wait_for_marker was already fixed for once on this branch, one
    level up.

    Now _failed_marker iterates markers.FAILURE_MARKERS itself, so a new
    entry with no matching message in _FAILURE_REMEDIES fails LOUD
    (KeyError) the moment a tee reports seeing it, instead of quietly
    falling through to None. monkeypatch.setitem mutates the real dict in
    place and restores it after the test, so this exercises the exact
    object _failed_marker reads."""
    monkeypatch.setitem(markers.FAILURE_MARKERS, "DEVICE_NEW_FAILURE",
                        "SOMETHING NEW WENT WRONG:")

    class _FakeTee:
        name = "ie1"

        def seen(self, marker):
            return marker == "SOMETHING NEW WENT WRONG:"

    with pytest.raises(KeyError):
        _failed_marker(_FakeTee())


def test_device_watch_list_includes_every_failure_marker():
    """The other half of the same fix: a marker only reaches
    _failed_marker's tee.seen() check at all if the device's ProcTee was
    told to watch for it at spawn time. Deriving the watch list from
    markers.FAILURE_MARKERS (see _watch_list) closes that, rather than
    leaving a second hand-maintained list that could drift from the
    first."""
    from harness.run_stack import _watch_list

    watch = _watch_list("DEVICE_")
    for marker in markers.FAILURE_MARKERS.values():
        assert marker in watch


def test_teardown_still_runs_when_a_stage_fails(tmp_path):
    popen = ScriptedPopen(["nothing useful\n"])
    ticks = iter([0.0] + [1000.0] * 20)
    run(_cfg(tmp_path), popen=popen, clock=lambda: next(ticks),
        sleep=lambda _s: None)

    assert popen.children[0].signals == [signal.SIGTERM]


def test_control_command_carries_the_flags_a_headless_run_needs(tmp_path):
    """--arco-pty because a piped-stdio Popen cannot open /dev/tty;
    --arco-settle-seconds and --arco-ready-timeout because the FIRST probe
    against a cold Arco once took ~18s (predates the PR #164 pty
    drain thread; now ~2.6s on WSL, likely the pty stall) and a failed probe sends a SECOND
    /host/clear that can leave arco.output None."""
    command = control_command(_cfg(tmp_path), 99)

    assert "--transport" not in command
    assert "--arco-pty" in command
    assert "--arco-log" in command
    assert "--arco-settle-seconds" in command
    assert "--arco-ready-timeout" in command
    assert "--setup-seconds" in command
    assert "-u" in command


def test_device_command_carries_samples_out_and_no_join_retry(tmp_path):
    """--join-retry went with /game/join (retired in contract v3)."""
    command = device_command(_cfg(tmp_path, node="TEST_PLAYER_NODE"), 1, 99)

    assert "--join-retry" not in command
    assert "--samples-out" in command
    assert "--control-horizon" in command
    assert "ie1" in command
    assert "TEST_PLAYER_NODE" in command


def test_device_command_uses_the_configs_node_verbatim(tmp_path):
    """Node derivation from the Bit manifest happens once, in
    config_from_args (BitRegistry.resolve_config(...).join_node()) -- by
    the time device_command runs, cfg.node is already the resolved value,
    and this function just forwards it."""
    command = device_command(_cfg(tmp_path, node="SOME_OTHER_NODE"), 1, 99)

    assert command[command.index("--node") + 1] == "SOME_OTHER_NODE"


def test_device_command_passes_instrument_and_manual(tmp_path):
    command = device_command(
        _cfg(tmp_path, node="N", device_instrument="tuneshroom",
             manual_devices=True), 1, 99)
    assert command[command.index("--instrument") + 1] == "tuneshroom"
    assert "--manual" in command
    default = device_command(_cfg(tmp_path, node="N"), 1, 99)
    assert "--instrument" not in default
    assert "--manual" not in default


def test_device_command_omits_persist_when_opted_out(tmp_path):
    command = device_command(
        _cfg(tmp_path, node="TEST_PLAYER_NODE", persist_shrooms=False), 1, 99)

    assert "--persist" not in command


def test_device_command_forwards_persist_shrooms(tmp_path):
    command = device_command(
        _cfg(tmp_path, node="TEST_PLAYER_NODE", persist_shrooms=True), 1, 99)

    assert "--persist" in command


def test_persist_is_the_default_and_opt_out_works():
    from harness.run_stack import parse_args
    assert parse_args([]).persist_shrooms is True
    assert parse_args(["--no-persist-shrooms"]).persist_shrooms is False


def test_device_command_forwards_persist_by_default(tmp_path):
    from harness.run_stack import StackConfig, device_command
    cfg = StackConfig(log_dir=str(tmp_path))
    cmd = device_command(cfg, 1, 123)
    assert "--persist" in cmd


def test_no_round_respawn_machinery_remains():
    import harness.run_stack as rs
    import inspect
    src = inspect.getsource(rs)
    assert "spawn_round_devices" not in src
    assert "-r{" not in src and "ie1-r2" not in src


def test_more_than_one_device_gets_distinct_dev_names(tmp_path):
    popen = ScriptedPopen([_CONTROL_OK, _DEVICE_OK, _DEVICE_OK])
    run(_cfg(tmp_path, devices=2), popen=popen, sleep=lambda _s: None)

    assert "ie1" in popen.commands[1]
    assert "ie2" in popen.commands[2]


def test_ci_mode_turns_echo_off_and_bounds_the_run():
    """One code path, two configurations: CI is the same machinery with the
    terminal echo off and a duration that ends the run."""
    from harness.run_stack import config_from_args, parse_args

    cfg = config_from_args(parse_args(["--ci", "--seconds", "30"]))

    assert cfg.echo is False
    assert cfg.seconds == 30.0


def test_interactive_mode_echoes_and_holds_by_default():
    from harness.run_stack import config_from_args, parse_args

    cfg = config_from_args(parse_args([]))

    assert cfg.echo is True
    assert cfg.seconds is None


def test_ci_mode_requires_a_duration():
    """An unbounded CI run is a hung CI job."""
    from harness.run_stack import config_from_args, parse_args

    cfg = config_from_args(parse_args(["--ci"]))

    assert cfg.seconds is not None


def test_the_failure_summary_names_the_stage_and_points_at_a_log(tmp_path):
    from harness.run_stack import RunResult, format_failure

    log = tmp_path / "ie1.log"
    log.write_text("first\nsecond\nthird\n")
    result = RunResult(False, "device-sync", "never synced",
                       {"ie1": str(log)})

    summary = format_failure(result)

    assert "device-sync" in summary
    assert "never synced" in summary
    assert str(log) in summary
    assert "third" in summary       # the tail is quoted, not just referenced


def test_the_failure_summary_survives_a_missing_log(tmp_path):
    """A stage can fail before its log has any content, and the summary
    must still be the thing that explains the run."""
    from harness.run_stack import RunResult, format_failure

    result = RunResult(False, "control-ready", "never came up",
                       {"control": str(tmp_path / "absent.log")})

    assert "control-ready" in format_failure(result)


def test_the_failure_summary_points_at_the_failing_device_not_the_last_one(
        tmp_path):
    """Both devices are spawned (and so both logged) before either is
    waited on, so by the time ie1 fails to sync, result.logs already
    holds ie2's path too, inserted after ie1's. The summary has to name
    ie1's log -- the one that actually failed -- not whichever log
    happens to have been inserted last."""
    from harness.run_stack import RunResult, format_failure

    ie1_log = tmp_path / "ie1.log"
    ie1_log.write_text("ie1 line\n")
    ie2_log = tmp_path / "ie2.log"
    ie2_log.write_text("ie2 line\n")
    result = RunResult(False, "device-sync", "ie1 never clock-synced.",
                       {"control": str(tmp_path / "control.log"),
                        "ie1": str(ie1_log), "ie2": str(ie2_log)})

    summary = format_failure(result)

    # Both paths are listed (every log is), but only ie1's CONTENT -- the
    # quoted tail -- may appear, because ie1 is the one that failed.
    assert "ie1 line" in summary
    assert "ie2 line" not in summary


def test_the_setup_window_clears_a_measured_device_cold_start():
    """A live run on 2026-08-14 measured device cold start at about 22s:
    Control connected at O2time 7.806 and the device clock-synced at 30.04.
    run_stack spawns devices only AFTER Control reports SETUP, so that whole
    cold start burns the window. At the old 20s default the window closed
    first and the device was refused -- `player` is a scored role, and
    RegistrationState.join() refuses scored roles once RUNNING.

    Asserted on both declaration sites, because the dataclass default and
    the argparse default are separate and only the argparse one reaches a
    CLI run."""
    from harness.run_stack import StackConfig, config_from_args, parse_args

    measured_cold_start = 22.0

    assert StackConfig(log_dir="x").setup_seconds > measured_cold_start
    assert config_from_args(parse_args([])).setup_seconds > measured_cold_start


def test_control_command_omits_console_port_by_default():
    from harness.run_stack import StackConfig, control_command
    cfg = StackConfig(log_dir="/tmp/x")
    assert "--console-port" not in control_command(cfg, ppid=1)


def test_control_command_passes_console_port_when_set():
    from harness.run_stack import StackConfig, control_command
    cfg = StackConfig(log_dir="/tmp/x", console_port=8772)
    cmd = control_command(cfg, ppid=1)
    assert "--console-port" in cmd
    assert cmd[cmd.index("--console-port") + 1] == "8772"


def test_console_port_defaults_to_none():
    from harness.run_stack import StackConfig
    assert StackConfig(log_dir="/tmp/x").console_port is None


def test_control_command_defaults_room_type_to_test():
    from harness.run_stack import StackConfig, control_command
    cfg = StackConfig(log_dir="/tmp/x")
    cmd = control_command(cfg, ppid=1)
    assert cmd[cmd.index("--room") + 1] == "TEST"


def test_control_command_passes_room_type_when_set():
    from harness.run_stack import StackConfig, control_command
    cfg = StackConfig(log_dir="/tmp/x", room_type="DEMO")
    cmd = control_command(cfg, ppid=1)
    assert cmd[cmd.index("--room") + 1] == "DEMO"


def test_config_from_args_forwards_room_type():
    from harness.run_stack import config_from_args, parse_args
    args = parse_args(["--room", "DEMO"])
    assert config_from_args(args).room_type == "DEMO"


def test_config_is_none_by_default():
    from harness.run_stack import StackConfig
    assert StackConfig(log_dir="/tmp/x").config is None


def test_control_command_omits_config_by_default():
    from harness.run_stack import StackConfig, control_command
    cfg = StackConfig(log_dir="/tmp/x")
    cmd = control_command(cfg, ppid=1)
    assert "--config" not in cmd


def test_control_command_passes_config_when_set():
    from harness.run_stack import StackConfig, control_command
    cfg = StackConfig(log_dir="/tmp/x", config="venue.toml")
    cmd = control_command(cfg, ppid=1)
    assert cmd[cmd.index("--config") + 1] == "venue.toml"


def test_config_from_args_forwards_config_path():
    from control.bit_registry import BitRegistry
    from harness.run_stack import config_from_args, parse_args
    args = parse_args(["--config", "venue.toml"])
    # --config here names a venue TOML that config_from_args forwards
    # verbatim to terrarium_boot's own --config; it need not exist in this
    # process, since a registry is supplied explicitly rather than
    # discovered from it (discover_registry() is what loads it for real).
    assert config_from_args(
        args, registry=BitRegistry.discover()).config == "venue.toml"


def test_control_command_defaults_bit_to_test_bit():
    from harness.run_stack import StackConfig, control_command
    cfg = StackConfig(log_dir="/tmp/x")
    cmd = control_command(cfg, ppid=1)
    assert cmd[cmd.index("--bit") + 1] == "TestBit"


def test_control_command_passes_bit_when_set():
    from harness.run_stack import StackConfig, control_command
    cfg = StackConfig(log_dir="/tmp/x", bit="MetronomeBit")
    cmd = control_command(cfg, ppid=1)
    assert cmd[cmd.index("--bit") + 1] == "MetronomeBit"


def test_config_from_args_forwards_bit(metronome_enabled_registry):
    from harness.run_stack import config_from_args, parse_args
    args = parse_args(["--bit", "MetronomeBit"])
    assert config_from_args(
        args, registry=metronome_enabled_registry).bit == "MetronomeBit"


def test_config_from_args_defaults_bit_to_test_bit():
    from harness.run_stack import config_from_args, parse_args
    args = parse_args([])
    assert config_from_args(args).bit == "TestBit"


def test_config_from_args_derives_node_from_test_bit_manifest():
    """No --node and the default Bit (TestBit): the node comes from
    bits/test/bit.toml's launch.default_join_role ("player") resolved
    against launch.nodes, via BitConfig.join_node()."""
    from harness.run_stack import config_from_args, parse_args
    args = parse_args([])
    assert config_from_args(args).node == "TEST_PLAYER_NODE"


def test_config_from_args_derives_node_from_metronome_bit_manifest(
        metronome_enabled_registry):
    """bits/metronome/bit.toml's launch.nodes maps player -> METRO_PLAYER_NODE
    and default_join_role is "player", so join_node() resolves it without
    any --node."""
    from harness.run_stack import config_from_args, parse_args
    args = parse_args(["--bit", "MetronomeBit"])
    assert config_from_args(
        args, registry=metronome_enabled_registry).node == "METRO_PLAYER_NODE"


def test_config_from_args_forwards_node():
    from harness.run_stack import config_from_args, parse_args
    args = parse_args(["--node", "SOME_OTHER_NODE"])
    assert config_from_args(args).node == "SOME_OTHER_NODE"


def test_config_from_args_devices_defaults_from_metronome_bit_manifest(
        metronome_enabled_registry):
    """bits/metronome/bit.toml's launch.default_devices is 0."""
    from harness.run_stack import config_from_args, parse_args
    args = parse_args(["--bit", "MetronomeBit"])
    assert config_from_args(
        args, registry=metronome_enabled_registry).devices == 0


def test_config_from_args_devices_defaults_from_test_bit_manifest():
    from harness.run_stack import config_from_args, parse_args
    args = parse_args([])
    assert config_from_args(args).devices == 1


def test_config_from_args_forwards_explicit_devices_over_the_manifest(
        metronome_enabled_registry):
    from harness.run_stack import config_from_args, parse_args
    args = parse_args(["--bit", "MetronomeBit", "--devices", "5"])
    assert config_from_args(
        args, registry=metronome_enabled_registry).devices == 5


def test_config_from_args_room_type_defaults_from_metronome_bit_manifest(
        metronome_enabled_registry):
    """bits/metronome/bit.toml's launch.default_room_type is MIDITEST."""
    from harness.run_stack import config_from_args, parse_args
    args = parse_args(["--bit", "MetronomeBit"])
    assert config_from_args(
        args, registry=metronome_enabled_registry).room_type == "MIDITEST"


def test_config_from_args_forwards_explicit_room_type_over_the_manifest(
        metronome_enabled_registry):
    from harness.run_stack import config_from_args, parse_args
    args = parse_args(["--bit", "MetronomeBit", "--room", "TEST"])
    assert config_from_args(
        args, registry=metronome_enabled_registry).room_type == "TEST"


def test_ci_bound_uses_the_forwarded_setup_seconds_when_it_exceeds_the_manifest():
    """--ci with no --seconds and no --setup-seconds: --setup-seconds keeps
    its own 90s default (the controller ruling -- it is forwarded to
    terrarium_boot unchanged regardless of the manifest), and that is what
    actually governs how long Control holds SETUP. bits/test/bit.toml's
    launch.setup_seconds is 0, so deriving the bound from the manifest
    alone (0+45+15=60) would undercut the real 90s hold -- the bound must
    be max(0, 90) + 45 + 15 = 150."""
    from harness.run_stack import config_from_args, parse_args
    args = parse_args(["--ci"])
    assert config_from_args(args).seconds == 90.0 + 45.0 + 15.0


def _admin_bit_registry(tmp_path):
    """A registry holding one manifest-only AdminBit: admin start, setup 20 s,
    expected run 30 s. No shipped Bit starts on an admin hit since
    MetronomeBit 2.0.0, and config_from_args reads only the manifest."""
    from control.bit_registry import BitRegistry
    pkg = tmp_path / "adminbits" / "admin"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "bit.toml").write_text(
        '[bit]\nname = "AdminBit"\nentry = "m:C"\nrequires_terrarium_api = 1\n'
        '[launch]\nsetup_seconds = 20\nexpected_run_seconds = 30\n'
        'default_join_role = "player"\n'
        '[launch.nodes]\nplayer = "ADMIN_PLAYER_NODE"\n'
        '[start]\nwhen = "admin"\nkey = "admin-dev"\n')
    return BitRegistry.scan((tmp_path / "adminbits",))


def test_ci_bound_uses_an_explicit_setup_seconds_when_it_exceeds_the_manifest(
        tmp_path):
    """An explicit --setup-seconds still wins the max() over the
    manifest's own (here larger) setup_seconds is NOT the point here --
    AdminBit's manifest setup_seconds is 20, so an explicit
    --setup-seconds 5 is smaller than the manifest and must NOT shrink the
    bound below what the manifest itself needs: max(20, 5) + 30 + 15 = 65."""
    from harness.run_stack import config_from_args, parse_args
    args = parse_args(["--ci", "--bit", "AdminBit", "--setup-seconds", "5"])
    assert config_from_args(
        args, registry=_admin_bit_registry(tmp_path)).seconds == 20.0 + 30.0 + 15.0


def test_ci_bound_uses_the_larger_of_manifest_and_forwarded_setup_seconds(
        tmp_path):
    """AdminBit's manifest setup_seconds (20) is smaller than the
    forwarded --setup-seconds default (90), so the bound must use 90:
    max(20, 90) + 30 + 15 = 135 (30 is AdminBit's expected_run_seconds)."""
    from harness.run_stack import config_from_args, parse_args
    args = parse_args(["--ci", "--bit", "AdminBit"])
    assert config_from_args(
        args, registry=_admin_bit_registry(tmp_path)).seconds == 90.0 + 30.0 + 15.0


def test_ci_bound_falls_back_to_45s_when_the_manifest_has_no_expected_run_seconds():
    """bits/test/bit.toml sets no launch.expected_run_seconds, so the bound
    falls back to the historical 45s default; setup contributes the
    forwarded --setup-seconds default (90, larger than the manifest's 0),
    plus the 15s grace: 90+45+15=150."""
    from harness.run_stack import config_from_args, parse_args
    args = parse_args(["--ci"])
    assert config_from_args(args).seconds == 90.0 + 45.0 + 15.0


def test_ci_bound_with_an_explicit_setup_seconds_that_exceeds_the_manifest():
    """An explicit --setup-seconds larger than TestBit's manifest
    setup_seconds (0): max(0, 5) + 45 + 15 = 65."""
    from harness.run_stack import config_from_args, parse_args
    args = parse_args(["--ci", "--setup-seconds", "5"])
    assert config_from_args(args).seconds == 5.0 + 45.0 + 15.0


def test_ci_bound_is_overridden_by_an_explicit_seconds(metronome_enabled_registry):
    from harness.run_stack import config_from_args, parse_args
    args = parse_args(["--ci", "--bit", "MetronomeBit", "--seconds", "5"])
    assert config_from_args(
        args, registry=metronome_enabled_registry).seconds == 5.0


def test_an_unresolvable_node_is_a_config_error_before_anything_spawns():
    """A Bit with no launch.nodes and no --node has nothing for a spawned
    device to join -- that has to fail loud before any child is spawned,
    not surface as a device-join timeout later."""
    from harness.run_stack import config_from_args, parse_args
    from control.bit_config import BitConfig, BitIdentity, ConsoleBlock, LaunchConfig, StartCondition

    class _NodelessPackage:
        config = BitConfig(
            identity=BitIdentity(name="NodelessBit"),
            launch=LaunchConfig(nodes=(), default_join_role=""),
            start=StartCondition(), console=ConsoleBlock())

    class _NodelessRegistry:
        packages = {"NodelessBit": _NodelessPackage()}

        def resolve_config(self, name, overrides=None):
            return BitConfig(
                identity=BitIdentity(name="NodelessBit"),
                launch=LaunchConfig(nodes=(), default_join_role=""),
                start=StartCondition(), console=ConsoleBlock())

    args = parse_args(["--bit", "NodelessBit"])
    with pytest.raises(SystemExit) as exc_info:
        config_from_args(args, registry=_NodelessRegistry())
    assert exc_info.value.code != 0


def test_an_unknown_bit_is_a_config_error_before_anything_spawns():
    from harness.run_stack import config_from_args, parse_args
    args = parse_args(["--bit", "NoSuchBit"])
    with pytest.raises(SystemExit) as exc_info:
        config_from_args(args)
    assert exc_info.value.code != 0


def test_list_bits_prints_every_discovered_bit_and_exits_zero(capsys):
    from harness.run_stack import main
    import sys as _sys

    argv = ["run_stack.py", "--list-bits"]
    old_argv = _sys.argv
    _sys.argv = argv
    try:
        with pytest.raises(SystemExit) as exc_info:
            main()
    finally:
        _sys.argv = old_argv

    assert exc_info.value.code == 0
    out = capsys.readouterr().out
    assert "TestBit" in out
    assert "MetronomeBit" in out


def test_list_bits_marks_a_disabled_bit(capsys, tmp_path):
    """run_stack's --list-bits used to omit the DISABLED column
    terrarium_boot's copy already had -- both now share
    control.bit_registry.print_bit_list."""
    from harness.run_stack import main
    import sys as _sys

    pkg = tmp_path / "offbit"
    pkg.mkdir()
    (pkg / "bit.toml").write_text(
        '[bit]\nname = "OffBit"\nentry = "m:C"\n'
        'requires_terrarium_api = 1\nenabled = false\n')

    config_path = tmp_path / "terrarium.toml"
    config_path.write_text(
        'schema = 1\n\n[terrarium]\nname = "test"\n'
        'bit_paths = ["."]\n\n'
        '[instruments.strip]\ncapabilities = []\n\n'
        '[rooms.T]\ndescription = "d"\nbackends = ["devicelink"]\n'
        '[[rooms.T.fixtures]]\nname = "main"\n'
        'instrument = "strip"\n'
        '[[rooms.T.fixtures.blocks]]\nname = "main"\nstart = 0\ncount = 10\n')

    argv = ["run_stack.py", "--list-bits", "--config", str(config_path)]
    old_argv = _sys.argv
    _sys.argv = argv
    try:
        with pytest.raises(SystemExit) as exc_info:
            main()
    finally:
        _sys.argv = old_argv

    assert exc_info.value.code == 0
    out = capsys.readouterr().out
    assert "OffBit" in out
    assert "DISABLED" in out


_CONTROL_OK_WITH_URLS = (
    f"{markers.CONTROL_ROOM_LOADED} TEST\n"
    f"{markers.CONTROL_TRANSPORT_READY} 'arco'\n"
    f"{markers.BROWSE_URL} Terrarium Console at http://127.0.0.1:8901/\n"
    f"{markers.BROWSE_URL} Watch the Room at http://127.0.0.1:8902/\n"
    f"{markers.CONTROL_SETUP_HOLD} for 20s\n")
_DEVICE_OK_WITH_URL = (
    f"{markers.BROWSE_URL} Watch the Shroom at http://127.0.0.1:8903/\n"
    f"{markers.DEVICE_CLOCK_SYNCED} 12.345\n"
    f"{markers.ROLE_GRANTED} ie1 scored player\n")


def test_browse_urls_are_collected_from_every_child(tmp_path):
    """The Console URL and the Room fixture URLs arrive on Control's own
    stream (the Room simulator inherits terrarium_boot's stdout); each
    device canvas URL arrives on that device's stream. All of them land in
    the result, so even a non---open run's summary can print them."""
    popen = ScriptedPopen([_CONTROL_OK_WITH_URLS, _DEVICE_OK_WITH_URL])
    result = run(_cfg(tmp_path), popen=popen, sleep=lambda _s: None)

    assert result.ok is True
    assert result.urls == ["http://127.0.0.1:8901/",
                           "http://127.0.0.1:8902/",
                           "http://127.0.0.1:8903/"]


def test_open_urls_opens_each_url_exactly_once(tmp_path):
    popen = ScriptedPopen([_CONTROL_OK_WITH_URLS, _DEVICE_OK_WITH_URL])
    opened = []
    result = run(_cfg(tmp_path, open_urls=True), popen=popen,
                 sleep=lambda _s: None, opener=opened.append)

    assert result.ok is True
    assert opened == ["http://127.0.0.1:8901/",
                      "http://127.0.0.1:8902/",
                      "http://127.0.0.1:8903/"]


def test_without_open_urls_no_tab_is_opened(tmp_path):
    popen = ScriptedPopen([_CONTROL_OK_WITH_URLS, _DEVICE_OK_WITH_URL])
    opened = []
    run(_cfg(tmp_path), popen=popen, sleep=lambda _s: None,
        opener=opened.append)

    assert opened == []


def test_a_marker_line_without_a_url_is_ignored_not_crashed(tmp_path):
    """A future emit site that prints the marker but garbles the URL must
    degrade to a missing tab, never take the whole stack down."""
    control_script = (f"{markers.CONTROL_ROOM_LOADED} TEST\n"
                      f"{markers.CONTROL_TRANSPORT_READY} 'arco'\n"
                      f"{markers.BROWSE_URL} (port not known yet)\n"
                      f"{markers.CONTROL_SETUP_HOLD} for 20s\n")
    popen = ScriptedPopen([control_script, _DEVICE_OK])
    result = run(_cfg(tmp_path, open_urls=True), popen=popen,
                 sleep=lambda _s: None, opener=lambda _u: None)

    assert result.ok is True
    assert result.urls == []


_CONTROL_OK_WITH_ROOM_URL = (
    f"{markers.CONTROL_ROOM_LOADED} TEST\n"
    f"{markers.CONTROL_TRANSPORT_READY} 'arco'\n"
    f"{markers.BROWSE_URL} Terrarium Console at http://127.0.0.1:8901/\n"
    f"{markers.ROOM_URL} Watch the Room at http://127.0.0.1:8902/\n"
    f"{markers.CONTROL_SETUP_HOLD} for 20s\n")


def test_room_url_is_collected_but_the_opener_is_never_called_without_open(
        tmp_path):
    popen = ScriptedPopen([_CONTROL_OK_WITH_ROOM_URL, _DEVICE_OK])
    opened = []
    result = run(_cfg(tmp_path), popen=popen, sleep=lambda _s: None,
                 opener=opened.append)

    assert result.ok is True
    assert result.room_urls == ["http://127.0.0.1:8902/"]
    assert result.urls == ["http://127.0.0.1:8901/"]
    assert opened == []


def test_room_url_is_collected_but_the_opener_is_never_called_with_open(
        tmp_path):
    """Under --open (open_urls=True), BROWSE_URL lines are still opened,
    but a ROOM_URL line is collected for the summary and never handed to
    the opener -- the whole point of splitting the marker."""
    popen = ScriptedPopen([_CONTROL_OK_WITH_ROOM_URL, _DEVICE_OK])
    opened = []
    result = run(_cfg(tmp_path, open_urls=True), popen=popen,
                 sleep=lambda _s: None, opener=opened.append)

    assert result.ok is True
    assert result.room_urls == ["http://127.0.0.1:8902/"]
    assert opened == ["http://127.0.0.1:8901/"]


def test_success_summary_labels_browse_and_room_urls_distinctly(
        tmp_path, capsys, monkeypatch):
    """main()'s success summary echoes BROWSE_URL results under the
    existing 'browser surface' label and ROOM_URL results under the new
    'room surface (open from the Console)' label, so the Room URL is
    still visible from the terminal even though run_stack never opens
    it."""
    import harness.run_stack as run_stack_module
    import sys as _sys
    from harness.run_stack import RunResult

    fake_result = RunResult(
        True, "complete", "", {}, ["http://127.0.0.1:8901/"],
        ["http://127.0.0.1:8902/"])
    monkeypatch.setattr(run_stack_module, "run", lambda cfg: fake_result)
    monkeypatch.setattr(run_stack_module, "ensure_o2litepy", lambda: True)

    argv = ["run_stack.py", "--log-dir", str(tmp_path)]
    old_argv = _sys.argv
    _sys.argv = argv
    try:
        run_stack_module.main()
    finally:
        _sys.argv = old_argv

    out = capsys.readouterr().out
    assert "browser surface: http://127.0.0.1:8901/" in out
    assert ("room surface (open from the Console): "
            "http://127.0.0.1:8902/") in out


def test_open_flag_sets_open_urls_and_implies_a_console():
    """--open with no --console-port asks for port 0: ConsoleServer binds
    an ephemeral port and terrarium_boot prints the real URL, so the
    implied console can never collide with anything."""
    from harness.run_stack import config_from_args, parse_args

    cfg = config_from_args(parse_args(["--open"]))

    assert cfg.open_urls is True
    assert cfg.console_port == 0


def test_open_flag_respects_an_explicit_console_port():
    from harness.run_stack import config_from_args, parse_args

    cfg = config_from_args(parse_args(["--open", "--console-port", "8772"]))

    assert cfg.console_port == 8772


def test_ci_refuses_open():
    """A headless CI run opening browser tabs is never right."""
    from harness.run_stack import parse_args

    with pytest.raises(SystemExit):
        parse_args(["--ci", "--open"])


def test_ci_refuses_serve():
    """Mirrors --ci --open: a headless CI run has nothing to serve for."""
    from harness.run_stack import parse_args

    with pytest.raises(SystemExit):
        parse_args(["--ci", "--serve"])


def test_serve_is_forwarded_when_console_requested_without_ci():
    """A console requested outside --ci implies --serve on the child, even
    without the caller passing --serve explicitly -- an operator who asked
    for a console has nowhere else to look at it from."""
    from harness.run_stack import config_from_args, control_command, parse_args

    cfg = config_from_args(parse_args(["--console-port", "8772"]))

    assert "--serve" in control_command(cfg, ppid=1)


def test_serve_is_not_forwarded_under_ci_even_with_a_console():
    from harness.run_stack import config_from_args, control_command, parse_args

    cfg = config_from_args(parse_args(["--ci", "--console-port", "8772"]))

    assert "--serve" not in control_command(cfg, ppid=1)


def test_serve_flag_is_forwarded_explicitly_without_a_console():
    from harness.run_stack import config_from_args, control_command, parse_args

    cfg = config_from_args(parse_args(["--serve"]))

    assert "--serve" in control_command(cfg, ppid=1)


def test_serve_is_omitted_by_default():
    from harness.run_stack import config_from_args, control_command, parse_args

    cfg = config_from_args(parse_args([]))

    assert "--serve" not in control_command(cfg, ppid=1)




class _CompletingControlPopen(ScriptedPopen):
    """Models a Control whose Bit finished on its own: the child prints the
    completion marker and exits ZERO. Same construction-time-death shape as
    _CrashingControlPopen above, and for the same determinism reason."""

    def __call__(self, command, **kwargs):
        child = super().__call__(command, **kwargs)
        if "harness.terrarium_boot" in command:
            child.returncode = 0
        return child


def test_a_self_completed_bit_ends_the_hold_as_success(tmp_path):
    """A Bit that signals done (MetronomeBit after its 4th judgment) makes
    terrarium_boot print CONTROL_BIT_COMPLETED and exit 0. That is the run
    ending on its own, not a crash -- observed live 2026-08-21 (runs/
    20260821-094252), where a fully successful interactive run exited 1."""
    script = _CONTROL_OK + f"{markers.CONTROL_BIT_COMPLETED}\n"
    popen = _CompletingControlPopen([script, _DEVICE_OK])
    cfg = StackConfig(arco_command="/bin/true", log_dir=str(tmp_path),
                      echo=False, seconds=5.0)
    ticks = iter([0.0] * 20 + [1_000_000.0 * (i + 1) for i in range(30)])
    result = run(cfg, popen=popen, clock=lambda: next(ticks),
                 sleep=time.sleep)

    assert result.ok is True
    assert result.stage == "bit-completed"


def test_a_zero_exit_without_the_completion_marker_still_fails(tmp_path):
    """Exit 0 alone is not proof the run ended on its own -- a markerless
    zero exit (a child that died quietly) keeps the failure diagnosis."""
    popen = _CompletingControlPopen([_CONTROL_OK, _DEVICE_OK])
    cfg = StackConfig(arco_command="/bin/true", log_dir=str(tmp_path),
                      echo=False, seconds=5.0)
    ticks = iter([0.0] * 20 + [1_000_000.0 * (i + 1) for i in range(30)])
    result = run(cfg, popen=popen, clock=lambda: next(ticks),
                 sleep=time.sleep)

    assert result.ok is False
    assert result.stage == "child-exited"


class _Proc:
    """A child whose poll() answer is fixed at construction."""

    def __init__(self, code):
        self.code = code

    def poll(self):
        return self.code


def _serve_cfg(tmp_path, **kwargs):
    return StackConfig(arco_command="/bin/true", log_dir=str(tmp_path),
                       echo=False, seconds=1.0, **kwargs)


def test_serve_mode_tolerates_a_clean_device_exit_during_the_hold(tmp_path):
    """Live 2026-08-21: after a Console abort the released o2_shroom exits
    with code 0 by design, and _hold read that as `child-exited`, SIGTERMed
    Control mid-serve and took Arco down with it. In serve mode a clean
    device exit is the round ending, not the stack failing."""
    children = {"control": _Proc(None), "ie1": _Proc(0)}
    ticks = iter([0.0, 0.0, 10.0])
    dead = _hold(_serve_cfg(tmp_path, serve=True), children,
                 clock=lambda: next(ticks), sleep=lambda _s: None)
    assert dead is None


def test_serve_mode_still_fails_loud_on_control_or_nonzero_device_exit(tmp_path):
    ticks = iter([0.0] * 10)
    dead = _hold(_serve_cfg(tmp_path, serve=True),
                 {"control": _Proc(0), "ie1": _Proc(None)},
                 clock=lambda: next(ticks), sleep=lambda _s: None)
    assert dead == ("control", 0)
    ticks = iter([0.0] * 10)
    dead = _hold(_serve_cfg(tmp_path, serve=True),
                 {"control": _Proc(None), "ie1": _Proc(1)},
                 clock=lambda: next(ticks), sleep=lambda _s: None)
    assert dead == ("ie1", 1)


def test_one_shot_mode_still_fails_on_a_clean_device_exit(tmp_path):
    ticks = iter([0.0] * 10)
    dead = _hold(_serve_cfg(tmp_path, serve=False),
                 {"control": _Proc(None), "ie1": _Proc(0)},
                 clock=lambda: next(ticks), sleep=lambda _s: None)
    assert dead == ("ie1", 0)


def test_run_stack_has_no_flutter_websocket_launch():
    """The Flutter sim was a websocket client of the deleted DeviceLink
    server. It returns in Phase 2 as a page Arco serves over o2ws."""
    import inspect

    import harness.run_stack as run_stack

    source = inspect.getsource(run_stack)
    assert "FLUTTER_LINK" not in source
    assert "flutter_command" not in source
    assert "ws://" not in source


def test_control_command_forwards_www_port():
    from harness.run_stack import StackConfig, control_command
    cfg = StackConfig(log_dir="/tmp/x", www_port=9000)
    cmd = control_command(cfg, ppid=1)
    assert cmd[cmd.index("--www-port") + 1] == "9000"


def test_www_port_defaults_to_the_documented_port():
    from harness.run_stack import StackConfig
    from harness.www_server import WWW_PORT
    assert StackConfig(log_dir="/tmp/x").www_port == WWW_PORT


def test_www_url_lines_are_collected_and_opened(tmp_path):
    script = (_CONTROL_OK_WITH_URLS.replace(
        f"{markers.CONTROL_SETUP_HOLD} for 20s\n",
        f"{markers.WWW_URL} http://10.0.0.5:8788/ (guest page)\n"
        f"{markers.CONTROL_SETUP_HOLD} for 20s\n"))
    popen = ScriptedPopen([script, _DEVICE_OK_WITH_URL])
    opened = []
    result = run(_cfg(tmp_path, open_urls=True), popen=popen,
                 sleep=lambda _s: None, opener=opened.append)
    assert result.ok is True
    assert "http://10.0.0.5:8788/" in result.urls
    assert "http://10.0.0.5:8788/" in opened


def test_stage_web_build_replaces_www_app(tmp_path):
    from harness.run_stack import stage_web_build
    src = tmp_path / "build" / "web"
    src.mkdir(parents=True)
    (src / "index.html").write_text("new", encoding="utf-8")
    www = tmp_path / "www"
    (www / "app").mkdir(parents=True)
    (www / "app" / "stale.js").write_text("old", encoding="utf-8")
    dst = stage_web_build(str(src), str(www))
    assert dst == str(www / "app")
    assert (www / "app" / "index.html").read_text(encoding="utf-8") == "new"
    assert not (www / "app" / "stale.js").exists()


def test_stage_web_build_replaces_a_symlinked_app_dir(tmp_path):
    """www/app is gitignored, so an operator may have symlinked it at their
    Flutter build directory. shutil.rmtree cannot remove a symlink, and
    ignore_errors hides that, so without an explicit unlink copytree either
    fails on the existing destination or writes through the link into the
    build tree."""
    import os

    from harness.run_stack import stage_web_build
    src = tmp_path / "build" / "web"
    src.mkdir(parents=True)
    (src / "index.html").write_text("new", encoding="utf-8")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "keep.js").write_text("untouched", encoding="utf-8")
    www = tmp_path / "www"
    www.mkdir()
    os.symlink(elsewhere, www / "app")
    dst = stage_web_build(str(src), str(www))
    assert dst == str(www / "app")
    assert not os.path.islink(www / "app")
    assert (www / "app" / "index.html").read_text(encoding="utf-8") == "new"
    assert not (www / "app" / "keep.js").exists()
    assert (elsewhere / "keep.js").read_text(encoding="utf-8") == "untouched"


def test_stage_web_build_refuses_a_dir_without_an_index(tmp_path):
    from harness.run_stack import stage_web_build
    src = tmp_path / "empty"
    src.mkdir()
    with pytest.raises(SystemExit):
        stage_web_build(str(src), str(tmp_path / "www"))


def test_stage_web_build_rewrites_default_base_href_to_app(tmp_path):
    """A default `tool/sim build` writes <base href="/">, so the page served
    at /app/index.html fetches flutter_bootstrap.js, o2ws.js, main.dart.js
    and every asset from the www root instead of www/app/: 404, black page.
    Confirmed live 2026-09-08 (runs/20260908-222351)."""
    from harness.run_stack import stage_web_build
    src = tmp_path / "build" / "web"
    src.mkdir(parents=True)
    (src / "index.html").write_text(
        '<html><head><base href="/"></head><body></body></html>',
        encoding="utf-8")
    www = tmp_path / "www"
    stage_web_build(str(src), str(www))
    assert (www / "app" / "index.html").read_text(encoding="utf-8") == (
        '<html><head><base href="/app/"></head><body></body></html>')


def test_stage_web_build_leaves_an_app_base_href_untouched(tmp_path):
    """`tool/sim build --base-href /app/` already writes the right thing;
    staging it must be idempotent."""
    from harness.run_stack import stage_web_build
    src = tmp_path / "build" / "web"
    src.mkdir(parents=True)
    original = '<html><head><base href="/app/"></head><body></body></html>'
    (src / "index.html").write_text(original, encoding="utf-8")
    www = tmp_path / "www"
    stage_web_build(str(src), str(www))
    assert (www / "app" / "index.html").read_text(
        encoding="utf-8") == original


def test_stage_web_build_leaves_an_index_without_base_untouched(tmp_path):
    from harness.run_stack import stage_web_build
    src = tmp_path / "build" / "web"
    src.mkdir(parents=True)
    original = '<html><head></head><body></body></html>'
    (src / "index.html").write_text(original, encoding="utf-8")
    www = tmp_path / "www"
    stage_web_build(str(src), str(www))
    assert (www / "app" / "index.html").read_text(
        encoding="utf-8") == original


def test_no_bit_refuses_bit_profile_node_and_devices():
    from harness.run_stack import parse_args
    for extra in (["--bit", "TestBit"],
                  ["--profile", "profiles/dev-metronome.toml"],
                  ["--node", "X"],
                  ["--devices", "1"]):
        with pytest.raises(SystemExit):
            parse_args(["--no-bit"] + extra)


def test_no_bit_config_has_no_bit_no_node_no_devices_and_no_room_by_default():
    from harness.run_stack import config_from_args, parse_args
    cfg = config_from_args(parse_args(["--no-bit"]))
    assert cfg.no_bit is True
    assert cfg.bit is None
    assert cfg.node is None
    assert cfg.devices == 0
    assert cfg.room_type is None


def test_no_bit_config_forwards_room_and_console_port():
    from harness.run_stack import config_from_args, parse_args
    cfg = config_from_args(parse_args(
        ["--no-bit", "--room", "DEMO", "--console-port", "8772"]))
    assert cfg.room_type == "DEMO"
    assert cfg.console_port == 8772
    assert cfg.serve is True


def test_no_bit_defaults_to_an_ephemeral_console():
    from harness.run_stack import config_from_args, parse_args
    cfg = config_from_args(parse_args(["--no-bit"]))
    assert cfg.console_port == 0
    assert cfg.serve is True


def test_no_bit_ci_is_bounded():
    from harness.run_stack import config_from_args, parse_args
    cfg = config_from_args(parse_args(["--no-bit", "--ci"]))
    assert cfg.seconds is not None
    assert cfg.echo is False
    assert cfg.serve is False       # the implied Console never implies serve under --ci


def test_control_command_under_no_bit_omits_bit_and_forwards_the_flag(tmp_path):
    cmd = control_command(_cfg(tmp_path, no_bit=True, bit=None,
                               room_type=None), 1)
    assert "--no-bit" in cmd
    assert "--bit" not in cmd
    assert "--room" not in cmd


def test_control_command_under_no_bit_with_a_room_forwards_it(tmp_path):
    cmd = control_command(_cfg(tmp_path, no_bit=True, bit=None,
                               room_type="DEMO"), 1)
    assert cmd[cmd.index("--room") + 1] == "DEMO"
    assert "--bit" not in cmd


def test_control_stages_by_mode(tmp_path):
    from harness.run_stack import _control_stages
    names = lambda cfg: [s[0] for s in _control_stages(cfg)]
    assert names(_cfg(tmp_path)) == [
        "control-room-loaded", "control-ready", "control-setup"]
    assert names(_cfg(tmp_path, no_bit=True, bit=None, room_type="TEST")) == [
        "control-room-loaded", "control-ready"]
    assert names(_cfg(tmp_path, no_bit=True, bit=None, room_type=None)) == [
        "control-no-room-wait"]


def test_a_no_bit_no_room_run_completes_on_the_no_room_marker(tmp_path):
    popen = ScriptedPopen([f"{markers.CONTROL_NO_ROOM_WAIT}\n"])
    result = run(_cfg(tmp_path, no_bit=True, bit=None, room_type=None,
                      devices=0), popen=popen, sleep=lambda _s: None)
    assert result.ok is True
    assert result.stage == "complete"
    assert len(popen.children) == 1     # Control only, no devices


def test_a_no_bit_room_run_completes_without_a_setup_hold(tmp_path):
    popen = ScriptedPopen([f"{markers.CONTROL_ROOM_LOADED} DEMO\n"
                           f"{markers.CONTROL_TRANSPORT_READY} 'arco'\n"])
    result = run(_cfg(tmp_path, no_bit=True, bit=None, room_type="DEMO",
                      devices=0), popen=popen, sleep=lambda _s: None)
    assert result.ok is True
    assert result.stage == "complete"


from harness.run_stack import _loopback, device_command


def test_loopback_rewrites_the_host_and_keeps_the_query():
    assert _loopback("http://10.0.0.7:8788/start?key=k") == \
        "http://127.0.0.1:8788/start?key=k"


def test_handshake_devices_get_the_flag(tmp_path):
    cfg = _cfg(tmp_path, devices=2, handshake_devices=1)     # use the file's config helper
    assert "--handshake" in device_command(cfg, 1, 1)
    assert "--handshake" not in device_command(cfg, 2, 1)


def _grants(*roles):
    """Device stdout: synced, then one ROLE GRANTED line per entry."""
    return (f"{markers.DEVICE_CLOCK_SYNCED} 1.0\n"
            + "".join(f"{markers.ROLE_GRANTED} ie1 {r}\n" for r in roles))


def test_expect_scored_passes_on_exactly_k_scored_and_the_rest_jam(tmp_path):
    popen = ScriptedPopen([
        _CONTROL_OK,
        _grants("scored player"), _grants("scored player"),
        _grants("jam jammer")])
    result = run(_cfg(tmp_path, devices=3, expect_scored=2), popen=popen,
                 sleep=lambda _s: None)
    assert result.ok is True, result.detail


def test_expect_scored_fails_when_too_many_devices_are_scored(tmp_path):
    popen = ScriptedPopen([
        _CONTROL_OK,
        _grants("scored player"), _grants("scored player"),
        _grants("scored player")])
    result = run(_cfg(tmp_path, devices=3, expect_scored=2), popen=popen,
                 sleep=lambda _s: None)
    assert result.ok is False
    assert result.stage == "expect-scored"
    assert "expected 2 scored and 1 jam" in result.detail


def test_expect_scored_fails_when_too_few_devices_are_scored(tmp_path):
    popen = ScriptedPopen([
        _CONTROL_OK, _grants("jam jammer"), _grants("jam jammer")])
    result = run(_cfg(tmp_path, devices=2, expect_scored=1), popen=popen,
                 sleep=lambda _s: None)
    assert result.ok is False
    assert result.stage == "expect-scored"


def test_expect_scored_is_off_by_default(tmp_path):
    popen = ScriptedPopen([_CONTROL_OK, _grants("jam jammer")])
    assert run(_cfg(tmp_path), popen=popen,
               sleep=lambda _s: None).ok is True


def test_expect_scored_flag_parses():
    from harness.run_stack import parse_args
    assert parse_args(["--ci", "--expect-scored", "2"]).expect_scored == 2
    assert parse_args(["--ci"]).expect_scored is None


def test_a_device_never_sent_a_role_fails_the_join_stage(tmp_path):
    popen = ScriptedPopen([_CONTROL_OK,
                           f"{markers.DEVICE_CLOCK_SYNCED} 1.0\n"])
    ticks = iter([0.0] * 50 + [1e9] * 200)
    result = run(_cfg(tmp_path), popen=popen, clock=lambda: next(ticks),
                 sleep=time.sleep)
    assert result.ok is False
    assert result.stage == "device-join"
    assert "never sent a role" in result.detail


def test_start_after_grant_waits_for_a_handshake_validation_then_starts(
        tmp_path, monkeypatch):
    """The admin start is lifted only after every handshake device was
    validated (or denied), and roles are waited on AFTER the start: they
    only exist once the round is RUNNING."""
    events = []

    class _Resp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(url, timeout=None):
        events.append(("start", url))
        return _Resp()

    monkeypatch.setattr("harness.run_stack.urllib.request.urlopen",
                        fake_urlopen)
    control = (_CONTROL_OK
               + f"{markers.START_URL} start http://10.0.0.7:8788/start?key=k\n")
    device = (f"{markers.DEVICE_CLOCK_SYNCED} 1.0\n"
              f"{markers.HANDSHAKE_VALIDATED} ie1 player\n"
              f"{markers.ROLE_GRANTED} ie1 scored player\n")
    popen = ScriptedPopen([control, device])
    result = run(_cfg(tmp_path, handshake_devices=1, start_after_grant=True),
                 popen=popen, sleep=time.sleep)
    assert result.ok is True, result.detail
    assert events == [("start", "http://127.0.0.1:8788/start?key=k")]


def test_a_handshake_device_that_is_never_validated_fails_before_the_start(
        tmp_path):
    control = (_CONTROL_OK
               + f"{markers.START_URL} start http://10.0.0.7:8788/start\n")
    popen = ScriptedPopen([control, f"{markers.DEVICE_CLOCK_SYNCED} 1.0\n"])
    ticks = iter([0.0] * 50 + [1e9] * 200)
    result = run(_cfg(tmp_path, handshake_devices=1, start_after_grant=True),
                 popen=popen, clock=lambda: next(ticks), sleep=time.sleep)
    assert result.ok is False
    assert result.stage == "device-join"
    assert "neither validated nor denied" in result.detail


def test_an_admin_bit_nobody_starts_does_not_wait_for_roles(tmp_path):
    from harness.run_stack import config_from_args, parse_args
    registry = _admin_bit_registry(tmp_path)
    cfg = config_from_args(parse_args(["--bit", "AdminBit"]), registry=registry)
    assert cfg.wait_for_roles is False
    cfg = config_from_args(
        parse_args(["--ci", "--bit", "AdminBit"]), registry=registry)
    assert cfg.wait_for_roles is True


def test_expect_scored_forces_the_role_wait_so_it_cannot_pass_vacuously(
        tmp_path):
    """An admin-start Bit nobody starts does not wait for roles, unless
    --expect-scored asks for them."""
    from harness.run_stack import config_from_args, parse_args
    registry = _admin_bit_registry(tmp_path)
    unforced = config_from_args(
        parse_args(["--ci", "--bit", "AdminBit", "--no-start-after-grant"]),
        registry=registry)
    assert unforced.wait_for_roles is False
    cfg = config_from_args(
        parse_args(["--ci", "--bit", "AdminBit", "--no-start-after-grant",
                    "--expect-scored", "1"]),
        registry=registry)
    assert cfg.wait_for_roles is True and cfg.expect_scored == 1


def test_expect_scored_fails_when_no_role_ever_arrives_even_if_waiting_is_off(
        tmp_path):
    popen = ScriptedPopen([_CONTROL_OK,
                           f"{markers.DEVICE_CLOCK_SYNCED} 1.0\n"])
    ticks = iter([0.0] * 50 + [1e9] * 200)
    result = run(_cfg(tmp_path, wait_for_roles=False, expect_scored=1),
                 popen=popen, clock=lambda: next(ticks), sleep=time.sleep)
    assert result.ok is False
    assert result.stage == "device-join"


def test_ci_implies_start_after_grant_for_an_admin_start_bit(tmp_path):
    """An admin-start Bit never leaves SETUP on its own, so
    `smoke-test.sh --ci` on it would otherwise sit out its window and exit
    green without ever running a round."""
    from harness.run_stack import config_from_args, parse_args
    args = parse_args(["--ci", "--bit", "AdminBit"])
    assert config_from_args(
        args, registry=_admin_bit_registry(tmp_path)).start_after_grant is True


def test_no_start_after_grant_opts_out_under_ci(tmp_path):
    from harness.run_stack import config_from_args, parse_args
    args = parse_args(["--ci", "--bit", "AdminBit", "--no-start-after-grant"])
    assert config_from_args(
        args, registry=_admin_bit_registry(tmp_path)).start_after_grant is False


def test_ci_does_not_imply_start_after_grant_for_a_non_admin_bit():
    """TestBit's start condition is not admin, so --ci changes nothing."""
    from harness.run_stack import config_from_args, parse_args
    assert config_from_args(
        parse_args(["--ci"])).start_after_grant is False


# --- parent watch (2026-09-12 run_stack parent-watch spec) -----------------

def _ppid_flipping_after(calls: int, *, launcher=777, then=1):
    """A getppid double: the launcher's pid for the first `calls` reads,
    then PID 1, the way the kernel reparents an orphan."""
    seen = [0]

    def getppid():
        seen[0] += 1
        return launcher if seen[0] <= calls else then
    return getppid


def test_hold_ends_with_parent_gone_when_the_launching_shell_exits(tmp_path):
    """The bug reproduced live 2026-09-12: run_stack sat at the top of the
    --exit-with-parent chain with no watch of its own, so a closed terminal
    left Arco playing under a supervisor reparented to PID 1. seconds=None
    is the hold-until-Ctrl-C shape ./terrarium.sh runs in; without the
    watch this test would never return."""
    popen = ScriptedPopen([_CONTROL_OK, _DEVICE_OK])
    cfg = StackConfig(arco_command="/bin/true", log_dir=str(tmp_path),
                      echo=False, seconds=None)
    # One read at run() entry records the launcher; the hold's first
    # tick still sees it, the second sees PID 1.
    result = run(cfg, popen=popen, sleep=lambda _s: None,
                 getppid=_ppid_flipping_after(2))

    assert result.ok is True
    assert result.stage == "parent-gone"
    assert "--detach" in result.detail
    # Ordered teardown ran: every child was signalled.
    assert all(signal.SIGTERM in child.signals for child in popen.children)


def test_detach_keeps_the_stack_up_when_the_launching_shell_exits(tmp_path):
    popen = ScriptedPopen([_CONTROL_OK, _DEVICE_OK])
    cfg = _cfg(tmp_path, watch_parent=False)
    result = run(cfg, popen=popen, sleep=lambda _s: None,
                 getppid=_ppid_flipping_after(1))

    assert result.stage == "complete"


def test_hold_polls_parent_gone_alongside_the_children():
    cfg = StackConfig(arco_command="/bin/true", log_dir="unused",
                      seconds=None)
    child = FakePopen()
    child(["x"])
    flips = iter([False, False, True])
    ticks = []
    out = _hold(cfg, {"control": child}, lambda: 0.0, ticks.append,
                parent_gone=lambda: next(flips))
    assert out is PARENT_GONE
    assert len(ticks) == 2


def test_hold_without_a_parent_watch_is_unchanged():
    cfg = StackConfig(arco_command="/bin/true", log_dir="unused",
                      seconds=0.0)
    child = FakePopen()
    child(["x"])
    assert _hold(cfg, {"control": child}, lambda: 0.0, lambda _s: None) is None


def test_detach_flag_disables_the_parent_watch():
    assert parse_args(["--detach"]).detach is True
    assert parse_args([]).detach is False


def _declaring_registry(enabled_bits_root):
    """A registry whose MetronomeBit declares the demo launch keys: its
    2.0.0 manifest ships device_instrument and manual_devices itself."""
    from control.bit_registry import BitRegistry
    return BitRegistry.scan((enabled_bits_root,))


def test_launch_defaults_flow_into_stack_config(enabled_bits_root):
    from harness.run_stack import config_from_args, parse_args
    registry = _declaring_registry(enabled_bits_root)
    cfg = config_from_args(parse_args(["--bit", "MetronomeBit"]),
                           registry=registry)
    assert cfg.device_instrument == "tuneshroom"
    assert cfg.manual_devices is True
    # CLI flag wins over the Bit's declaration.
    cfg = config_from_args(
        parse_args(["--bit", "MetronomeBit",
                    "--device-instrument", "testshroom"]),
        registry=registry)
    assert cfg.device_instrument == "testshroom"
    # A Bit declaring nothing leaves both unset.
    plain = config_from_args(parse_args([]))
    assert plain.device_instrument is None
    assert plain.manual_devices is False


def test_manual_devices_flag_turns_manual_on():
    from harness.run_stack import config_from_args, parse_args
    cfg = config_from_args(parse_args(["--manual-devices"]))
    assert cfg.manual_devices is True
