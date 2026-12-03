"""python -m harness.run_stack -- run the whole Arco stack from one command.

Before this, running the stack meant two interactive terminals in the right
order, a pile of non-obvious flags, and Ctrl-C in the right sequence or the
run's output was lost. Nothing captured either process's output to a file.

WHAT IT SUPERVISES. harness/terrarium_boot.py (which itself spawns Arco and
the Room simulator) plus N harness/o2_shroom.py player devices. It does NOT
reimplement terrarium_boot's sequencing: that module stays the single
definition of how Control boots.

o2lite throughout. There is no websocket variant, because the point is to
run the Arco stack.

WHY THE FLAGS ARE NOT OPTIONAL, all of these bought the hard way:

  --arco-pty: Arco's curses init opens /dev/tty, and a plain Popen whose
    stdio is a pipe fails with "Could not open /dev/tty". `script` does not
    rescue it.
  --arco-settle-seconds: the readiness probe is DESTRUCTIVE (pyarco's
    arco.initialize() sends /host/clear). One reset is survivable; a probe
    that fails and retries adds a second, and the extra teardown can leave
    arco.output None, after which ArcoSynthPool.start() dies.
  --arco-ready-timeout: the FIRST probe against a cold Arco can take ~18s
    while the second succeeds instantly, so the 15s default expires inside
    probe #1 with Arco perfectly healthy.
  --setup-seconds: `player` is a SCORED role, validated only during SETUP
    (contract v3). A device must answer Control's handshake invite inside
    the window or it is a jam device at start.
  --exit-with-parent: an o2lite client that outlives its supervisor
    re-claims its dev name on the next hub, where O2 silently refuses the
    next run's own client.

WHAT IT CANNOT FIX. docs/MM_TERRARIUM.md ('Not yet built / deferred')
records that a device's clock-sync to Arco after Control has connected is
unreliable. Its intermittent half was this repo's undrained Arco pty, fixed
by draining the pty in every holding loop (harness/terrarium_boot.py), and
never headless-specific. The remaining cause is upstream: pyarco's
arco.initialize() sends /host/clear, and a client that synced before it
keeps a valid time_get() on a dead socket. This runner does not fix that and
does not pretend to. What it contributes is that the failure is BOUNDED and
NAMED rather than a hang.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from dataclasses import dataclass, field
from urllib.parse import urlsplit, urlunsplit

from control.bit_registry import BitRegistry, print_bit_list
from control.process import stop_process
from control.run_profile import RunProfile, parse_profile
from control.teardown import TeardownStack
from control.terrarium_config import load_terrarium_config, resolve_bit_roots
from harness import markers
from harness.arco_paths import ARCO_PYTHONPATH, ensure_o2litepy
from harness.host_preflight import run_preflight
from harness.proc_tee import ProcTee
from harness.signals import parent_is_gone, sigterm_as_keyboard_interrupt
from harness.www_server import WWW_PORT

DEFAULT_ARCO_COMMAND = os.path.join(ARCO_PYTHONPATH, "apps/pytest/server")
# ARCO_PYTHONPATH -- the checkout o2litepy and pyarco live in, the same one
# DEFAULT_ARCO_COMMAND is built from -- lives in harness/arco_paths.py,
# shared with harness/o2_shroom.py. Override with MM_ARCO_PATH if arco isn't
# a sibling checkout of this repo.

# The same expression terrarium_boot.py uses for its own REPO_ROOT; kept
# separate rather than imported since run_stack does not import
# terrarium_boot.
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@dataclass
class StackConfig:
    log_dir: str
    arco_command: str = DEFAULT_ARCO_COMMAND
    devices: int = 1
    ensemble: str = "arco"
    # 90s, not 20s. A live run on 2026-08-14 measured device cold start at
    # about 22s (python, luxaeterna import, WebSim backend, o2lite discovery,
    # clock sync), and devices are spawned only AFTER Control reports SETUP,
    # so the whole cold start burns this window. At 20s it closed first and
    # the device was refused: `player` is a scored role, and
    # GameServer.handshake() validates scored slots only in SETUP.
    setup_seconds: float = 90.0
    seconds: float | None = None      # None means hold until Ctrl-C
    horizon: float = 0.060
    echo: bool = True
    # covers the ~18s first probe with room. (That figure predates the pty
    # drain-thread fix, PR #164: the first probe is now ~2.6s on WSL, so the
    # 18s was likely the pty stall.)
    ready_timeout: float = 90.0
    join_timeout: float = 60.0
    settle_seconds: float = 5.0
    arco_ready_timeout: float = 60.0
    console_port: int | None = None   # None = no Terrarium Console
    room_type: str | None = "TEST"    # None = boot to NO_ROOM (--no-bit only)
    config: str | None = None         # forwarded to terrarium_boot verbatim
    bit: str | None = "TestBit"       # None = --no-bit
    no_bit: bool = False              # forward --no-bit; no devices, no node
    node: str | None = None
    node_explicit: bool = False       # True iff --node was passed on the CLI
    devices_explicit: bool = False    # True iff --devices was passed
    # Instrument the spawned devices declare (None = the device default),
    # and whether they stay quiet so a person drives them from the Console.
    device_instrument: str | None = None
    manual_devices: bool = False
    open_urls: bool = False           # open each BROWSE_URL in the browser
    profile: str | None = None        # forwarded to terrarium_boot verbatim
    serve: bool = False               # forward --serve to terrarium_boot
    # persist is the load-only-loads default; --no-persist-shrooms opts out
    persist_shrooms: bool = True
    www_port: int = WWW_PORT          # forwarded to terrarium_boot; 0 disables
    web_build: str | None = None      # copied into www/app/ before run()
    start_after_grant: bool = False   # GET the admin START_URL once granted
    handshake_devices: int = 0        # first N devices answer the invite
    # Under --ci: fail unless exactly this many devices print
    # "ROLE GRANTED: ... scored" and devices - K print "... jam".
    expect_scored: int | None = None
    # False for an admin-start Bit nobody will start (roles arrive only at
    # RUNNING, so waiting for ROLE GRANTED would time out by design).
    wait_for_roles: bool = True
    watch_parent: bool = True         # tear down when the launching shell exits


@dataclass
class RunResult:
    ok: bool
    stage: str
    detail: str
    logs: dict = field(default_factory=dict)
    urls: list = field(default_factory=list)
    room_urls: list = field(default_factory=list)


def discover_registry(config_path: str | None) -> BitRegistry:
    """BitRegistry.scan() over the roots named by config_path's own
    bit_paths (default terrarium.toml in the CWD -- terrarium_boot's own
    default, mirrored here since this process forwards --config verbatim
    rather than defaulting it itself)."""
    terrarium_config = load_terrarium_config(config_path or "terrarium.toml")
    roots = resolve_bit_roots(terrarium_config, config_path or "terrarium.toml")
    return BitRegistry.scan(roots)


def control_command(cfg: StackConfig, ppid: int) -> list[str]:
    command = [
        sys.executable, "-u", "-m", "harness.terrarium_boot",
        "--arco-command", cfg.arco_command,
        "--arco-pty",
        "--arco-log", os.path.join(cfg.log_dir, "arco.log"),
        "--arco-settle-seconds", str(cfg.settle_seconds),
        "--arco-ready-timeout", str(cfg.arco_ready_timeout),
        "--setup-seconds", str(cfg.setup_seconds),
        "--horizon", str(cfg.horizon),
        "--hold",
        # Symmetric with the devices' own --exit-with-parent below: a
        # SIGKILLed or OOM-killed run_stack cannot signal this process
        # either, and without this flag terrarium_boot -- and through it
        # Arco and the Room simulator -- would keep running un-signalled
        # in their own session. See F5 in the final review.
        "--exit-with-parent", str(ppid),
    ]
    if cfg.console_port is not None:
        command += ["--console-port", str(cfg.console_port)]
    command += ["--www-port", str(cfg.www_port)]
    if cfg.config is not None:
        command += ["--config", cfg.config]
    if cfg.room_type is not None:
        command += ["--room", cfg.room_type]
    if cfg.no_bit:
        command += ["--no-bit"]
    elif cfg.bit is not None:
        command += ["--bit", cfg.bit]
    if cfg.profile is not None:
        # terrarium_boot re-parses the same file and applies the same
        # manifest < profile < CLI precedence for its own process's
        # BitConfig -- run_stack's own resolve_config call above (in
        # config_from_args) only needs the profile to derive ITS launch
        # defaults (devices, node, ...), not to run the Bit.
        command += ["--profile", cfg.profile]
    if cfg.serve:
        # terrarium_boot's own effective-serve rule (args.serve or
        # (console_port set and seconds is None and not hold)) would NOT
        # fire here on console_port alone: run_stack always passes
        # --setup-seconds (never --seconds) and --hold, so forwarding
        # --serve explicitly is what actually makes serve mode happen --
        # and it keeps intent visible in the child's own argv either way.
        command += ["--serve"]
    return command


def stage_web_build(src_dir: str, www_dir: str) -> str:
    """Replace www/app/ with a copy of a Flutter web build (mm-tuneshroom's
    `tool/sim build` writes build/web/). Refuses a directory with no
    index.html so a typo cannot serve an empty app."""
    import shutil

    if not os.path.isfile(os.path.join(src_dir, "index.html")):
        print(f"--web-build {src_dir!r} has no index.html; run "
              f"`tool/sim build` in mm-tuneshroom and point at build/web",
              file=sys.stderr)
        raise SystemExit(2)
    dst = os.path.join(www_dir, "app")
    # www/app is gitignored and an operator may well have symlinked it at
    # the Flutter build directory. rmtree cannot remove a symlink (it
    # raises NotADirectoryError, which ignore_errors swallows), so
    # copytree would then fail on an existing destination, or worse write
    # through the link into the build tree. Unlink first.
    if os.path.islink(dst):
        os.unlink(dst)
    shutil.rmtree(dst, ignore_errors=True)
    shutil.copytree(src_dir, dst)
    # A default Flutter build writes <base href="/"> into index.html, but
    # the Terrarium serves this app under /app/ (www_server.py on 8788).
    # With the wrong base href, the page fetches flutter_bootstrap.js,
    # o2ws.js, main.dart.js and every other asset from the www root instead
    # of www/app/: 404s across the board, black page. Confirmed live
    # 2026-09-08 (runs/20260908-222351). `tool/sim build --base-href /app/`
    # produces the right index.html directly; this rewrite makes a plain
    # `tool/sim build` work too.
    index_path = os.path.join(dst, "index.html")
    with open(index_path, encoding="utf-8") as f:
        index_html = f.read()
    if '<base href="/">' in index_html:
        index_html = index_html.replace('<base href="/">', '<base href="/app/">')
        with open(index_path, "w", encoding="utf-8") as f:
            f.write(index_html)
        print("--web-build: rewrote <base href> to /app/ (the page is "
              "served under /app/)")
    return dst


def device_command(cfg: StackConfig, index: int, ppid: int) -> list[str]:
    """cfg.node is expected to already be resolved (config_from_args does
    that once, via args.node or BitRegistry.resolve_config(cfg.bit)
    .join_node()) -- this just forwards it."""
    dev = f"ie{index}"
    node = cfg.node
    command = [
        sys.executable, "-u", "-m", "harness.o2_shroom",
        "--dev", dev,
        "--node", node,
        "--ensemble", cfg.ensemble,
        "--control-horizon", str(cfg.horizon),
        "--samples-out", os.path.join(cfg.log_dir, f"{dev}-samples.json"),
        "--exit-with-parent", str(ppid),
    ]
    if cfg.persist_shrooms:
        command += ["--persist"]
    if cfg.device_instrument:
        command += ["--instrument", cfg.device_instrument]
    if cfg.manual_devices:
        command += ["--manual"]
    if index <= cfg.handshake_devices:
        command += ["--handshake"]
    return command


_URL_PATTERN = re.compile(r"http://\S+")


def _loopback(url: str) -> str:
    parts = urlsplit(url)
    netloc = f"127.0.0.1:{parts.port}" if parts.port else "127.0.0.1"
    return urlunsplit(parts._replace(netloc=netloc))


def _control_stages(cfg: StackConfig) -> tuple[tuple[str, str, str], ...]:
    """The Control readiness gates run() waits on, in order, by mode.

    A Bit run gates on the Room, the transport and the SETUP hold. A
    --no-bit run with a Room has no SETUP (nothing is loaded), and a
    --no-bit run without a Room has no Arco at all yet, so the only
    evidence Control is up is its NO_ROOM wait line."""
    room_loaded = (
        "control-room-loaded", markers.CONTROL_ROOM_LOADED,
        "Control never reported its Room loaded. Check arco.log for "
        "a failed Arco start, and control.log for a load_room refusal.")
    ready = (
        "control-ready", markers.CONTROL_TRANSPORT_READY,
        "Control never reported its o2lite transport up. Check "
        "arco.log for a failed Arco start, and o2debug.log.")
    setup = (
        "control-setup", markers.CONTROL_SETUP_HOLD,
        "Control came up but never opened registration.")
    if cfg.no_bit and cfg.room_type is None:
        return ((
            "control-no-room-wait", markers.CONTROL_NO_ROOM_WAIT,
            "Control never reached its NO_ROOM wait. Check control.log for "
            "a failed Console or guest-page start."),)
    if cfg.no_bit:
        return (room_loaded, ready)
    return (room_loaded, ready, setup)


def run(cfg: StackConfig, *, popen=subprocess.Popen, clock=time.monotonic,
        sleep=time.sleep, getpid=os.getpid, getppid=os.getppid,
        opener=webbrowser.open, registry: BitRegistry | None = None
        ) -> RunResult:
    """Bring the stack up, hold it, and tear it down in order.

    Every process is registered on the TeardownStack at the moment it is
    spawned, so Control (spawned first) stops last and the devices stop
    before it. That is the whole point of the primitive: the ordering is a
    consequence of startup, not a list this function maintains.

    The launching shell's pid is recorded here and watched during the
    hold (see _hold and PARENT_GONE): this process is the top of the
    --exit-with-parent chain and, until 2026-09-12, the one link in it
    with no parent watch, so a closed terminal left Arco playing under a
    supervisor nobody could see. cfg.watch_parent False (--detach) is the
    opt-out for a deliberately orphaned launch.
    """
    os.makedirs(cfg.log_dir, exist_ok=True)
    launcher = getppid()
    parent_gone = ((lambda: parent_is_gone(launcher, getppid))
                   if cfg.watch_parent else None)
    teardown = TeardownStack()
    tees: dict[str, ProcTee] = {}
    processes: dict[str, object] = {}
    logs = {}
    urls: list[str] = []
    room_urls: list[str] = []
    start_urls: list[str] = []

    def collect_url(line: str) -> None:
        """Record a child's BROWSE_URL or ROOM_URL line.

        Runs on the child's tee thread. A marker line whose URL cannot be
        parsed degrades to a missing tab, never a crashed stack -- a
        future emit site that garbles its URL is a cosmetic bug, not a
        run-ending one. ROOM_URL lines are collected for the summary but
        never handed to the opener -- a Room fixture canvas is reached
        from the Console's Room card, not an automatic browser tab.
        """
        if markers.START_URL in line:
            match = _URL_PATTERN.search(line)
            if match is not None:
                start_urls.append(match.group())
            return
        is_browse = markers.BROWSE_URL in line or markers.WWW_URL in line
        is_room = markers.ROOM_URL in line
        if not (is_browse or is_room):
            return
        match = _URL_PATTERN.search(line)
        if match is None:
            return
        if is_room:
            room_urls.append(match.group())
            return
        urls.append(match.group())
        if cfg.open_urls:
            opener(match.group())

    def spawn(name: str, command: list[str], watch, *,
             on_line=None) -> ProcTee:
        process = popen(command, stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT, text=True,
                        start_new_session=True)
        processes[name] = process
        teardown.push(name, lambda: _stop(process, tees.get(name)))
        log_path = os.path.join(cfg.log_dir, f"{name}.log")
        logs[name] = log_path
        tee = ProcTee(name, process.stdout, log_path, markers=watch,
                      echo=cfg.echo,
                      on_line=on_line if on_line is not None else collect_url)
        tee.start()
        tees[name] = tee
        return tee

    try:
        control = spawn("control", control_command(cfg, getpid()),
                        _watch_list("CONTROL_"))

        for stage, marker, detail in _control_stages(cfg):
            if not control.wait_for(marker, cfg.ready_timeout, clock, sleep):
                return RunResult(False, stage, detail, logs, urls, room_urls)

        devices = []
        for index in range(1, cfg.devices + 1):
            devices.append(spawn(
                f"ie{index}", device_command(cfg, index, getpid()),
                _watch_list("DEVICE_")))

        for tee in devices:
            ok, failed = _wait_for_marker(tee, markers.DEVICE_CLOCK_SYNCED,
                                          cfg.join_timeout, clock, sleep)
            if failed is not None:
                return RunResult(False, "device-join", failed, logs, urls, room_urls)
            if not ok:
                return RunResult(
                    False, "device-sync",
                    f"{tee.name} never clock-synced. This is the documented "
                    f"upstream clock-sync defect: pyarco's initialize() "
                    f"sends /host/clear, which can leave an o2lite client "
                    f"on a dead socket. Check o2debug.log -- 'dropping "
                    f"message because service was not found' means Control "
                    f"was not up yet, and total silence means the socket is "
                    f"dead. Restarting the Arco server before the run is "
                    f"the workaround. See docs/MM_TERRARIUM.md 'Not yet "
                    f"built / deferred'.", logs,
                    urls, room_urls)

        # Roles arrive at RUNNING, after the SETUP window, so a handshake
        # device is first waited on for its validation (or a deny, which is
        # informational), then the start is lifted, then every device is
        # waited on for ROLE GRANTED.
        if cfg.start_after_grant:
            for tee in devices[:cfg.handshake_devices]:
                ok, failed = _wait_for_any(
                    tee, (markers.HANDSHAKE_VALIDATED,
                          markers.DEVICE_JOIN_DENIED),
                    cfg.join_timeout, clock, sleep)
                if failed is not None:
                    return RunResult(False, "device-join", failed, logs,
                                     urls, room_urls)
                if not ok:
                    return RunResult(
                        False, "device-join",
                        f"{tee.name} synced but its handshake was neither "
                        f"validated nor denied. Is Control still in SETUP "
                        f"and sending invites?", logs, urls, room_urls)

        if cfg.start_after_grant:
            if not start_urls:
                return RunResult(False, "start",
                                 "no START_URL line seen; does the Bit's [start] "
                                 "declare when = 'admin'?", logs, urls, room_urls)
            url = _loopback(start_urls[-1])
            try:
                with urllib.request.urlopen(url, timeout=5) as resp:
                    status = resp.status
            except (OSError, urllib.error.URLError) as exc:
                return RunResult(False, "start", f"start request failed: {exc}",
                                 logs, urls, room_urls)
            print(f"start requested via {url} -> HTTP {status}", flush=True)

        if cfg.wait_for_roles or cfg.expect_scored is not None:
            # An --expect-scored assertion can never be skipped: with no
            # start possible the role wait times out and fails the run
            # instead of passing vacuously.
            # The role lands when the round starts: after the SETUP window
            # for a timer or players start, right after the hit above for
            # an admin start. Hence the window on top of join_timeout.
            role_timeout = cfg.join_timeout + cfg.setup_seconds
            for tee in devices:
                ok, failed = _wait_for_marker(tee, markers.ROLE_GRANTED,
                                              role_timeout, clock, sleep)
                if failed is not None:
                    return RunResult(False, "device-join", failed, logs,
                                     urls, room_urls)
                if not ok:
                    return RunResult(
                        False, "device-join",
                        f"{tee.name} synced but was never sent a role. "
                        f"Roles arrive when the round starts: did the "
                        f"start condition fire, and is Control still "
                        f"running?", logs, urls, room_urls)

            if cfg.expect_scored is not None:
                problem = _check_expected_scored(cfg, devices)
                if problem is not None:
                    return RunResult(False, "expect-scored", problem, logs,
                                     urls, room_urls)

        dead = _hold(cfg, processes, clock, sleep, parent_gone=parent_gone)
        if dead is PARENT_GONE:
            return RunResult(True, "parent-gone",
                             "the shell that launched run_stack exited; "
                             "stack torn down (pass --detach to keep a "
                             "stack running without its terminal)",
                             logs, urls, room_urls)
        if dead is not None:
            name, code = dead
            # A control child that exits ZERO after announcing the Bit
            # completed is the run ending on its own (a self-completing
            # Bit like MetronomeBit or SoloTestBit), not a crash. wait_for rather than
            # seen(): _hold notices the exit the instant it happens, which
            # can be before the tee thread has drained the final lines.
            if (name == "control" and code == 0
                    and tees["control"].wait_for(
                        markers.CONTROL_BIT_COMPLETED, 5.0, clock, sleep)):
                return RunResult(True, "bit-completed", "", logs, urls, room_urls)
            return RunResult(
                False, "child-exited",
                f"{name} exited (code {code!r}) during the hold, before "
                f"the run ended on its own. Check {name}.log for what "
                f"happened.", logs, urls, room_urls)
        return RunResult(True, "complete", "", logs, urls, room_urls)
    except KeyboardInterrupt:
        return RunResult(True, "interrupted", "stopped by Ctrl-C",
                         logs, urls, room_urls)
    finally:
        for name, exc in teardown.close():
            print(f"teardown step {name!r} failed: {exc!r}", file=sys.stderr)


def _watch_list(prefix: str) -> list[str]:
    """The markers a spawned child's ProcTee should track.

    Derived from markers.READY_MARKERS and markers.FAILURE_MARKERS rather
    than hand-listed, so a marker added to either dict is automatically
    watched. Without this, a third failure marker landing in
    FAILURE_MARKERS but not in a device's watch list would make
    tee.seen(marker) raise KeyError the moment _failed_marker asked about
    it (ProcTee only creates an Event for markers it was told to watch) --
    the same desynchronisation bug _failed_marker itself used to have, one
    layer up.

    `prefix` picks the role: "CONTROL_" or "DEVICE_", matching
    markers.py's naming convention. FAILURE_MARKERS is device-only today
    (every failure marker Control's own log is watched for is instead a
    ready/unready timeout, not a diagnosed failure), so it is folded into
    the device watch list only.
    """
    watch = [v for k, v in markers.READY_MARKERS.items()
             if k.startswith(prefix)]
    if prefix == "DEVICE_":
        # The two v3 device markers are named for the wire event, not the
        # process, so they carry no DEVICE_ prefix. INFO markers (a deny)
        # are watched but never fail a run.
        watch += [markers.HANDSHAKE_VALIDATED, markers.ROLE_GRANTED]
        watch += list(markers.INFO_MARKERS.values())
        watch += list(markers.FAILURE_MARKERS.values())
    return watch


_FAILURE_REMEDIES = {
    "DEVICE_SERVICE_CONFLICT": lambda tee: (
        f"{tee.name}: the hub refused this device's service "
        f"announcement because another process already offers that "
        f"name. Look for a stale `python -m harness.o2_shroom "
        f"--dev {tee.name}` and kill it."),
}


def _failed_marker(tee: ProcTee) -> str | None:
    """Both of the failure markers today are conditions the child has
    already diagnosed precisely, and neither ever recovers, so waiting out
    the timeout is pure lost time.

    Iterates markers.FAILURE_MARKERS -- the single source of truth for
    what counts as a failure -- instead of hand-checking each name by
    value. A marker added to that dict without a matching entry in
    _FAILURE_REMEDIES now fails LOUD (KeyError) rather than silently
    doing nothing and regressing to the full-timeout behaviour
    tests/test_run_stack.py's test_a_denied_join_fails_immediately and
    test_a_service_conflict_fails_immediately exist to catch -- the same
    bug class run()'s device-join loop was already fixed for once on this
    branch (see _wait_for_marker's docstring), now closed at this level
    too.
    """
    for name, marker in markers.FAILURE_MARKERS.items():
        if tee.seen(marker):
            return _FAILURE_REMEDIES[name](tee)
    return None


_ROLE_LINE = re.compile(r"ROLE GRANTED: \S+ (scored|jam)\b")


def _check_expected_scored(cfg: StackConfig, devices) -> str | None:
    """None when exactly cfg.expect_scored devices were granted a scored
    role and the rest a jam role, else a description of the mismatch. Read
    from the devices' own ROLE GRANTED lines, the same evidence a human
    reads, so an over-cap device that was denied and then made jam counts
    as jam."""
    scored = jam = 0
    for tee in devices:
        for line in tee.tail(1_000_000):
            match = _ROLE_LINE.search(line)
            if match is None:
                continue
            if match.group(1) == "scored":
                scored += 1
            else:
                jam += 1
    want_jam = len(devices) - cfg.expect_scored
    if scored == cfg.expect_scored and jam == want_jam:
        return None
    return (f"expected {cfg.expect_scored} scored and {want_jam} jam "
            f"ROLE GRANTED lines across {len(devices)} device(s), saw "
            f"{scored} scored and {jam} jam. Check the ie* logs.")


def _wait_for_any(tee: ProcTee, targets, timeout: float, clock,
                  sleep) -> tuple[bool, str | None]:
    """_wait_for_marker over several acceptable markers: True as soon as
    any one of `targets` has been seen, with the same fail-fast on a
    failure marker."""
    deadline = clock() + timeout
    while True:
        if any(tee.seen(t) for t in targets):
            return True, None
        failed = _failed_marker(tee)
        if failed is not None:
            return False, failed
        if clock() >= deadline:
            return False, None
        sleep(0.05)


def _wait_for_marker(tee: ProcTee, target: str, timeout: float, clock,
                     sleep) -> tuple[bool, str | None]:
    """Poll for `target`, without going deaf to a failure marker for the
    whole timeout budget.

    DEVICE_SERVICE_CONFLICT arrives AFTER DEVICE_CLOCK_SYNCED in the real
    sequence -- a device syncs its clock and only then does the ownership
    check fail. A plain ProcTee.wait_for(target, ...) call watches exactly
    one marker, so calling it for ROLE_GRANTED while a conflict lands
    moments later would sit out the entire timeout on a device that had
    already failed: per-call _failed_marker() checks bracketing the wait
    only catch a failure ALREADY seen before the wait started or after it
    timed out, not one that arrives mid-wait.
    Same poll cadence as ProcTee.wait_for (0.05s); this just checks a
    second condition on every pass instead of finding out only at the
    edges.
    """
    deadline = clock() + timeout
    while True:
        if tee.seen(target):
            return True, None
        failed = _failed_marker(tee)
        if failed is not None:
            return False, failed
        if clock() >= deadline:
            return False, None
        sleep(0.05)


# _hold's return when the launching shell is gone: distinct from any
# (name, code) dead-child pair and from None (hold ran out). Compared by
# identity in run().
PARENT_GONE: tuple = ("<launcher>", None)


def _hold(cfg: StackConfig, children: dict[str, object], clock,
         sleep, *, parent_gone=None) -> tuple[str, int] | None:
    """Run for --seconds, or until Ctrl-C when no duration was asked for.

    parent_gone, when given, is polled on every tick alongside the
    children and ends the hold with PARENT_GONE the moment it returns
    True (2026-09-12 spec: the launching shell disappearing is news the
    same way a dead child is, and the answer is the same ordered
    teardown). None means nobody asked (--detach, or a caller with no
    launcher to watch).

    Polls every spawned child on each tick and returns as soon as one has
    exited, instead of only watching the clock. Design spec section 3.4
    promises --ci "exits non-zero on any unmet marker or non-zero child
    exit"; before this, nothing here read process exit status at all, so a
    `--ci` run with a `control` child marked exited still returned
    ok=True, stage="complete" -- verified live by the final review.
    Mirrors harness/terrarium_boot.py's _serve_until_done, which polls
    Arco (`arco.poll() is not None`) on every tick of its own loop for the
    same reason: a dead child is news the instant it happens, not news
    worth waiting out the rest of the hold for.
    """
    tolerate = cfg.serve

    def check():
        if parent_gone is not None and parent_gone():
            return PARENT_GONE
        return _dead_child(children, tolerate_clean_devices=tolerate)

    if cfg.seconds is None:
        while True:
            dead = check()
            if dead is not None:
                return dead
            sleep(0.5)
    deadline = clock() + cfg.seconds
    while clock() < deadline:
        dead = check()
        if dead is not None:
            return dead
        sleep(0.1)
    return None


def _dead_child(children: dict[str, object], *,
                tolerate_clean_devices: bool = False
                ) -> tuple[str, int] | None:
    """The first child (in spawn order: control, then ie1, ie2, ...)
    whose process has already exited, paired with its exit code.

    tolerate_clean_devices is serve mode's rule: a simulated device exits
    with code 0 the moment Control releases it (harness/o2_shroom.py loops
    `while not client.released`), and in a multi-round session that is the
    round ending, not the stack failing. Live 2026-08-21 a Console abort
    released ie1, ie1 exited 0, this function reported it, run() SIGTERMed
    a perfectly healthy Control mid-serve and Arco went down with it. A
    control exit of any code and a NON-zero device exit still count.
    Under the default --persist-shrooms a released device returns to the
    lobby instead of exiting (harness/o2_shroom.py's lobby_round_over), so
    this rule now matters only for --no-persist-shrooms, where round 2+
    runs device-less.
    """
    for name, process in children.items():
        code = process.poll()
        if code is None:
            continue
        if tolerate_clean_devices and name != "control" and code == 0:
            continue
        return name, code
    return None


def _stop(process, tee) -> None:
    """Stop one child and then drain what it said on the way out.

    Order matters within the step too: a device prints its whole lateness
    summary from a finally block, so joining the tee BEFORE the process has
    exited would cut it off, and skipping the join entirely would lose it.
    """
    stop_process(process)
    if tee is not None:
        tee.join(timeout=2.0)


CI_DEFAULT_SECONDS = 45.0


def parse_args(argv=None):
    import argparse

    ap = argparse.ArgumentParser(
        description="Run the whole Arco stack from one command.",
        epilog="Needs pyarco and o2litepy importable: found automatically "
               "when arco is a sibling checkout of this repo, otherwise set "
               "MM_ARCO_PATH (or PYTHONPATH) to the arco checkout. CI mode "
               "is BEST-EFFORT: the device clock-sync defect documented "
               "in docs/MM_TERRARIUM.md is upstream in pyarco/Arco and "
               "unfixed, and this runner bounds and names it rather than "
               "fixing it.")
    ap.add_argument("--ci", action="store_true",
                    help="Non-interactive: no terminal echo, a bounded run, "
                         "and a non-zero exit on any failure.")
    ap.add_argument("--devices", type=int, default=None,
                    help="How many simulated player devices to join. "
                         "Default: the selected Bit manifest's "
                         "launch.default_devices.")
    ap.add_argument("--device-instrument", default=None, metavar="NAME",
                    help="The instrument each simulated device carries "
                         "(its --instrument). Default: the selected Bit "
                         "manifest's launch.device_instrument, else the "
                         "device's own default.")
    ap.add_argument("--manual-devices", action="store_true",
                    help="Simulated devices stay quiet: no synthetic tap "
                         "or tilt, so a person drives them from the "
                         "Console (their --manual). Also set by the "
                         "selected Bit's launch.manual_devices.")
    ap.add_argument("--seconds", type=float, default=None,
                    help="How long to hold the stack up. Default: forever "
                         "(Ctrl-C to stop), or 45s under --ci.")
    ap.add_argument("--log-dir", default=None,
                    help="Where per-process logs and sample files go. "
                         "Default: runs/<timestamp>/.")
    ap.add_argument("--ensemble", default="arco")
    ap.add_argument("--arco-command", default=DEFAULT_ARCO_COMMAND)
    ap.add_argument("--setup-seconds", type=float, default=90.0,
                    help="How long Control holds registration open. A "
                         "device must join a SCORED role inside this "
                         "window or be refused. Default 90s, not a round "
                         "number: a live run measured device cold start at "
                         "~22s, and devices only spawn once Control reports "
                         "SETUP, so the cold start is inside this window.")
    ap.add_argument("--horizon", type=float, default=0.060,
                    help="Cue scheduling horizon, passed to both Control "
                         "and the devices so their reports agree.")
    ap.add_argument("--console-port", type=int, default=None,
                    help="Serve the Terrarium Console on this port and print "
                         "its URL. Off by default.")
    ap.add_argument("--www-port", type=int, default=WWW_PORT,
                    help=f"Serve www/ (the guest page) on this port, bound to "
                         f"the LAN. Default {WWW_PORT}; 0 disables. Phones "
                         f"scan a QR pointing here; their o2ws websocket goes "
                         f"to Arco on 8080.")
    ap.add_argument("--web-build", default=None, metavar="DIR",
                    help="Copy a Flutter web build into www/app/ before "
                         "starting; the Terrarium serves it to phones. A "
                         "default Flutter build's base href is rewritten "
                         "to /app/.")
    ap.add_argument("--open", action="store_true",
                    help="Open a browser tab for every surface as it comes "
                         "up: the Terrarium Console, each Room fixture "
                         "canvas, and each Testshroom canvas. "
                         "Implies a Console on an ephemeral port unless "
                         "--console-port is given. Refused under --ci.")
    ap.add_argument("--room", default=None,
                    help="Which Room (a [rooms.<NAME>] table in --config, "
                         "default terrarium.toml) to boot. DEMO configures "
                         "the simulated array backend (spec 2026-08-19); its "
                         "864 px canvas is otherwise identical in kind to "
                         "TEST's. Default: the selected Bit manifest's "
                         "launch.default_room_type. Forwarded verbatim as "
                         "terrarium_boot's own --room.")
    ap.add_argument("--config", default=None, metavar="PATH",
                    help="The terrarium.toml to boot against, forwarded "
                         "verbatim to terrarium_boot. Default: "
                         "terrarium_boot's own default (terrarium.toml in "
                         "the current directory).")
    ap.add_argument("--bit", default=None,
                    help="Which Bit to run, by its discovered manifest name "
                         "(bits/*/bit.toml). See --list-bits for what's "
                         "available. Default: the --profile's own "
                         "[run].bit, else TestBit.")
    ap.add_argument("--no-bit", action="store_true",
                    help="Stand up a clean Terrarium: no Bit, no spawned "
                         "devices, --room optional (NO_ROOM without it). "
                         "The Console loads Rooms and Bits. Refused with "
                         "--bit, --profile, --node or --devices N>0. This "
                         "is what ./terrarium.sh runs.")
    ap.add_argument("--profile", default=None, metavar="PATH",
                    help="A venue TOML (see profiles/dev-metronome.toml) "
                         "supplying launch defaults -- bit, room_type, "
                         "devices, console_port, seconds -- and a "
                         "[bit.overrides] table forwarded verbatim to "
                         "terrarium_boot. Precedence is manifest < profile "
                         "< explicit CLI flags.")
    ap.add_argument("--list-bits", action="store_true",
                    help="Print every discovered Bit package (name, "
                         "version, kind, room types, start condition, "
                         "description) and any manifest errors, then exit.")
    ap.add_argument("--serve", action="store_true",
                    help="Forward --serve to terrarium_boot: hold until "
                         "Ctrl-C or a child exit instead of a fixed "
                         "duration. Implied when a console is requested "
                         "outside --ci. Refused under --ci.")
    ap.add_argument("--node", default=None,
                    help="Which node spawned devices join. Default: "
                         "derived from the selected Bit's manifest "
                         "(BitConfig.join_node() -- its "
                         "launch.default_join_role resolved against "
                         "launch.nodes, or the first node if there is no "
                         "default role). Set this to override that.")
    ap.add_argument("--detach", action="store_true",
                    help="Keep the stack running after the shell that "
                         "launched it exits. By default run_stack watches "
                         "its parent pid and tears the whole stack down "
                         "(Control, Arco, simulators) the moment that "
                         "shell is gone, so a closed terminal never leaves "
                         "Arco playing; pass this for a nohup or launchd "
                         "launch that is orphaned on purpose.")
    ap.add_argument("--persist-shrooms", dest="persist_shrooms",
                    action="store_true", default=True,
                    help="Launch every player o2_shroom with --persist so "
                         "devices survive Bit rounds (the default).")
    ap.add_argument("--no-persist-shrooms", dest="persist_shrooms",
                    action="store_false",
                    help="One-shot devices: each exits on /release, the "
                         "pre-2026-09 behavior.")
    ap.add_argument("--start-after-grant", action="store_true",
                    help="Once every spawned device is granted a role, GET the "
                         "START_URL Control printed (rewritten to loopback, so "
                         "the hit carries the Terrarium's own admin identity). "
                         "Implied under --ci when the resolved Bit's start.when "
                         "is \"admin\"; pass --no-start-after-grant to opt out.")
    ap.add_argument("--no-start-after-grant", action="store_true",
                    help="Suppress the start-after-grant implied under --ci for "
                         "an admin-start Bit: the run holds in SETUP instead.")
    ap.add_argument("--handshake-devices", type=int, default=0,
                    help="The first N spawned Testshrooms answer Control's "
                         "handshake invite (--handshake). The rest only "
                         "hello and end up jam devices at start.")
    ap.add_argument("--expect-scored", type=int, default=None, metavar="K",
                    help="CI assertion: after every device has its role, "
                         "fail unless exactly K devices printed 'ROLE "
                         "GRANTED: ... scored' and devices - K printed "
                         "'... jam'.")
    args = ap.parse_args(argv)
    if args.ci and args.open:
        ap.error("--open makes no sense under --ci: a headless CI run "
                 "has no browser to open tabs in.")
    if args.ci and args.serve:
        ap.error("--serve makes no sense under --ci: a headless CI run "
                 "needs a bounded hold, not one that runs until Ctrl-C or "
                 "a child exit.")
    if args.no_bit and (args.bit is not None or args.profile is not None
                        or args.node is not None):
        ap.error("--no-bit loads no Bit, so --bit, --profile and --node "
                 "have nothing to apply to")
    if args.no_bit and args.devices:
        ap.error("--no-bit spawns no devices: with no Bit there is no node "
                 "for a Testshroom to join")
    return args


def _bitless_config(args) -> StackConfig:
    """config_from_args for --no-bit: no registry, no Bit manifest, no
    profile, no node, zero devices. Everything else mirrors the Bit path
    (log dir, CI bound, an unconditional ephemeral Console default, a
    Console implying serve)."""
    log_dir = args.log_dir or os.path.join(
        "runs", time.strftime("%Y%m%d-%H%M%S"))
    seconds = args.seconds
    if seconds is None and args.ci:
        seconds = CI_DEFAULT_SECONDS
    # A Bit-less stack has nothing but the Console to drive it, and
    # terrarium_boot --no-bit exits 1 without one, so default to an
    # ephemeral Console (port 0) whenever neither --console-port nor
    # --open specified one -- forwarding None would only produce a
    # child-exited failure.
    console_port = args.console_port if args.console_port is not None else 0
    # A Console is always present here (see above), and a Console outside
    # --ci implies --serve, same as the Bit path below.
    serve = args.serve or not args.ci
    return StackConfig(
        log_dir=log_dir, arco_command=args.arco_command,
        devices=0, ensemble=args.ensemble,
        setup_seconds=args.setup_seconds, seconds=seconds,
        horizon=args.horizon, echo=not args.ci,
        console_port=console_port, room_type=args.room, config=args.config,
        bit=None, no_bit=True, node=None,
        open_urls=args.open, serve=serve,
        persist_shrooms=args.persist_shrooms,
        www_port=args.www_port, web_build=args.web_build,
        watch_parent=not args.detach)


def config_from_args(args, registry: BitRegistry | None = None) -> StackConfig:
    if args.no_bit:
        return _bitless_config(args)
    registry = registry if registry is not None else discover_registry(args.config)

    profile = RunProfile()
    if args.profile is not None:
        with open(args.profile, encoding="utf-8") as handle:
            profile = parse_profile(handle.read(), source=args.profile)

    # manifest < profile < explicit CLI, applied once here.
    bit = args.bit or profile.bit or "TestBit"
    if bit not in registry.packages:
        available = sorted(registry.packages)
        print(f"unknown Bit {bit!r}; available: {available}",
             file=sys.stderr)
        raise SystemExit(1)
    if not registry.packages[bit].config.identity.enabled:
        print(f"Bit {bit!r} is disabled (bit.enabled = false in its "
              f"manifest); re-enable it there to load it.", file=sys.stderr)
        raise SystemExit(1)
    bit_cfg = registry.resolve_config(bit, profile.overrides or None)

    node = args.node or bit_cfg.join_node()
    if node is None:
        print(f"Bit {bit!r} defines no launch.nodes and no --node "
              f"was given -- a spawned device would have nothing to "
              f"join.", file=sys.stderr)
        raise SystemExit(1)

    devices = (args.devices if args.devices is not None
               else profile.devices if profile.devices is not None
               else bit_cfg.launch.default_devices)
    device_instrument = (args.device_instrument
                         if args.device_instrument is not None
                         else bit_cfg.launch.device_instrument or None)
    manual_devices = args.manual_devices or bit_cfg.launch.manual_devices
    room_type = args.room or profile.room_type or bit_cfg.launch.default_room_type

    log_dir = args.log_dir or os.path.join(
        "runs", time.strftime("%Y%m%d-%H%M%S"))
    seconds = args.seconds if args.seconds is not None else profile.seconds
    if seconds is None and args.ci:
        # An unbounded CI run is a hung job. The bound is the setup window
        # that actually governs the hold -- max(manifest setup_seconds,
        # forwarded --setup-seconds) -- plus the expected-run window, plus
        # a 15s grace that covers teardown and the closing fades. The
        # max() matters: --setup-seconds keeps its own 90s default
        # regardless of the manifest (see its argparse default above), so
        # a manifest with a shorter setup_seconds (e.g. TestBit's 0s)
        # never governs the actual hold -- deriving the bound from the
        # manifest alone would undercut a run that Control legitimately
        # holds open for the full forwarded --setup-seconds.
        seconds = (max(bit_cfg.launch.setup_seconds, args.setup_seconds)
                  + (bit_cfg.launch.expected_run_seconds or CI_DEFAULT_SECONDS)
                  + 15.0)
    console_port = (args.console_port if args.console_port is not None
                    else profile.console_port)
    if args.open and console_port is None:
        # Port 0: ConsoleServer binds an ephemeral port and terrarium_boot
        # prints the real URL, so the implied Console can never collide.
        console_port = 0
    # A console requested outside --ci implies --serve: an operator who
    # asked for a console has nowhere else to watch the run from, so the
    # hold should run until they say stop, not until a fixed duration
    # elapses underneath them. --ci is refused together with --serve at
    # parse time above, so `not args.ci` here is just documenting that
    # invariant, not re-deriving it.
    serve = args.serve or (console_port is not None and not args.ci)
    # An admin-start Bit never leaves SETUP on its own, so a CI run of one
    # would sit out its window and exit green without ever running. Under
    # --ci that implies the start-after-grant hit, unless the caller opted
    # out explicitly. Non-CI runs and non-admin Bits are untouched, and
    # --handshake-devices stays an explicit choice.
    start_after_grant = args.start_after_grant
    if (args.ci and bit_cfg.start.when == "admin"
            and not args.no_start_after_grant):
        start_after_grant = True
    return StackConfig(
        log_dir=log_dir, arco_command=args.arco_command,
        devices=devices, ensemble=args.ensemble,
        setup_seconds=args.setup_seconds, seconds=seconds,
        horizon=args.horizon, echo=not args.ci,
        console_port=console_port, room_type=room_type, config=args.config,
        bit=bit, node=node, node_explicit=args.node is not None,
        devices_explicit=args.devices is not None,
        device_instrument=device_instrument,
        manual_devices=manual_devices,
        open_urls=args.open, profile=args.profile,
        serve=serve,
        persist_shrooms=args.persist_shrooms,
        www_port=args.www_port, web_build=args.web_build,
        start_after_grant=start_after_grant,
        handshake_devices=args.handshake_devices,
        expect_scored=args.expect_scored,
        wait_for_roles=(args.expect_scored is not None
                        or not (bit_cfg.start.when == "admin"
                                and not start_after_grant)),
        watch_parent=not args.detach)


def _failing_log_key(result: RunResult) -> str | None:
    """Which of result.logs the failure is actually about.

    Deriving this from the stage name alone only works for the two control
    stages: "control-ready" and "control-setup" both reduce to "control",
    and "control" IS a real log key. It does not work for the device
    stages -- "device-sync" and "device-join" both reduce to "device", and
    no log is ever keyed "device"; devices are keyed "ie1", "ie2", and so
    on. run() writes every device-stage detail as f"{tee.name} ..." (or
    f"{tee.name}: ..." for the two _failed_marker cases), so the failing
    device's own name is always the detail's first word. Parsing that is
    what actually finds the right log; guessing from the stage prefix
    does not.
    """
    if result.stage.startswith("control"):
        return "control"
    if not result.detail:
        return None
    first_word = result.detail.split(None, 1)[0].rstrip(":")
    return first_word if first_word in result.logs else None


def format_failure(result: RunResult, tail_lines: int = 20) -> str:
    lines = [
        "",
        "=" * 70,
        f"STACK RUN FAILED at stage {result.stage!r}",
        result.detail,
        "",
    ]
    for name, path in result.logs.items():
        lines.append(f"  {name}: {path}")
    lines.append("")
    failing = result.logs.get(_failing_log_key(result)) or \
        next(iter(reversed(list(result.logs.values()))), None)
    if failing:
        lines.append(f"last {tail_lines} lines of {failing}:")
        try:
            with open(failing, encoding="utf-8") as handle:
                for line in handle.read().splitlines()[-tail_lines:]:
                    lines.append(f"  | {line}")
        except OSError as exc:
            lines.append(f"  (could not read: {exc})")
    lines.append("=" * 70)
    return "\n".join(lines)


def main() -> None:
    sigterm_as_keyboard_interrupt()
    args = parse_args()

    if args.list_bits:
        registry = discover_registry(args.config)
        print_bit_list(registry)
        raise SystemExit(0)

    cfg = config_from_args(args)

    if not ensure_o2litepy():
        print(f"run_stack needs o2litepy and could not find it, even after "
              f"falling back to {ARCO_PYTHONPATH}. Is the arco checkout "
              f"present there? Otherwise re-run with PYTHONPATH pointing "
              f"at it.", file=sys.stderr)
        raise SystemExit(1)

    # Before anything spawns (web-build staging, Control, Arco): a host
    # without avahi-daemon only fails 60 s later as a nameless readiness
    # timeout. Exports MM_HOST_PREFLIGHT_DONE so Control's child skips it.
    run_preflight()

    if cfg.web_build:
        stage_web_build(cfg.web_build, os.path.join(REPO_ROOT, "www"))

    print(f"logs: {cfg.log_dir}")
    result = run(cfg)
    if result.ok:
        for url in result.urls:
            print(f"  browser surface: {url}")
        for url in result.room_urls:
            print(f"  room surface (open from the Console): {url}")
        print(f"stack run {result.stage}; logs in {cfg.log_dir}")
        return
    print(format_failure(result), file=sys.stderr)
    raise SystemExit(1)


if __name__ == "__main__":
    main()
