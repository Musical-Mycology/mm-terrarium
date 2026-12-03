"""python -m harness.terrarium_boot -- boot a Terrarium into a TEST Room,
simulator included. The first real entry point for
docs/superpowers/specs/2026-08-10-room-concept-and-load-sequence-design.md
and its follow-up,
docs/superpowers/specs/2026-08-10-terrarium-visualization-simulator-design.md.

This script constructs the o2lite transport Control rides on (pyarco's
connection, synced by arco.initialize() inside build()) and starts it after
build() returns; see build()'s docstring for the ordering.
"""

from __future__ import annotations

import functools
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable

from control.arco_process import ArcoProcess
from control.bit_config import StartCondition
from control.bit_registry import BitRegistry, print_bit_list
from control.boot_config import BootConfig
from control.engine import BitLoadError, GameServer
from control.join_info import build_join_info
from control.room_binding import RoomBindingRegistry
from control.run_profile import RunProfile, deep_merge_overrides, parse_profile
from control.simulator_process import SimulatorProcess
from control.lobby import TERRARIUM_ADMIN
from control.start_condition import scored_count, timer_decision
from control.state import State
from control.teardown import TeardownStack
from control.terrarium import Terrarium, TerrariumState
from control.terrarium_config import (TerrariumConfig, load_terrarium_config,
                                      resolve_bit_roots)
from devicelink.agent import DeviceLinkAgent
from harness import markers
from harness.arco_paths import ARCO_PYTHONPATH
from harness.host_preflight import run_preflight
from harness.signals import parent_is_gone, sigterm_as_keyboard_interrupt
from harness.tick_pacer import TickPacer
from harness.www_server import WWW_PORT, WwwServer, lan_ip

LOG_FORMAT = "%(levelname)s %(name)s: %(message)s"


def configure_logging(level: int = logging.INFO, stream=None) -> logging.Handler:
    """Route every `logging` call in the Control process to stderr, which
    run_stack merges into control.log. Nothing configured the root logger
    before 2026-09-08, so every logger.warning in control/engine.py and
    devicelink/agent.py (refused gesture stamps, ROOM cues with no Room
    bound, dropped frames) was silently discarded in a live run. INFO is
    quiet here: a few info sites exist in the runtime path, and a Bit's own
    INFO lines (a judged gesture, say) are the point.

    Idempotent: a second call returns the handler the first installed,
    so tests that call main() do not stack handlers."""
    root = logging.getLogger()
    for existing in root.handlers:
        if getattr(existing, "terrarium_boot", False):
            return existing
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    handler.terrarium_boot = True
    root.addHandler(handler)
    if root.level == logging.NOTSET or root.level > level:
        root.setLevel(level)
    return handler


# Arco is launched from here so it reads the committed
# arcoserver/arco_server_prefs.json (Arco reads prefs from its cwd) and
# serves ../www on ARCO_HTTP_PORT. tests/test_arcoserver.py pins the file.
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ARCOSERVER_DIR = os.path.join(REPO_ROOT, "arcoserver")
ARCO_HTTP_PORT = 8080


def resolve_room_spec(room_name: str, config: TerrariumConfig | None = None, *,
                      config_path: str = "terrarium.toml"):
    """Look up room_name in `config` (a loaded TerrariumConfig), or, if
    `config` is omitted, in the shipped terrarium.toml (or `config_path`) --
    raising a located error listing the valid names on a miss. The --room
    flag's VALUE is a plain config-name string (there is no enum); this is
    where that string becomes a real RoomSpec."""
    if config is None:
        config = load_terrarium_config(config_path)
    try:
        return config.rooms[room_name]
    except KeyError:
        valid = ", ".join(sorted(config.rooms))
        raise SystemExit(
            f"unknown room {room_name!r}; available: {valid}") from None


def sim_dev(fixture: str) -> str:
    """Deterministic o2lite service name per fixture -- unique per fixture,
    which is the entire reason each is spawned as its own client (design
    spec section 3)."""
    return f"sim-room-{fixture}"


class _O2SimulatorFactory:
    """Spawns the Room simulator as an o2lite client. Reuses
    harness/o2_shroom.py with --no-join: Control has already recorded this
    dev as the bound Room before the process is spawned, so there is no
    Registration Node to tap. Called once per fixture.

    `room_type` may be a plain string or a zero-argument callable, resolved
    at spawn time (not construction time): a callable lets a Console
    `load_room` of a different Room than the boot room spawn fixtures for
    the Room actually being loaded, rather than the boot room (D4)."""

    def __init__(self, ensemble: str, *, popen=subprocess.Popen,
                 room_type: "str | Callable[[], str]" = "TEST") -> None:
        self._ensemble = ensemble
        self._popen = popen
        self._room_type = room_type
        self.processes: list[SimulatorProcess] = []

    def __call__(self, teardown, fixture: str, *, record=None) -> str:
        # -u is required: without it this child's stdout is block-buffered,
        # so its exit report is lost on an ungraceful exit and
        # harness/run_stack.py cannot watch it for readiness markers.
        #
        # --exit-with-parent is what stops this subprocess outliving the
        # Terrarium. An orphan keeps its browser canvas open, reconnects to
        # the next Arco (o2litepy reconnects on its own) and claims this
        # fixture's dev name there, so the NEXT run's simulator for that
        # fixture is refused by O2 and renders nothing. Passing our own pid
        # covers the case teardown cannot: an external SIGKILL of this
        # process.
        dev = sim_dev(fixture)
        room_type = self._room_type() if callable(self._room_type) \
            else self._room_type
        process = SimulatorProcess(
            [sys.executable, "-u", "-m", "harness.o2_shroom",
             "--dev", dev, "--ensemble", self._ensemble, "--no-join",
             "--exit-with-parent", str(os.getpid()),
             "--room-type", room_type, "--fixture", fixture],
            popen=self._popen, record=record)
        process.start()
        teardown.push(f"simulator-{fixture}", process.shutdown)
        self.processes.append(process)
        return dev


class TerrariumBuildFailure(Exception):
    """A load_room refusal surfaced by build(). Successor to
    control.boot.BootFailure -- boot() (and BootFailure with it) is gone as
    of this Task; build() now drives control.terrarium.Terrarium directly."""


def _arco_popen(args):
    """The popen Arco is spawned with. Both variants launch from
    ARCOSERVER_DIR; --arco-pty adds the controlling terminal curses needs."""
    if args.arco_pty:
        from control import arco_process

        log_path = args.arco_log

        def popen(command):
            return arco_process.pty_popen(command, log_path=log_path,
                                          cwd=ARCOSERVER_DIR)
        return popen
    if args.arco_log:
        print("--arco-log needs --arco-pty; ignoring", file=sys.stderr)
    return functools.partial(subprocess.Popen, cwd=ARCOSERVER_DIR)


def _admin_store_for(config_path, terrarium_config=None):
    """The applied-admin-devices store beside the config file (box contract
    2026-11-23 section 4.10), or None when no config path is known. Reads
    the file once; never writes terrarium.toml.

    The file must have been applied for this box: its terrarium_name must
    be [terrarium] name and, when there is an [uplink] table, its
    tenant_slug must be [uplink] tenant_slug. Otherwise (a renamed box, a
    changed tenant, a copied config directory) it reads as absent and boot
    uses [admin] devices, as for a corrupt file."""
    if config_path is None:
        return None
    from control.admin_devices_store import APPLIED_FILENAME, AdminDevicesStore
    terrarium_name = tenant_slug = None
    if terrarium_config is not None:
        terrarium_name = terrarium_config.name
        if terrarium_config.uplink is not None:
            tenant_slug = terrarium_config.uplink.tenant_slug
    return AdminDevicesStore(
        os.path.join(os.path.dirname(os.path.abspath(config_path)),
                     APPLIED_FILENAME),
        tenant_slug=tenant_slug, terrarium_name=terrarium_name)


def _print_session_replaced(message: str) -> None:
    print(f"{markers.SESSION_REPLACED} {message}", flush=True)


def _build_uplink(terrarium_config, gs, registry, terrarium, runs_dir, *,
                  clients_live=None, config_path=None, admin_store=None):
    """Spec 2026-09-13 section 6.5: an [uplink] table is the switch. No
    table, no agent. An empty url means LogTransport (frames logged, the
    journal grows, nothing trimmed). The journal lives directly under
    runs_dir so it outlives any single run; with run records off (runs_dir
    None) there is no journal and the box keeps no state. clients_live is
    main()'s closure, shared with the Console: a broker unload_room is
    refused while Control's Arco clients are live (D7). config_path is the
    --config file: the applied admin list lives beside it. main() passes the
    one store it also gave build(), so both read the same object; with
    neither config_path nor admin_store there is no store."""
    cfg = terrarium_config.uplink
    if cfg is None:
        return None
    from uplink.journal import JOURNAL_FILENAME, Journal
    from uplink.link import UplinkAgent
    from uplink.protocol import UplinkIdentity
    from uplink.transport import LogTransport, WebSocketTransport
    log = logging.getLogger(__name__)
    # At DEBUG the websockets library logs the handshake request headers,
    # X-Fairyring-Secret among them. Keep it at INFO or quieter whatever the
    # root level, so a debug run never writes the secret to control.log.
    ws_logger = logging.getLogger("websockets")
    if ws_logger.level == logging.NOTSET or ws_logger.level < logging.INFO:
        ws_logger.setLevel(logging.INFO)
    if cfg.url and not cfg.url.startswith("wss://"):
        log.warning("uplink: [uplink] url is not wss://, so the uplink "
                    "secret will travel unencrypted")
    identity = UplinkIdentity(cfg.tenant_slug, terrarium_config.name, cfg.secret)
    transport = (WebSocketTransport(cfg.url, headers=identity.headers())
                 if cfg.url else LogTransport())
    journal = (Journal(os.path.join(runs_dir, JOURNAL_FILENAME))
               if runs_dir is not None else None)
    if journal is None:
        log.warning(
            "uplink: run records are off, so bit_completed is not journaled")
    if admin_store is None:
        admin_store = _admin_store_for(config_path, terrarium_config)
    return UplinkAgent(gs, transport, registry=registry, terrarium=terrarium,
                       identity=identity, journal=journal, lan_ip=lan_ip,
                       clients_live=clients_live, admin_store=admin_store,
                       notify=_print_session_replaced)


def _pump_uplink(uplink) -> None:
    """One uplink tick: reconnect on the backoff schedule, then drain
    inbound commands. Called wherever console_agent.poll() is.

    maintain_connection()/poll() promise never to raise, but a bug in
    either -- or in agent code they call into -- must not unwind the
    caller's wait loop and tear the venue box down (see the design
    spec's fix wave, finding 1). Belt-and-suspenders: catch here too, and
    log once with the traceback."""
    if uplink is None:
        return
    try:
        uplink.maintain_connection()
        uplink.poll()
    except Exception:
        logging.getLogger(__name__).exception(
            "uplink pump raised; leaving the venue box running")


def _start_www_server(args, teardown, *, server_cls=WwwServer, ip=lan_ip,
                      o2proc=None, room_loading=None):
    """Serve www/ to guest phones (spec section 4.1). Independent of Arco
    and the transport; constructed through `server_cls` so the wiring is
    testable without a socket. Returns the server, or None when
    --www-port 0 turned it off or the port could not be bound.

    A bind failure is a warning, never fatal: the guest page is one
    surface of the stack, and a stale process holding 8788 must not stop
    the Terrarium from booting for the devices already on the wire.
    Nothing is pushed onto the teardown stack in that case, because there
    is no running server to stop."""
    if args.www_port == 0:
        return None
    server = server_cls(os.path.join(REPO_ROOT, "www"), host="0.0.0.0",
                        port=args.www_port)
    server.o2proc = o2proc
    server.room_loading = room_loading   # both read by start()
    try:
        server.start()
    except OSError as exc:
        print(f"WARNING: guest page not served: www server could not bind "
              f"port {args.www_port}: {exc}", file=sys.stderr, flush=True)
        return None
    teardown.push("www-server", server.stop)
    print(f"{markers.WWW_URL} {server.url(ip())} "
          f"(guest page; o2ws goes to Arco on {ARCO_HTTP_PORT})", flush=True)
    return server


def _room_loading_probe(terrarium):
    """The zero-arg callable GET /prepare polls from the www handler thread
    to answer 409 while a Room load blocks the tick. It reads one attribute
    (an atomic reference read under the GIL), never calls into the
    Terrarium, so it is safe off the tick thread and needs no lock."""
    return lambda: terrarium.state is TerrariumState.ROOM_LOADING


def _o2proc_lookup(ensemble):
    """Live zeroconf lookup of the local Arco's O2 process name. A module
    seam so tests never browse the network; imported lazily because
    zeroconf/netifaces are not needed unless a Room goes ready."""
    from harness.o2proc_lookup import find_local_arco
    return find_local_arco(ensemble)


def _o2proc_holder(args, config):
    """The holder GET /o2proc serves, or None when the www server is off and
    nothing would serve it. Created before the server so it can be handed to
    _start_www_server; the watcher is registered only once that bound."""
    if args.www_port == 0:
        return None
    from harness.o2proc_lookup import O2ProcHolder
    return O2ProcHolder(config.o2_ensemble)


def _register_o2proc(holder, config, terrarium):
    """Fill `holder` from the Room's Arco (for firmware on a network that
    blocks mDNS). The watcher is seeded because --room loads the Room before
    any observer exists."""
    from harness.o2proc_lookup import O2ProcWatcher
    watcher = O2ProcWatcher(
        holder, lookup=lambda: _o2proc_lookup(config.o2_ensemble))
    terrarium.add_observer(watcher)
    watcher.seed(terrarium.state)


def make_arco_process_cls(arco_popen, settle: float):
    """The harness's ArcoProcess factory: injects the pty popen and the
    post-start settle. Must accept every kwarg Terrarium.load_room passes --
    it threads record= (control/run_record.py) whenever run records are on,
    which is the default; a factory without it fails every live launch."""
    def arco_process_cls(command, *, record=None):
        proc = ArcoProcess(command, popen=arco_popen, record=record)
        if settle <= 0:
            return proc
        started = proc.start

        def start_then_settle():
            started()
            time.sleep(settle)

        proc.start = start_then_settle
        return proc

    return arco_process_cls


def _artnet_outputs(terrarium_config, clock):
    """terrarium.toml's [[artnet]] entries as the agent's outputs_for, or
    None when there are none. The import is local so a box with no Art-Net
    output never touches the Art-Net module."""
    outputs = getattr(terrarium_config, "artnet_outputs", ())
    if not outputs:
        return None
    from devicelink.artnet_sink import outputs_factory
    return outputs_factory(outputs, clock=clock)


def build(config: BootConfig, bit_registry: dict, *, arco_command: list,
         room_binding: RoomBindingRegistry, room_spec=None,
         terrarium_config: TerrariumConfig | None = None,
         transport, clock, arco_process_cls=ArcoProcess,
         simulator_popen=subprocess.Popen, room_audio=None,
         on_join_denied=None,
         binding_store_path: str | None = None,
         runs_dir: str | None = None, run_id: str | None = None,
         arco_ready_timeout: float | None = None,
         admin_store=None):
    """Construct the whole stack, including a control.terrarium.Terrarium.
    Returns (game_server, devicelink_server, devicelink_agent, arco_process,
    teardown, terrarium) -- slot 2 is the transport (o2lite is the only
    mode; there is no separate devicelink server object).

    room_spec: the Room to load immediately, exactly like the old boot()
    always did -- given, this behaves as before (arco_process is the live
    ArcoProcess once load_room succeeds). None boots the Terrarium to
    NO_ROOM instead and returns arco_process=None: main()'s NO_ROOM wait
    loop is what loads a Room later, via terrarium.load_room() (Console- or
    CLI-driven, see harness/terrarium_boot.py's main()).

    terrarium_config: the full multi-room TerrariumConfig (every room in
    terrarium.toml, not just the one being loaded) -- what the Console's
    room list and resolve_room_spec's "unknown room" listing read. Falls
    back to a single-room config wrapping `room_spec` (or an empty one, if
    room_spec is also None) when omitted, so every existing caller that
    only ever passed room_spec is unaffected.

    room_audio: an already-constructed AudioBridge. Default None builds a
    real one backed by ArcoSynthPool -- lazily imported, exactly like
    harness/arco_synth.py already does elsewhere, so this module costs
    nothing when Arco/pyarco are absent. Tests inject an
    AudioBridge(FakePool()) instead, so no test ever attempts a real pyarco
    import or calls ArcoSynthPool.start() (which FakePool has no equivalent
    of -- it needs no live connection to fake). Audio is unconditionally on
    once real (design spec section 3): there is no --audio-style opt-out.

    transport: an already-adopted, not-yet-started O2LiteTransport (see
    devicelink/o2_transport.py) -- required, not optional: o2lite is the
    only mode, there is no socket to listen on. The connection is pyarco's,
    clock-synced by arco.initialize() inside room_audio's ArcoSynthPool.
    start() below, and the caller starts the transport on it AFTER this
    function returns -- and therefore registers its teardown then, so it
    stops before everything registered here. This function never
    constructs or starts an O2LiteTransport itself.

    clock: required, not optional -- an omitted or defaulted clock is
    exactly how the two-clocks bug of 2026-08-13 happened (Control stamped
    frames off time.monotonic while the device ticked on the O2 clock).
    Threaded straight through to DeviceLinkAgent: Control stamps every
    frame's `when` off this clock (agent.py:253), and harness/o2_shroom.py
    ticks its device off the O2 clock, so the two must read the same clock
    or `when` is never reachable. In production this is o2lite.time_get,
    resolved by main() via _o2lite_module() and handed in as a plain
    callable, the same way it already hands in the started transport. This
    function still never imports o2litepy itself. Also threaded into the
    default (room_audio=None) AudioBridge below, for the same
    reason: DeviceLinkAgent._tick_audio() ticks room_audio against this
    same clock (agent.py), so a welcome cue's due time (set at on_grant,
    against AudioBridge's own clock) and its expiry check (at tick, against
    the agent's) have to agree.

    It is ALSO threaded straight into GameServer, because the engine now
    computes every cue's target time and reads this clock both for a
    self-driven cue's origin and for the fallback when a device did not
    stamp its gesture. The engine and the agent must read the same clock or
    a cue's time is unreachable -- the same failure this parameter was added
    to fix, one layer up."""
    teardown = TeardownStack()
    # o2lite mode is the only mode: there is no socket to listen on. The
    # connection is pyarco's, clock-synced by arco.initialize() inside
    # room_audio's ArcoSynthPool.start() below, and the caller starts the
    # transport on it AFTER this function returns -- and therefore
    # registers its teardown then, so it stops before everything here.
    factory = _O2SimulatorFactory(
        config.o2_ensemble, popen=simulator_popen,
        # Resolved at spawn time: `terrarium` is assigned below, before any
        # load_room can call this. loading_room is the Room being loaded
        # (Console-driven loads included); the boot room only as a fallback.
        room_type=lambda: (terrarium.loading_room or config.room_name or ""))

    if terrarium_config is None:
        rooms = {room_spec.name: room_spec} if room_spec is not None else {}
        terrarium_config = TerrariumConfig(
            schema=1, name="terrarium-boot", bit_paths=(), rooms=rooms,
            version="terrarium-boot")

    # The applied manifest list replaces [admin] devices once one exists.
    admin_devices = terrarium_config.admin_devices
    if admin_store is not None and admin_store.devices is not None:
        admin_devices = admin_store.devices
        logging.getLogger(__name__).info(
            "using the applied admin device list in place of [admin] "
            "devices: %d device(s), version %d", len(admin_devices),
            admin_store.version)
    gs = GameServer(bit_registry, room_binding=room_binding,
                    cue_horizon=config.cue_horizon, clock=clock,
                    carried_instruments=terrarium_config.instruments,
                    admin_devices=admin_devices)
    terrarium = Terrarium(
        terrarium_config, gs, room_binding, boot_config=config,
        arco_command=arco_command, arco_process_cls=arco_process_cls,
        simulator_factory=factory, binding_store_path=binding_store_path,
        runs_dir=runs_dir, run_id=run_id,
        arco_ready_timeout=arco_ready_timeout)

    if room_spec is not None:
        reason = terrarium.load_room(room_spec.name)
        if reason is not None:
            teardown.close()
            raise TerrariumBuildFailure(reason)
        # Room and Bit loaded together, exactly like the old boot() always
        # did -- every existing build() caller expects gs.state to already
        # be SETUP (via GameServer.load_bit) the instant build() returns
        # with a room_spec. A NO_ROOM build (room_spec is None) loads no
        # Bit either: main() defers that to whenever a Room actually
        # exists (see harness/terrarium_boot.py's main()). A bit_name of
        # None (terrarium_boot --no-bit) loads the Room only and leaves
        # the engine IDLE for the Console to load a Bit into.
        if config.bit_name is not None:
            try:
                bit_cls = bit_registry.get(config.bit_name)
                if bit_cls is None:
                    raise TerrariumBuildFailure(
                        f"unknown Bit {config.bit_name!r}")
                if terrarium.room.name not in bit_cls.room_types:
                    raise TerrariumBuildFailure(
                        f"Bit {config.bit_name!r} does not support "
                        f"{terrarium.room.name}")
                gs.load_bit(config.bit_name, config=config.bit_config)
            except BitLoadError as exc:
                if terrarium.state is TerrariumState.ROOM_READY:
                    terrarium.unload_room(force=True)
                teardown.close()
                raise TerrariumBuildFailure(f"Bit load failed: {exc}") from exc
            except BaseException:
                if terrarium.state is TerrariumState.ROOM_READY:
                    terrarium.unload_room(force=True)
                teardown.close()
                raise

    try:
        if room_audio is None:
            from control.audio import AudioBridge
            from harness.arco_synth import ArcoSynthPool
            pool = ArcoSynthPool() if config.arco_soundfont is None \
                else ArcoSynthPool(soundfont=config.arco_soundfont)
            # A NO_ROOM build has no Arco to connect to. The pool stays in
            # its pre-start state (same as after quiesce()); main()'s
            # restart_clients() starts it after the first Console
            # load_room (D1).
            if room_spec is not None:
                pool.start()
            room_audio = AudioBridge(pool, clock=clock)

        agent = DeviceLinkAgent(gs, transport, room_audio=room_audio,
                                horizon=config.cue_horizon, clock=clock,
                                on_join_denied=on_join_denied,
                                stale_timeout=config.stale_timeout,
                                outputs_for=_artnet_outputs(terrarium_config, clock))
    except BaseException:
        # A loaded Terrarium has already spawned Arco AND the simulator by
        # this point, and main() cannot clean either up: build() never
        # returns, so its `finally: shutdown(...)` has no handle at all.
        # Unwind terrarium.room_stack (via unload_room, if a Room is up)
        # THEN the process-level stack, each guarded so cleanup cannot mask
        # this failure. BaseException so a Ctrl-C during the ArcoSynthPool
        # connect -- which blocks for up to 30s -- is covered too.
        if terrarium.state is TerrariumState.ROOM_READY:
            terrarium.unload_room(force=True)
        teardown.close()
        raise

    return gs, transport, agent, terrarium.arco, teardown, terrarium


def shutdown(teardown, terrarium=None, *, pre_room_teardown=None) -> None:
    """Unwind everything, in reverse registration order, and report.

    THREE unwind phases now, in this order:

      1. `pre_room_teardown`, if given -- Control's own Arco CLIENTS: the
         o2lite transport, then (as of 2026-09-11) the AudioBridge and its
         ArcoSynthPool, which owns the pyarco o2lite connection the
         transport is a guest on. Both must close BEFORE Arco: the
         transport is Control's own o2lite client
         connection to the SAME Arco hub the Room simulator also talks to,
         and the repo's actual invariant (see control/teardown.py's own
         docstring) is "no client outlives the hub it is a guest on", not
         "Arco last". A client that outlives its hub is exactly the PR #24
         defect that invariant exists to prevent, and the transport is
         unambiguously a client of Arco here -- it must go first, ahead of
         `terrarium.room_stack` (which is where Arco itself lives).

         STEADY STATE EXCEPTION: a mid-run `unload_room` (a Console
         `unload_room`, or `_serve_rounds`'/`_serve_roomless`'s own
         "no-room" handling) does NOT close the o2lite transport -- only
         this function, at final process shutdown, does. That is safe
         specifically because the transport is Control's OWN long-lived
         connection to Arco, not scoped to any one Room: pyarco's
         o2lite connection dies with Arco regardless of whether a Room is
         currently loaded, so there is nothing for an intermediate
         unload_room to orphan by leaving the transport running across a
         Room cycle -- it simply keeps serving Control's own o2lite
         traffic (registration, non-Room devices) until the next
         load_room, or until this function finally stops it.

      2. `terrarium.room_stack`, via terrarium.unload_room(force=True) --
         only if a Room is actually loaded (ROOM_READY). unload_room
         aborts a non-IDLE Bit first (force=True mirrors the old
         single-stack shutdown()'s behavior: a still-RUNNING Bit is aborted
         on the way down rather than refusing to tear down), then closes
         room_stack, which holds only the per-fixture simulator
         subprocesses and Arco (simulators first, Arco last). The Room
         bridge is not on the stack: _RoomWiring unwires the agent when
         the Terrarium reaches NO_ROOM, after the stack has closed.

      3. The process-level `teardown` this module owns (the Console server
         and the www static server) -- neither has a hub dependency on the
         room stack, so ordering it after phase 2 is safe either way.
    """
    if pre_room_teardown is not None:
        for name, exc in pre_room_teardown.close():
            print(f"teardown step {name!r} failed: {exc!r}", file=sys.stderr)
    if terrarium is not None and terrarium.state is TerrariumState.ROOM_READY:
        reason = terrarium.unload_room(force=True)
        if reason is not None:
            print(f"unload_room on shutdown failed: {reason}", file=sys.stderr)
    for name, exc in teardown.close():
        print(f"teardown step {name!r} failed: {exc!r}", file=sys.stderr)


# Control's render tick. Paced to deadlines by TickPacer, never a fixed
# sleep after the work: see harness/tick_pacer.py for the measured cost.
_TICK_PERIOD = 1.0 / 44.0


def _pump(agent, console_agent, uplink) -> None:
    """One tick of agent, console and uplink pumping."""
    agent.poll()
    if console_agent is not None:
        console_agent.poll()
    _pump_uplink(uplink)


def _wait_in_setup(agent, setup_seconds: float, clock=time.monotonic,
                   sleep=time.sleep, parent_pid: int | None = None,
                   console_agent=None, arco=None, gs=None,
                   condition: StartCondition | None = None,
                   game_server=None, announce_swaps: bool = False,
                   terrarium=None, uplink=None, pacer=None) -> str:
    """Poll the transport for setup_seconds while the Bit sits in SETUP, so
    a device can validate a scored slot before run() closes the window.
    GameServer.handshake() validates scored slots only in SETUP (once
    RUNNING it denies `registration closed` and the device holds a jam
    role), and TestBit's `player` is scored, so without this window
    harness/o2_shroom.py never ends scored. setup_seconds <= 0 returns immediately (except for an
    "admin" condition, below), preserving the load-straight-into-run
    behavior; the value comes from --setup-seconds, else the Bit manifest's
    launch.setup_seconds. Driven by
    `./smoke-test.sh --open --devices 1` (harness/run_stack.py), whose
    --setup-seconds forwards to this same knob.

    parent_pid, when given, is checked every tick via harness/signals.py's
    parent_is_gone -- see F5 in the final review for why this reuses that
    predicate rather than a second one. A SIGKILLed or OOM-killed
    run_stack cannot signal this process, so the only way to notice is to
    keep asking. Returns "parent-gone" if that fired, so main() can skip
    straight to shutdown() instead of starting a round in a stack whose
    supervisor is already gone.

    console_agent, when given, is polled once per iteration too -- a device
    joining during SETUP is exactly what the console's registration view
    exists to show live.

    arco, when given, is drained every iteration. Every loop that holds
    while Arco is alive must drain Arco's pty: Arco is a curses app, an
    undrained pty blocks it mid-write, and a blocked Arco serves no clock
    sync, routes no messages and plays no audio. This loop not draining
    it froze whole rooms for the length of the hold (2026-08-20).

    terrarium, when given, refreshes `arco` to `terrarium.arco` at the top
    of every iteration via `_live_arco` -- a Console-driven Room switch
    mid-hold can replace the live Arco handle, and this loop must drain
    the NEW one from its very next iteration on (D3).

    gs, when given, is watched: the Console is a second driver, and if
    the operator moves the engine out of SETUP (Run, Abort) this hold
    yields immediately instead of letting main() call run() into a
    RUNNING engine.

    condition, when given together with game_server, is consulted once per
    iteration via control.start_condition.timer_decision (scored count read
    off game_server via scored_count). "players" conditions distinguish a
    genuinely-met threshold ("players-met") from a timeout resolution
    ("timeout-start"/"timeout-abort") by checking the same scored>=min_scored
    test timer_decision itself prioritizes -- see control/start_condition.py.
    An "immediate" condition's own elapsed>=setup_seconds threshold is the
    same instant as this function's own deadline, so "expired" always wins
    that race; a "players"/"operator" condition never produces "expired".

    announce_swaps, when true, prints `markers.CONTROL_ROUND_LOADED` for a
    Bit swapped in mid-hold by one console_agent.poll() carrying both an
    Abort and a LoadBit (SETUP -> IDLE -> SETUP with a new bit_name, never
    visible as a state change from outside). `_serve_rounds` always passes
    True (every serve-mode round announces itself); main()'s own round-1
    call passes `effective_serve` (a --console-port one-shot run still
    constructs a console_agent, so the swap can still happen there, but
    one-shot mode must announce nothing -- same gating as the other two
    CONTROL_ROUND_LOADED emit sites). The "state-changed" return itself
    always fires either way regardless of the flag, so the caller's
    handoff handling (a timer start through gs.request_start, or hand
    off) is unaffected by it.

    Returns "expired", "parent-gone", "state-changed", "players-met",
    "timeout-start", or "timeout-abort".

    An "admin" condition holds with no deadline of its own: `setup_seconds`
    is ignored for the expiry check (a zero/negative value no longer
    short-circuits this into an immediate "expired") and the countdown
    print says so instead of counting down, since there is nothing to
    count down to -- the hold only ends on a state change or the
    condition's own timeout_seconds via timer_decision.

    pacer, when given, replaces the default TickPacer(1/44) built on this
    function's own `sleep` (tests inject one); see harness/tick_pacer.py.
    """
    admin = condition is not None and condition.when == "admin"
    if setup_seconds <= 0 and not admin:
        return "expired"
    initial_bit_name = getattr(gs, "bit_name", None) if gs is not None else None
    start = clock()
    deadline = None if admin else start + setup_seconds
    next_countdown = start + 15.0
    if pacer is None:
        pacer = TickPacer(_TICK_PERIOD, sleep=sleep)
    while True:
        now = clock()
        if deadline is not None and now >= deadline:
            return "expired"
        if parent_is_gone(parent_pid):
            return "parent-gone"
        arco = _live_arco(terrarium, arco)
        if arco is not None:
            arco.poll()
        _pump(agent, console_agent, uplink)
        if gs is not None and gs.state is not State.SETUP:
            return "state-changed"
        if gs is not None and getattr(gs, "bit_name", None) != initial_bit_name:
            # A mid-hold operator Abort+LoadBit both queued for this single
            # console_agent.poll() lands gs back in SETUP with a NEW
            # bit_name in one step -- the state check just above never
            # observes SETUP leave SETUP, so it alone would let the
            # swapped-in Bit run with no "round loaded:" line at all
            # (round-review 2026-08-24 finding). This is the one place
            # that ever sees both the old and new bit_name, so it is the
            # handoff site: print the single line main()/`_serve_rounds`
            # would otherwise have missed for this round, then hand off
            # exactly like any other state-changed exit. The detection
            # itself runs unconditionally -- the swap is real and the
            # handoff still has to happen in one-shot mode too -- but the
            # print is gated on announce_swaps, same as the two other
            # CONTROL_ROUND_LOADED emit sites (main()'s round-1 line and
            # `_serve_rounds`'s own), so a --console-port one-shot run
            # (effective_serve False, but still with a console_agent)
            # never gets a "round loaded:" line one-shot mode never
            # promised.
            if announce_swaps:
                print(f"{markers.CONTROL_ROUND_LOADED} {gs.bit_name}",
                     flush=True)
            return "state-changed"
        if condition is not None and game_server is not None:
            scored = scored_count(game_server)
            decision = timer_decision(condition, scored=scored,
                                      elapsed=now - start,
                                      setup_seconds=setup_seconds)
            if decision is not None:
                if condition.when == "players" and scored >= condition.min_scored:
                    return "players-met"
                if decision == "start":
                    return "timeout-start"
                if decision == "abort":
                    return "timeout-abort"
        if now >= next_countdown:
            if deadline is None:
                print("SETUP open, waiting for an admin start", flush=True)
            else:
                print(f"SETUP open, {deadline - now:.0f}s remaining", flush=True)
            next_countdown = now + 15.0
        pacer.wait()


def _serve_until_done(gs, agent, arco, clock=time.monotonic,
                      sleep=time.sleep, parent_pid: int | None = None,
                      console_agent=None, terrarium=None, uplink=None,
                      pacer=None) -> str:
    """Tick until the Bit finishes, Arco dies, the parent is gone, or the
    Room goes down. Returns the reason.

    Four exit conditions, all deliberate:

    "no-room" -- `terrarium`, when given, is checked FIRST every iteration,
    ahead of `arco.poll()`: a Console hard abort or `unload_room` has
    already torn Arco down by the time this notices, so checking
    `arco.poll()` first would misreport an operator-driven room-down as
    "arco-exited" -- the same reasoning as `_wait_for_load`'s docstring for
    its own terrarium check.

    "completed" -- the Bit signalled done from update(dt), so the engine
    ran COMPLETING/UNLOADING synchronously and state is back to IDLE. The
    loop then keeps polling until the transport has no devices still
    closing, because release is ASYNCHRONOUS: a released device renders its
    closing fade over several ticks and only then receives /<dev>/release.
    Exiting the instant state hit IDLE would freeze every device on its
    last frame.

    "restarted" -- a Console or uplink RESTART landed mid-round: the
    engine left IDLE and is now in LOADING/LOADED/SETUP without this
    function having called run() again. Only a restart can do that while
    this function is running.

    "arco-exited" -- the Arco subprocess is gone. Fail loud: silent
    degradation in a venue is worse than a visible stop.

    "parent-gone" -- run_stack, which passes --exit-with-parent, is no
    longer this process's parent (SIGKILLed or OOM-killed). Checked here,
    not left to fall out of some other symptom, so the exit runs through
    this function's caller's `finally: shutdown(teardown)` instead of
    leaving Arco and the Room simulator running un-signalled in their own
    session -- the orphan class docs/upstream/2026-08-14-o2-service-and-
    discovery-report.md names as a venue-scale hazard. See
    harness/signals.py's parent_is_gone for why this compares against a
    recorded pid rather than watching getppid() for a change.

    console_agent, when given, is polled once per tick too, right after
    agent.poll() -- the same tick loop, so the console's picture of the run
    (bit status, Room frames, registration) is never more than one tick
    stale.

    pacer, when given, replaces the default TickPacer(1/44) built on this
    function's own `sleep` (tests inject one); see harness/tick_pacer.py.
    """

    def _exit(gs, agent):
        if gs.state in (State.LOADING, State.LOADED, State.SETUP):
            # Only a restart (Console or uplink) can put the engine here
            # while this function is running: run() was already called
            # before entry.
            return "restarted"
        if gs.state == State.IDLE and not getattr(agent, "closing", 0):
            return "completed"
        return None

    return _run_tick_loop(gs, agent, arco, _exit, parent_pid=parent_pid,
                          console_agent=console_agent, terrarium=terrarium,
                          uplink=uplink, pacer=pacer, sleep=sleep)


def _run_tick_loop(gs, agent, arco, exit_predicate, *,
                   parent_pid: int | None = None, console_agent=None,
                   terrarium=None, uplink=None, pacer=None,
                   sleep=time.sleep) -> str:
    """Shared body of `_wait_for_load` and `_serve_until_done`: tick
    agent/console/gs once per iteration, checking parent-gone, Room-down and
    Arco-liveness in that order every time (see both callers' docstrings
    for why that order matters).

    `exit_predicate(gs, agent)` is called once per iteration, after
    `gs.tick()`, and must return a non-None reason string the instant its
    caller's own exit condition is met, else None to keep looping.

    `parent_is_gone` is looked up as this module's own global on every
    call (not captured into a local), so a test's
    `monkeypatch.setattr("harness.terrarium_boot.parent_is_gone", ...)`
    is honored from the very next tick."""
    if pacer is None:
        pacer = TickPacer(_TICK_PERIOD, sleep=sleep)
    while True:
        arco = _live_arco(terrarium, arco)
        if parent_is_gone(parent_pid):
            return "parent-gone"
        if (terrarium is not None
                and terrarium.state is not TerrariumState.ROOM_READY):
            return "no-room"
        if arco.poll() is not None:
            return "arco-exited"
        _pump(agent, console_agent, uplink)
        gs.tick(1.0 / 44.0)
        reason = exit_predicate(gs, agent)
        if reason is not None:
            return reason
        pacer.wait()


def _wait_for_load(gs, agent, arco, *, clock=time.monotonic,
                   sleep=time.sleep, parent_pid: int | None = None,
                   console_agent=None, terrarium=None, uplink=None,
                   pacer=None) -> str:
    """Hold in IDLE until a console `load_bit` moves the engine out of it --
    the between-rounds counterpart to `_wait_in_setup`'s in-SETUP hold.

    Ticks agent/console/gs exactly like `_serve_until_done`'s loop body
    (parent-gone check, arco liveness, agent.poll(), console_agent.poll(),
    gs.tick()) so a starved Arco pty can never freeze this wait either --
    see `_serve_until_done`'s docstring for why that drain is load-bearing.

    Returns "loaded" the instant `gs.state` leaves IDLE (a console
    `load_bit` ran) -- immediately, with no tick at all, if the engine is
    already out of IDLE on entry (the first, CLI-selected round: main()
    has already loaded a Bit before this is ever called). Returns
    "parent-gone" or "arco-exited" on those conditions, same as
    `_serve_until_done`.

    terrarium, when given, is checked FIRST every iteration -- ahead of the
    arco liveness check -- and returns "no-room" the instant it is no
    longer ROOM_READY (a Console `unload_room` landed while this held
    IDLE). Checking it first matters: unload_room(force=True) has already
    shut down `arco` by the time this notices, so `arco.poll()` alone would
    misreport an operator-driven unload as "arco-exited". `_serve_rounds`
    threads this straight through so a --room-less serve loop returns to
    the NO_ROOM wait rather than treating an intentional unload as a crash.

    pacer, when given, replaces the default TickPacer(1/44) built on this
    function's own `sleep` (tests inject one); see harness/tick_pacer.py.
    """
    if gs.state is not State.IDLE:
        return "loaded"

    def _exit(gs, agent):
        return "loaded" if gs.state is not State.IDLE else None

    return _run_tick_loop(gs, agent, arco, _exit, parent_pid=parent_pid,
                          console_agent=console_agent, terrarium=terrarium,
                          uplink=uplink, pacer=pacer, sleep=sleep)


def _serve_rounds(gs, agent, arco, *, parent_pid: int | None = None,
                  console_agent=None, terrarium=None,
                  uplink=None) -> str:
    """The `--serve` round loop: load, hold, run, complete, repeat -- until
    the parent or Arco disappears. Each iteration is one round:

      1. `_wait_for_load` -- sit in IDLE until the Console loads a Bit.
      2. Read that round's own start condition and setup window off
         `gs.bit.config` (a console `load_bit` resolves overrides into this
         same BitConfig shape main() reads for round 1 -- see
         console.agent.ConsoleAgent). A Bit with no config (None) gets an
         immediate 0-second window, same as an unconfigured manifest.
      3. `_wait_in_setup` with that condition/window -- identical hold to
         round 1's, including its pty-drain and operator-driven
         state-change escape.
      4. "timeout-abort" -- the operator (or nobody) never met the start
         condition: `gs.abort()` and go straight to the next round rather
         than running an unmet Bit. Otherwise a timer start through
         `gs.request_start(None, TERRARIUM_ADMIN, "timer")`, but ONLY if the
         engine is still in SETUP -- the same operator-handoff guard
         main() applies to round 1, since the Console is a second driver
         that can move the engine on its own during the hold.
      5. `_serve_until_done` -- run to completion. "completed" (which
         covers an in-round operator abort too -- both land back in IDLE)
         loops back to step 1 for the next round.
    """
    def _end_round(bit_name, reason_text: str) -> None:
        """Announce the round's outcome (marker + console event). The
        automatic bit-cycle room recycle that used to follow was removed
        by the 2026-09-01 console-load-stabilization spec: a round ending
        must never churn Arco."""
        print(f"{markers.CONTROL_ROUND_ENDED} {bit_name} ({reason_text})",
             flush=True)
        if console_agent is not None:
            console_agent.announce_round_ended(bit_name, reason_text)

    while True:
        was_idle = gs.state is State.IDLE
        reason = _wait_for_load(gs, agent, arco, parent_pid=parent_pid,
                                console_agent=console_agent,
                                terrarium=terrarium, uplink=uplink)
        if reason != "loaded":
            return reason
        arco = _live_arco(terrarium, arco)
        if was_idle:
            # Only a round _wait_for_load actually watched leave IDLE gets
            # announced here -- the immediate-return case (state already
            # out of IDLE on entry) is round 1's CLI-selected Bit, which
            # main() has already announced once before calling in here.
            print(f"{markers.CONTROL_ROUND_LOADED} {gs.bit_name}",
                 flush=True)

        # Captured now: gs.bit_name is None again by the time this round
        # ends (the engine clears it on unload), so this is the only local
        # that can still name the round at _end_round() time.
        bit_name = gs.bit_name

        cfg = getattr(gs.bit, "config", None)
        cond = cfg.start if cfg else None
        setup = cfg.launch.setup_seconds if cfg else 0.0

        reason = _wait_in_setup(agent, setup, parent_pid=parent_pid,
                                console_agent=console_agent, arco=arco,
                                gs=gs, condition=cond, game_server=gs,
                                announce_swaps=True, terrarium=terrarium,
                                uplink=uplink)
        if reason == "parent-gone":
            return reason
        if reason == "timeout-abort":
            scored = scored_count(gs)
            gs.abort()
            _end_round(bit_name, f"timeout-abort ({scored} scored joined)")
            continue
        if gs.state is State.SETUP:
            gs.request_start(None, TERRARIUM_ADMIN, "timer")
        # else: the operator already drove the engine from the Console
        # during the hold -- a handoff, not an error (same guard main()
        # applies to round 1).

        arco = _live_arco(terrarium, arco)
        reason = _serve_until_done(gs, agent, arco, parent_pid=parent_pid,
                                   console_agent=console_agent,
                                   terrarium=terrarium, uplink=uplink)
        if reason in ("parent-gone", "arco-exited"):
            return reason
        if reason == "no-room":
            _end_round(bit_name, "aborted")
            return "no-room"
        if reason == "restarted":
            _end_round(bit_name, "restarted")
            print(f"{markers.CONTROL_ROUND_LOADED} {gs.bit_name}",
                 flush=True)
            continue
        _end_round(bit_name, "completed")
        print("round complete; waiting for next load", flush=True)


def _wait_for_room_ready(agent, terrarium, *, console_agent=None,
                         parent_pid: int | None = None,
                         sleep=time.sleep, uplink=None) -> str:
    """The NO_ROOM idle loop: main() falls in here when it booted with no
    --room. Polls the transport and the console at ~20 Hz until the
    Console loads a Room (terrarium.state becomes ROOM_READY) -- no Arco
    to drain here, unlike every other loop in this module: none is up yet
    in NO_ROOM, so the pty-drain discipline `_wait_in_setup`'s docstring
    describes is moot until a Room actually loads. Returns "ready" the
    instant ROOM_READY is observed -- immediately, with no poll at all, if
    it already is on entry (a respawned wait after `_serve_roomless`'s own
    inner `_serve_rounds` call returns "no-room") -- or "parent-gone"."""
    if terrarium.state is TerrariumState.ROOM_READY:
        return "ready"
    print(markers.CONTROL_NO_ROOM_WAIT, flush=True)
    while True:
        if parent_is_gone(parent_pid):
            return "parent-gone"
        agent.poll()
        if console_agent is not None:
            console_agent.poll()
        _pump_uplink(uplink)
        if terrarium.state is TerrariumState.ROOM_READY:
            return "ready"
        sleep(1.0 / 20.0)


def _serve_roomless(gs, agent, terrarium, *, console_agent=None,
                    parent_pid: int | None = None,
                    restart_clients=None, stop_clients=None,
                    uplink=None) -> str:
    """main()'s top-level loop for a NO_ROOM boot (no --room given): wait
    for the Console to load a Room (`_wait_for_room_ready`), then serve
    rounds against whatever that load produced
    (`_serve_rounds(terrarium=terrarium)` -- the same round machinery a
    --room launch falls into after its own CLI-selected round 1), looping
    back to the NO_ROOM wait whenever `_serve_rounds` returns "no-room" (a
    Console hard abort or `unload_room` mid-serve) instead of treating that
    as this process's terminal outcome. `terrarium.arco` is re-read fresh on
    every lap -- it is None in NO_ROOM and only becomes the live ArcoProcess
    once `_wait_for_room_ready` returns "ready".

    `stop_clients`, when given, is called on every "no-room" lap -- the room
    went down under live Arco clients, so `stop_clients()` stops the
    transport and drops the pool's dead-hub handles before this loops back
    to the NO_ROOM wait, marking them stopped for `restart_clients()` to
    notice.

    `restart_clients`, when given, is called on every "ready" lap. It is a
    no-op unless the clients were marked stopped -- either by this same
    `stop_clients()` on a prior "no-room" lap, or by a FAILED `recycle()`
    that already stopped Control's own transport/pool (client-before-hub)
    but had no hub left to restart them against. Without this, a later
    successful load_room would land in ROOM_READY with a live Arco but dead
    clients, silently, for the rest of the process. If the restart itself
    fails, this Room is unloaded (so ROOM_READY never lies about live
    clients) and the lap returns to the NO_ROOM wait instead of serving."""
    while True:
        reason = _wait_for_room_ready(agent, terrarium,
                                      console_agent=console_agent,
                                      parent_pid=parent_pid, uplink=uplink)
        if reason != "ready":
            return reason
        if restart_clients is not None:
            restart_reason = restart_clients()
            if restart_reason is not None:
                print(f"room client restart failed: {restart_reason}",
                     file=sys.stderr)
                terrarium.unload_room(force=True)
                continue
        reason = _serve_rounds(gs, agent, terrarium.arco,
                               parent_pid=parent_pid,
                               console_agent=console_agent,
                               terrarium=terrarium, uplink=uplink)
        if reason != "no-room":
            return reason
        if stop_clients is not None:
            stop_clients()


def _run_duration(args) -> float | None:
    """--hold wins over --seconds. A bare invocation (neither flag given)
    returns None rather than a hardcoded fallback -- main() only adds a
    `defaults.run_duration_seconds` override when this returns a value, so
    an unrequested run leaves the manifest's own default (or, absent one,
    the Bit's own hardcoded fallback -- TestBit's is still
    RUN_DURATION_SECONDS) untouched."""
    if args.hold:
        return float("inf")
    return args.seconds


class _LifecycleLogger:
    """Prints the device lifecycle (hello / join granted / released) to
    Control's stdout. Registered via gs.add_observer(), the same
    multi-observer seam console.agent.ConsoleAgent already rides -- so it
    sees exactly the same on_devices_change/on_registration_change payload
    shapes ConsoleAgent does (there is no per-call payload at all; both
    hooks are pure "something changed, go re-read gs" signals).

    Denials never reach this seam: GameServer.handshake() returns a
    refused JoinResult without ever touching registration state, so neither
    hook fires for a deny. Those print via DeviceLinkAgent's own
    on_join_denied sink instead -- see _print_join_denied below.

    A validation fires on_registration_change without touching
    assignments (it lands in gs.registration.validated), so it prints
    nothing here; the "join granted" lines print at RUNNING, when run()
    materializes validations and jam grants into assignments and notifies
    on_registration_change once.

    Derivation:
      - "device hello: <dev>" -- a dev appearing in gs.devices.all() that
        was not there the last time on_devices_change fired.
      - "device timed out: <dev>" -- the reverse: a dev that WAS in
        gs.devices.all() last time and is gone now. The only thing that
        removes a DevicePool entry is GameServer.reap_stale() (control/
        device_pool.py, control/engine.py), called every tick from
        DeviceLinkAgent.poll() -- so this line is unambiguous: it always
        means a device went silent past BootConfig.stale_timeout, never a
        graceful release (that only ever empties gs.registration.
        assignments, diffed separately below as "device released"). A
        timed-out player that held a role prints BOTH lines: "released"
        from the assignments diff and "timed out" from this one, which is
        accurate -- both things happened.
      - "join granted: <dev> -> <role> (<category>) via <node>" -- a dev
        whose (node, role, role_class) tuple in gs.registration.assignments
        is new or changed since the last on_registration_change. In
        practice that is RUNNING: the materialized scored and jam roles,
        and a later RUNNING walk-up's jam role.
      - "device released: <dev>" -- a dev that HAD an assignments entry
        last time but has none now. control/engine.py's on_release is a
        single transport-owned sink (already claimed by DeviceLinkAgent for
        the /release wire message), not a multi-observer event, so release
        can't ride that hook. GameServer._unload() releases every assigned
        device via registration.release_all() and notifies ONLY
        on_devices_change afterward (never on_registration_change) -- see
        engine.py's _unload(). So this diff runs in on_devices_change,
        against the assignments snapshot on_registration_change last left
        behind.

    A Room bind (role_class ROOM) normally never reaches this
    assignments diff as a grant: GameServer.handshake()'s Room-node branch
    notifies on_devices_change only (control/engine.py's _bind_room()), the
    same exclusion ConsoleAgent._non_room_counts() applies to the
    registration panel. The one exception is a dev that held a validation:
    binding it frees that reservation, so on_registration_change fires too
    and its ROOM assignment prints as "join granted ... (room)".
    """

    def __init__(self, game_server) -> None:
        self._gs = game_server
        self._last_devices: set = set()
        self._last_assignments: dict = {}

    def _current_assignments(self) -> dict:
        registration = self._gs.registration
        return dict(registration.assignments) if registration is not None else {}

    def on_devices_change(self) -> None:
        current_devs = {info.dev for info in self._gs.devices.all()}
        for dev in current_devs - self._last_devices:
            print(f"device hello: {dev}", flush=True)
        for dev in self._last_devices - current_devs:
            print(f"device timed out: {dev}", flush=True)
        self._last_devices = current_devs

        current_assignments = self._current_assignments()
        for dev in self._last_assignments:
            if dev not in current_assignments:
                print(f"device released: {dev}", flush=True)
        self._last_assignments = current_assignments

    def on_registration_change(self) -> None:
        registration = self._gs.registration
        current_assignments = self._current_assignments()
        for dev, value in current_assignments.items():
            if value == self._last_assignments.get(dev):
                continue
            node, role_name, role_class = value
            role = registration.role_table.roles[role_name]
            category = "scored" if role.scored else role_class.name.lower()
            print(f"join granted: {dev} -> {role_name} ({category}) "
                  f"via {node}", flush=True)
        self._last_assignments = current_assignments


def _join_info_provider(gs, *, ensemble: str, www_port: int, ip=lan_ip,
                        app_root: str | None = None):
    """The Console's Join card provider (console.agent.ConsoleAgent
    join_info=) and _JoinLogger's source: control/join_info.py's
    build_join_info over the LAN address, the two ports, the ensemble and
    the loaded Bit's launch.nodes, read fresh on every call. Returns None
    when the guest page is off (--www-port 0): there is nothing to join
    through. `app_root` is the www/ directory; app_present is whether a
    Flutter build sits under its app/."""
    root = app_root if app_root is not None else os.path.join(REPO_ROOT, "www")

    def provider():
        if www_port == 0:
            return None
        cfg = getattr(gs.bit, "config", None)
        nodes = tuple(cfg.launch.nodes) if cfg is not None else ()
        start_key = (cfg.start.key if cfg is not None
                    and cfg.start.when == "admin" else None)
        return build_join_info(
            lan_ip=ip(), www_port=www_port, arco_http_port=ARCO_HTTP_PORT,
            ensemble=ensemble, bit_name=gs.bit_name, nodes=nodes,
            app_present=os.path.isfile(os.path.join(root, "app", "index.html")),
            start_key=start_key)

    return provider


def _print_join_urls(provider) -> None:
    """One markers.JOIN_URL line per node of the loaded Bit; silent when
    the provider yields nothing (guest page off, or no Bit)."""
    info = provider()
    if not info:
        return
    for row in info["nodes"]:
        print(f"{markers.JOIN_URL} {row['role']} {row['node']} {row['url']}",
              flush=True)
    if info.get("start"):
        print(f"{markers.START_URL} {info['start']['url']}", flush=True)
        if info["start"].get("prepare_url"):
            print(f"{markers.PREPARE_URL} {info['start']['prepare_url']}",
                  flush=True)


class _JoinLogger:
    """GameServer observer: prints the JOIN_URL lines whenever a Bit reaches
    LOADED (a Console load in serve mode). Round 1's CLI-selected Bit loads
    inside build(), before any observer exists, so main() calls
    _print_join_urls once for it explicitly, like CONTROL_ROOM_LOADED."""

    def __init__(self, provider):
        self._provider = provider

    def on_state_change(self, old_state, new_state) -> None:
        if new_state is State.LOADED:
            _print_join_urls(self._provider)


class _TerrariumLogger:
    """Prints control.terrarium.Terrarium's Room lifecycle to Control's
    stdout: a `room loading: <stage>` line per progress notification (NOT
    a marker -- a variable count per load, same reasoning as BROWSE_URL's
    own), and the two markers that bookend a load --
    markers.CONTROL_ROOM_LOADED once ROOM_READY, markers.CONTROL_ROOM_UNLOADED
    once back to NO_ROOM from a Room that was actually loaded (never for
    the process's own boot-time NO_ROOM start).

    Registered on `terrarium` right after main() gets it back from build(),
    so it is live for every CONSOLE-driven load/unload from then on. A
    CLI-selected round-1 Room (--room) loads INSIDE build(), before this
    observer exists to see it -- main() prints that one round's
    CONTROL_ROOM_LOADED line itself, right after build() returns, the same
    pattern harness/terrarium_boot.py already used for
    markers.CONTROL_ROUND_LOADED's own round-1 line. `_last_room_name` is
    seeded from `terrarium.room` at construction for exactly that reason:
    a LATER unload of that same CLI-loaded Room must still have a name to
    print, despite this observer having missed the load itself.
    """

    def __init__(self, terrarium) -> None:
        self._terrarium = terrarium
        self._last_room_name = (
            terrarium.room.name if terrarium.room is not None else None)

    def on_room_load_progress(self, stage: str) -> None:
        print(f"room loading: {stage}", flush=True)

    def on_terrarium_state_change(self, old_state, new_state) -> None:
        if new_state is TerrariumState.ROOM_READY:
            self._last_room_name = self._terrarium.room.name
            print(f"{markers.CONTROL_ROOM_LOADED} {self._last_room_name}",
                 flush=True)
        elif (new_state is TerrariumState.NO_ROOM
              and old_state is TerrariumState.ROOM_UNLOADING):
            print(f"{markers.CONTROL_ROOM_UNLOADED} {self._last_room_name}",
                 flush=True)


class _RoomWiring:
    """Keeps `agent` (a devicelink.agent.DeviceLinkAgent) in sync with
    Terrarium's Room lifecycle for every load/unload AFTER construction.

    build() already wires a CLI-selected round-1 Room (--room) correctly:
    it loads the Room (and the Bit) before ever constructing `agent`, so
    DeviceLinkAgent's own __init__-time _setup_room() sees a live gs.room
    and needs no help. This observer exists for the case build() cannot
    cover -- a NO_ROOM boot, where `agent` is constructed with no fixture
    sessions at all because no Room exists yet. Left unwired, a Room that
    loads later (a Console `load_room`) would never get a light session or
    an audio grant, and console.agent.ConsoleAgent's own controllers
    read-out (which calls DeviceLinkAgent.controllers() live on every
    render, see its _current_room()) would have nothing to read either --
    see devicelink.agent.DeviceLinkAgent.rewire_room's own docstring for
    the full picture.

    restart_clients, when given, runs FIRST on ROOM_READY: Control's own
    Arco clients (the o2lite transport and the ArcoSynthPool) must be up
    before rewire_room() grants the Room's audio, or the grant raises
    'ArcoSynthPool.start() must run before acquire()' (live, 2026-09-11).
    A restart reason skips the rewire and is logged, and remembers the skip
    (`_pending_rewire`) rather than dropping it on the floor: the driver
    that loaded the Room (_serve_roomless, or ConsoleAgent's load_bit hook)
    retries the restart itself, and either unloads the Room when it fails
    again or, on a later successful retry, calls this observer's own
    `on_clients_restarted()` to finish the rewire this method skipped (see
    that method's docstring -- Important #3 review finding: without this,
    a Room stuck at "restarted late" never gets its audio grant at all).

    The two paths meet when ROOM_READY re-fires while a rewire is still
    pending: main()'s restart_clients closure calls on_clients_restarted()
    from INSIDE a successful restart, so by the time restart_clients()
    returns here the rewire has already happened. The ROOM_READY branch
    checks for exactly that (pending going True to False across the call)
    and does not rewire a second time -- one Room, one light session, one
    audio grant."""

    def __init__(self, agent, terrarium, restart_clients=None) -> None:
        self._agent = agent
        self._terrarium = terrarium
        self._restart_clients = restart_clients
        self._pending_rewire = False

    def on_terrarium_state_change(self, old_state, new_state) -> None:
        if new_state is TerrariumState.ROOM_READY:
            if self._restart_clients is not None:
                was_pending = self._pending_rewire
                reason = self._restart_clients()
                if reason is not None:
                    self._pending_rewire = True
                    logging.getLogger(__name__).error(
                        "room clients failed to restart: %s", reason)
                    return
                if was_pending and not self._pending_rewire:
                    # on_clients_restarted() ran inside that restart and
                    # already did this rewire (see the class docstring).
                    return
            self._pending_rewire = False
            self._agent.rewire_room()
        elif new_state is TerrariumState.NO_ROOM:
            self._pending_rewire = False
            self._agent.unwire_room()

    def on_clients_restarted(self) -> None:
        """Called by main()'s restart_clients closure after a SUCCESSFUL
        restart. If this observer skipped rewire_room() because the restart
        attempt inside load_room failed, and a later retry (the agent's hook
        or _serve_roomless) succeeded, the Room is ROOM_READY with live
        clients and no sessions: do the rewire now, exactly once."""
        if not self._pending_rewire:
            return
        terrarium = self._terrarium
        if (terrarium is not None
                and terrarium.state is not TerrariumState.ROOM_READY):
            self._pending_rewire = False
            return
        self._pending_rewire = False
        self._agent.rewire_room()


def _print_join_denied(dev: str, node: str, reason: str) -> None:
    """DeviceLinkAgent's on_join_denied sink (see devicelink/agent.py's
    _notify_join_denied, called at the deny reply's send site and guarded
    there so a raise here can never cost the device its /deny reply).
    Denials never touch registration state, so _LifecycleLogger's
    engine-observer seam above never sees them -- this is Control's only
    stdout line for a denial.

    Lowercase "join denied:" is deliberate and load-bearing: the DEVICE-side
    marker is harness/markers.py's DEVICE_JOIN_DENIED = "JOIN DENIED:", and
    harness/run_stack.py matches markers as plain substrings of a child's
    stdout. Uppercasing this line to "match" would make Control's own
    stdout satisfy the device's readiness marker and desync run_stack's
    bookkeeping -- keep the casing apart."""
    print(f"join denied: {dev} -> {node} ({reason})", flush=True)


def _recycle_room(terrarium, *, transport, pool=None, o2lite=None):
    """Recycle the active Room with Control's own Arco clients handled in
    the only survivable order. Control is a client of the hub it is about
    to kill, twice over in o2lite mode: the O2LiteTransport (game/actl on
    pyarco's o2lite singleton) and the ArcoSynthPool (a Flsyn and voices
    on the dying Arco). Client-before-hub (control/teardown.py's
    invariant) demands both stop BEFORE the unload; the relaunch mirrors
    process launch order -- pool.start() first (arco.initialize() blocks
    until clock sync with the NEW hub), then transport.start(o2lite)
    (which asserts a synced clock and re-claims actl,game).

    Returns None on success, else the reason string (never raises). On
    failure the restarts are skipped: there is no hub to restart against,
    and a caller should treat the reason like a Console unload_room --
    back to the NO_ROOM wait. Unwired: only tests call this; a round
    ending never recycles the Room (see Terrarium.recycle_room)."""
    transport.stop()
    if pool is not None:
        pool.quiesce()
    reason = terrarium.recycle_room()
    if reason is not None:
        return reason
    return _restart_room_clients(transport=transport, pool=pool,
                                 o2lite=o2lite, pump=_arco_pump(terrarium))


def _arco_pump(terrarium):
    """The pty-drain hook for transport.start(): the live Arco handle's
    poll(), or None before a Room (and its Arco) exists."""
    arco = getattr(terrarium, "arco", None)
    return arco.poll if arco is not None else None


def _live_arco(terrarium, arco):
    """The Arco handle a serve loop should poll THIS iteration: prefers
    `terrarium.arco` (the terrarium's own current handle) over the loop's
    own, possibly-stale, `arco` local. A Console room switch inside
    `console_agent.poll()` can replace `terrarium.arco` with a brand new
    handle for the new Room mid-iteration; a loop that keeps polling its
    original `arco` local after that switch is polling a handle the
    terrarium has already moved on from (D3). Falls back to `arco`
    unchanged when no `terrarium` is given, or (same as `_arco_pump`'s own
    getattr) when it has no `.arco` attribute at all -- several tests drive
    these loops with minimal terrarium doubles that only model `.state`."""
    if terrarium is not None:
        return getattr(terrarium, "arco", arco)
    return arco


def _restart_room_clients(*, transport, pool=None,
                          o2lite=None, pump=None) -> str | None:
    """The restart half of `_recycle_room` (pool.start() then
    transport.start(o2lite), process-launch order -- see `_recycle_room`'s
    docstring), factored out so `_serve_roomless` can also call it (via
    `restart_clients`) after a plain Console `load_room` that follows
    anything that stopped these clients without restarting them: a
    Console unload or hard abort, a NO_ROOM boot, or (tests only) a FAILED
    recycle. Otherwise a later successful load lands in ROOM_READY with a
    live Arco but Control's own clients still down.

    Unlike Terrarium's own methods, `pool.start()`/`transport.start()`
    actually raise on failure, so this wraps them and stringifies the
    exception -- callers get the same "reason string, never raises"
    contract `_recycle_room` promises.

    `pump` is handed to transport.start(): its ownership probes hold this
    process for seconds, and Arco's pty must keep draining through that
    hold or Arco blocks mid-write and never answers (the 2026-09-08 root
    cause of the "missing" /actl/_svcheck reply; see
    devicelink/o2_transport.py's verify_service_ownership)."""
    try:
        if pool is not None:
            pool.start()
    except Exception as exc:
        return str(exc)
    try:
        transport.start(o2lite, pump=pump)
    except Exception as exc:
        # The pool connected but the transport did not: drop the pool's
        # handles (no wire traffic; the Flsyn ugen stays on the hub until
        # the next reset) so the retry is a clean pool.start() rather than
        # a second start on a started pool.
        if pool is not None:
            pool.quiesce()
        return str(exc)
    return None


def _o2lite_module():
    """The o2litepy singleton this process rides on -- pyarco's connection.
    A module-level seam so the offline main() tests can hand in a
    FakeO2Lite. Resolved through ensure_o2litepy so a hand-run
    terrarium_boot finds the sibling arco checkout the way run_stack does."""
    from harness.arco_paths import ensure_o2litepy

    if not ensure_o2litepy():
        raise SystemExit("terrarium_boot needs o2litepy and could not find "
                         "it: set MM_ARCO_PATH to the arco checkout or put "
                         "it on PYTHONPATH")
    from o2litepy import o2lite       # noqa: PLC0415 (after ensure_o2litepy)
    return o2lite


def _register_o2lite_transport(teardown, transport) -> None:
    """Push the o2lite transport's teardown -- exactly where main() calls
    this, right after transport.start(o2lite) has actually adopted the
    connection, and after build() has already registered arco, the
    simulator, the room bridge and the Bit.

    Pushed LAST of the steps this run registers, so it tears down FIRST:
    stopping the transport before Arco, whose hub it is a guest on, is the
    client-before-hub property one layer up from build()'s own -- see
    shutdown()'s docstring for the full order.

    Extracted so tests/test_terrarium_boot.py can assert this step's
    position without driving the whole of main(), which needs argparse, a
    live Arco, and o2litepy.
    """
    teardown.push("o2lite-transport", transport.stop)


def _register_room_audio(teardown, room_audio) -> None:
    """Push the AudioBridge's shutdown (which shuts its ArcoSynthPool) on
    the SAME pre-room stack as the o2lite transport, registered BEFORE the
    transport so LIFO runs it AFTER the transport stops -- and both run
    ahead of terrarium.room_stack, where Arco lives.

    The pool is Control's other o2lite client of the Arco hub: it owns the
    pyarco connection the transport is a guest on. Until 2026-09-11 nothing
    shut it down at process exit at all, so Arco was SIGTERMed with
    pyarco's ugens still alive, and at interpreter exit every Ugen.__del__
    sent /arco/free on the dead socket -- five "Exception ignored"
    BrokenPipeError/EBADF tracebacks on every teardown (D6 in the
    2026-09-10 standup-and-join spec). Shutting the pool here silences its
    channels and frees the Flsyn while the hub is alive and calls
    arco.finish(), the flag Ugen.__del__ checks before sending.

    A NO_ROOM boot that never loaded a Room has a pool that never
    started; ArcoSynthPool.shutdown() is a no-op then. `room_audio` is
    None when build() was given none and built none; nothing is pushed.
    """
    if room_audio is None:
        return
    teardown.push("room-audio", room_audio.shutdown)


def _effective_serve(args) -> bool:
    """`--serve` OR ("--console-port with neither --seconds nor --hold").
    `--hold`/`--seconds` are bounded/one-shot intents -- a console with
    neither implies rounds instead. `harness/run_stack.py --ci` never
    passes `--serve` (its one-shot semantics are unchanged), and this
    process itself has no --ci. --no-bit always serves: with no round-1
    Bit there is nothing but rounds to run."""
    return bool(args.serve or getattr(args, "no_bit", False)
                or (args.console_port is not None
                    and args.seconds is None and not args.hold))


def _print_round_outcome(reason: str) -> None:
    """The one shared tail message for however the run(-or-rounds) ended --
    factored out so both the one-shot path and the `--serve` path (which
    may have looped through several rounds via `_serve_rounds` before
    landing here) print it exactly once."""
    if reason == "arco-exited":
        print("Arco exited; tearing down", file=sys.stderr)
    elif reason == "parent-gone":
        print("parent is gone; tearing down", file=sys.stderr)
    elif reason == "completed":
        print(markers.CONTROL_BIT_COMPLETED)


def _build_arg_parser():
    import argparse

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--host", default="127.0.0.1",
                    help="Console bind address (see --console-port). "
                         "0.0.0.0 exposes it to the LAN; no auth exists.")
    ap.add_argument("--seconds", type=float, default=None,
                    help="How long the Bit stays RUNNING before completing.")
    ap.add_argument("--hold", action="store_true",
                    help="Never auto-complete; run until Ctrl-C.")
    ap.add_argument("--arco-command",
                    default=os.path.join(ARCO_PYTHONPATH, "apps/pytest/server"))
    ap.add_argument("--arco-start-audio", action="store_true",
                    help="After boot, press Arco's (S)tart key to re-open "
                         "its audio devices. Needs --arco-pty (that is what "
                         "owns Arco's console). Works around an UPSTREAM "
                         "defect measured 2026-08-14: pyarco's "
                         "arco.initialize() sends /host/clear, which tears "
                         "down Arco's audio stream, and Arco then stops "
                         "serving O2 clock sync to any client connecting "
                         "AFTERWARD -- a device hangs forever in o2_shroom's "
                         "'while o2lite.time_get() < 0' loop while Control, "
                         "already synced, looks perfectly healthy. Pressing "
                         "(S)tart re-opens audio and sync works again. OFF "
                         "by default because (S)tart/Stop is a toggle Arco "
                         "gives no way to read, so pressing it on a healthy "
                         "server STOPS audio instead.")
    ap.add_argument("--arco-settle-seconds", type=float, default=0.0,
                    help="Pause between spawning Arco and first probing it. "
                         "The readiness probe is DESTRUCTIVE: pyarco's "
                         "arco.initialize() unconditionally calls reset(), "
                         "which sends /host/clear and tears down the "
                         "server's audio stream. One probe is survivable; a "
                         "probe that FAILS and retries adds another reset, "
                         "and the extra teardown can leave arco.output None "
                         "-- ArcoSynthPool.start() then dies with "
                         "\"'NoneType' object has no attribute 'ins'\". "
                         "Settling first makes probe #1 succeed, so only one "
                         "reset ever happens. Default 0 keeps existing "
                         "behavior.")
    ap.add_argument("--arco-ready-timeout", type=float, default=None,
                    help="Override the room's Arco ready timeout (the "
                         "RoomSpec's arco_ready_timeout, default 15 s). "
                         "The FIRST readiness probe against a cold Arco used "
                         "to take ~18 s (that predates the pty drain-thread "
                         "fix, PR #164; it is now ~2.6 s on WSL, so the 18 s "
                         "was likely the pty stall) -- it connects, then pyarco's reset() "
                         "times out after 5 s ('Could not reset Arco server "
                         "within 5 seconds') -- while the second attempt "
                         "succeeds instantly. When that happens the 15 s "
                         "budget expires inside probe #1 and boot fails with "
                         "ArcoReadyTimeout even though Arco is up and fine. "
                         "Raise this if you see that.")
    ap.add_argument("--arco-pty", action="store_true",
                    help="Spawn Arco on a pty with its own controlling "
                         "terminal, so its curses init can open /dev/tty "
                         "from a non-interactive context (CI, cron, an "
                         "agent-driven measurement run). Off by default: an "
                         "interactive terminal already provides one.")
    ap.add_argument("--arco-log", default=None, metavar="PATH",
                    help="Tee Arco's console output to this file. Needs "
                         "--arco-pty (that is what owns Arco's stdio). "
                         "Without it Arco's output is drained into memory "
                         "and discarded, which makes 'Arco never came up' "
                         "the least diagnosable failure in the stack.")
    ap.add_argument("--horizon", type=float, default=None,
                    help="Cue scheduling horizon in seconds. Default: "
                         "BootConfig.cue_horizon. Measure with "
                         "python -m harness.sync_bench.")
    ap.add_argument("--stale-timeout", type=float, default=None,
                    help="Override BootConfig.stale_timeout (15 s). A "
                         "device silent this long -- no /game/hello, no "
                         "gesture, nothing -- is removed from DevicePool "
                         "and, if it held one, its role slot freed. Paired "
                         "with the harness device clients' own "
                         "--heartbeat-interval (default 5 s each): three "
                         "missed heartbeats before a reap.")
    ap.add_argument("--setup-seconds", type=float, default=None,
                    help="Hold the Bit in SETUP for this long before "
                         "run(), so a device can join a scored role (e.g. "
                         "TEST_PLAYER_NODE) before registration closes for "
                         "it. Default: the selected Bit manifest's "
                         "launch.setup_seconds (0.0 keeps the instant-run "
                         "behavior).")
    ap.add_argument("--exit-with-parent", type=int, default=None,
                    metavar="PID",
                    help="Exit through the normal shutdown() teardown path "
                         "as soon as this process's parent is no longer "
                         "PID. harness/run_stack.py passes its own pid: "
                         "without this, a SIGKILLed or OOM-killed run_stack "
                         "leaves this process running, and with it Arco "
                         "and the Room simulator, un-signalled in their own "
                         "session -- this process has always been started "
                         "by a human before, so it had no equivalent of "
                         "o2_shroom's --exit-with-parent. Off by default: "
                         "a hand-run terrarium_boot is unchanged.")
    ap.add_argument("--console-port", type=int, default=None,
                    help="Serve the Terrarium Console on this port. Off by "
                         "default, so an existing invocation is unchanged. "
                         "Binds --host, which defaults to 127.0.0.1: the "
                         "console is unauthenticated and trusted-LAN only.")
    ap.add_argument("--www-port", type=int, default=WWW_PORT,
                    help=f"Serve www/ (the guest page) on this port, bound to "
                         f"the LAN. Default {WWW_PORT}; 0 disables. Phones "
                         f"scan a QR pointing here; their o2ws websocket goes "
                         f"to Arco on {ARCO_HTTP_PORT}.")
    ap.add_argument("--config", default="terrarium.toml", metavar="PATH",
                    help="The terrarium.toml this run boots against -- its "
                         "[rooms.<NAME>] tables and its rooms catalog "
                         "(room_paths, default rooms/) are the valid --room "
                         "values. Default: terrarium.toml in the current "
                         "directory.")
    ap.add_argument("--room", default=None, metavar="NAME",
                    help="Which Room (a [rooms.<NAME>] table in --config, or "
                         "a published entry in its rooms catalog) to load. "
                         "Unknown names exit with a located error listing "
                         "every room --config actually defines. "
                         "Omitted together with --console-port: this process "
                         "boots to NO_ROOM and waits for the Console to load "
                         "one instead of loading anything itself. Omitted "
                         "with no console: an error, since nothing would "
                         "ever load a Room. Default: the selected Bit "
                         "manifest's launch.default_room_type.")
    ap.add_argument("--bit", default=None,
                    help="Which Bit to run, by its discovered manifest name "
                         "(bits/*/bit.toml). build() already fails loud if "
                         "the resolved Room is not in the chosen Bit's "
                         "room_types. See --list-bits for what's available. "
                         "Default: the --profile's own [run].bit, else "
                         "TestBit.")
    ap.add_argument("--no-bit", action="store_true",
                    help="Load no Bit at all: boot the Room given by "
                         "--room (or to NO_ROOM without one) and wait for "
                         "the Console to load a Bit. Requires "
                         "--console-port; refused together with --bit or "
                         "--profile. Implies --serve. This is what "
                         "./terrarium.sh runs.")
    ap.add_argument("--profile", default=None, metavar="PATH",
                    help="A venue TOML (see profiles/dev-metronome.toml) "
                         "supplying launch defaults -- bit, room_type, "
                         "devices, console_port, seconds -- and a "
                         "[bit.overrides] table merged under this "
                         "process's own CLI-derived overrides (setup_seconds, "
                         "run duration). Precedence is manifest < profile < "
                         "explicit CLI flags.")
    ap.add_argument("--list-bits", action="store_true",
                    help="Print every discovered Bit package (name, "
                         "version, kind, room types, start condition, "
                         "description) and any manifest errors, then exit.")
    ap.add_argument("--runs-dir", default="runs", metavar="PATH",
                    help="Where this run's owned-pid record (procs.jsonl, "
                         "including its own supervisor entry) is written, "
                         "and where load_room's stale-sweep guardrail "
                         "looks for a crashed prior run to clean up "
                         "(design spec section 5). Same runs/<timestamp> "
                         "convention as harness/run_stack.py's --log-dir. "
                         "On by default; pass --no-run-records to disable "
                         "both the recording and the sweep.")
    ap.add_argument("--no-run-records", action="store_true",
                    help="Disable owned-pid run recording and the "
                         "load-time stale sweep entirely -- the pre-Task "
                         "behavior. Off by default.")
    ap.add_argument("--serve", action="store_true",
                    help="Loop rounds: load, hold, run, complete, wait for "
                         "the next console load_bit -- rather than tearing "
                         "down after the first Bit completes. Off by "
                         "default, but implied by --console-port when "
                         "neither --seconds nor --hold is given -- a "
                         "console with no bounded/one-shot intent implies "
                         "rounds. harness/run_stack.py --ci never passes "
                         "this flag.")
    return ap


def main() -> None:
    configure_logging()
    ap = _build_arg_parser()
    args = ap.parse_args()
    effective_serve = _effective_serve(args)

    terrarium_config = load_terrarium_config(args.config)
    bit_roots = resolve_bit_roots(terrarium_config, args.config)
    registry = BitRegistry.scan(bit_roots)

    if args.list_bits:
        print_bit_list(registry)
        sys.exit(0)

    # Direct runs only: under run_stack the check already ran (env marker).
    run_preflight()

    if args.no_bit and (args.bit is not None or args.profile is not None):
        ap.error("--no-bit cannot be combined with --bit or --profile")
    if args.no_bit and args.console_port is None:
        print("--no-bit given with no --console-port to load a Bit from; "
              "nothing would ever load a Bit", file=sys.stderr)
        sys.exit(1)

    profile = RunProfile()
    if args.profile is not None:
        with open(args.profile, encoding="utf-8") as handle:
            profile = parse_profile(handle.read(), source=args.profile)

    # manifest < profile < explicit CLI, applied once here -- the same
    # precedence harness/run_stack.py's config_from_args applies for its
    # own launcher fields. --no-bit short-circuits all of it: no Bit is
    # resolved, so nothing below can refuse one.
    bit = None if args.no_bit else (args.bit or profile.bit or "TestBit")

    if bit is not None and bit not in registry.packages:
        available = sorted(registry.packages)
        print(f"unknown Bit {bit!r}; available: {available}",
             file=sys.stderr)
        for err in registry.errors_view():
            print(f"error: {err['path']}: {err['message']}", file=sys.stderr)
        sys.exit(1)

    if bit is not None and not registry.packages[bit].config.identity.enabled:
        print(f"Bit {bit!r} is disabled (bit.enabled = false in its "
              f"manifest); re-enable it there to load it.", file=sys.stderr)
        sys.exit(1)

    # harness/run_stack.py stops this process with SIGTERM, and the whole
    # ordered teardown below lives in a finally that a bare SIGTERM skips.
    sigterm_as_keyboard_interrupt()

    # Collect ONLY explicitly-given CLI values into the overrides dict --
    # anything left at its argparse None default falls through to the
    # selected Bit's manifest (or, absent an override, whatever that
    # manifest itself already defaulted to). See control/bit_config.py's
    # merge_overrides for the shape this dict must take.
    overrides: dict = {}
    launch_overrides: dict = {}
    if args.setup_seconds is not None:
        launch_overrides["setup_seconds"] = args.setup_seconds
    if launch_overrides:
        overrides["launch"] = launch_overrides
    run_duration = _run_duration(args)
    if run_duration is None:
        run_duration = profile.seconds
    if run_duration is not None:
        overrides["defaults"] = {"run_duration_seconds": run_duration}
    overrides = deep_merge_overrides(profile.overrides, overrides)
    cfg = (None if bit is None
           else registry.resolve_config(bit, overrides or None))

    console_port = (args.console_port if args.console_port is not None
                    else profile.console_port)

    # --room replaces --room-type: its value is a name --config resolves
    # now, either one of its own [rooms.<NAME>] tables or a published entry
    # in its rooms catalog (room_paths), not a Bit manifest's
    # launch.default_room_type -- Rooms are Terrarium-level config (design
    # spec 2026-08-26), so
    # omitting --room no longer silently falls back to whatever the Bit
    # manifest happened to declare. Omitted with a console, this process
    # boots to NO_ROOM and waits for the Console to load one instead (see
    # the NO_ROOM branch below); omitted with no console, nothing would
    # ever load a Room, so that is refused outright.
    room_name = args.room or profile.room_type
    room_spec = None
    if room_name is not None:
        room_spec = resolve_room_spec(room_name, terrarium_config)
    elif console_port is None:
        print("no --room given and no --console-port to load one from; "
             "nothing would ever load a Room", file=sys.stderr)
        sys.exit(1)

    config = BootConfig(
        room_name=room_name, bit_name=bit, bit_config=cfg,
        # The harness always declares the simulator array backend (D5): it
        # simulates any Room's declared backends regardless of whether THIS
        # boot's Room actually has one, so a later Console load_room of a
        # DIFFERENT Room (one that DOES declare "array") is never refused
        # for want of an array backend this boot never anticipated. A real
        # array is wired by [[artnet]] entries in terrarium.toml (spec
        # 2026-09-23 section 6.1), never through array_backend -- this
        # harness entry point always declares the simulator here.
        array_backend="simulator")
    if args.horizon is not None:
        config.cue_horizon = args.horizon
    if args.stale_timeout is not None:
        config.stale_timeout = args.stale_timeout
    room_binding = RoomBindingRegistry()

    # boot() constructs the process with a single positional argument, so
    # both options below are one-argument factories rather than subclasses.
    # The settle pause lives in start() because boot() calls start() and
    # wait_ready() back to back with no seam between them -- putting it here
    # keeps control/boot.py free of a harness-only concern.
    arco_popen = _arco_popen(args)

    settle = args.arco_settle_seconds

    arco_process_cls = make_arco_process_cls(arco_popen, settle)

    # Owned-pid run records + the stale-sweep guardrail are ON by default
    # (design spec section 5, controller ruling 2026-08-27): a run_id is
    # derived here, matching harness/run_stack.py's own runs/<timestamp>
    # convention (_run_duration / --log-dir above), so a live-verify
    # SIGKILL-mid-room-then-relaunch actually has a procs.jsonl to sweep
    # against. --no-run-records opts back out to pre-Task behavior.
    runs_dir = None if args.no_run_records else args.runs_dir
    run_id = None if runs_dir is None else time.strftime("%Y%m%d-%H%M%S")

    from devicelink.o2_transport import O2LiteTransport

    o2lite = _o2lite_module()
    # pyarco's ArcoSynthPool.start() runs arco.initialize(), which connects
    # o2lite and blocks until clock sync. build() does that while
    # constructing room_audio, so the transport is started after build()
    # returns rather than before it. The clock is the very same singleton's
    # time_get, so Control stamps frames on the clock the device ticks on.
    transport = O2LiteTransport()
    clock = o2lite.time_get

    admin_store = _admin_store_for(args.config, terrarium_config)
    gs, server, agent, arco, teardown, terrarium = build(
        config, registry.lazy_class_map(),
        arco_command=[args.arco_command],
        room_binding=room_binding, room_spec=room_spec,
        terrarium_config=terrarium_config,
        transport=transport, clock=clock,
        arco_process_cls=arco_process_cls, on_join_denied=_print_join_denied,
        runs_dir=runs_dir, run_id=run_id,
        # The CLI override reaches Terrarium.load_room directly. Setting
        # BootConfig.arco_ready_timeout was a dead end: load_room waits on
        # the RoomSpec's value, never BootConfig's.
        arco_ready_timeout=args.arco_ready_timeout,
        admin_store=admin_store)
    room_audio = getattr(agent, "room_audio", None)
    pool = room_audio.pool if room_audio is not None else None
    # `clients_stopped` is shared state between `stop_clients` and
    # `restart_clients`: the room-down half sets it True whenever the room
    # goes down under live Arco clients (a Console hard abort or
    # `unload_room`); the room-back-up half reads it to know whether there
    # is anything to restart, and clears it once it has.
    clients_stopped = [False]
    # Observers to run after a SUCCESSFUL restart_clients() -- currently
    # just _RoomWiring's own on_clients_restarted (appended once it exists,
    # below), which finishes a rewire it had to skip when an earlier
    # restart attempt inside load_room failed (Important #3 review
    # finding). A list, not a single callback, in case a future caller
    # needs its own hook too.
    restart_callbacks: list = []

    def stop_clients():
        """The room went down under live Arco clients (Console hard abort
        or unload_room). Stop the transport and drop the pool's dead-hub
        handles so the next load_room's restart_clients() can bring both
        back against the new hub. Idempotent via clients_stopped.

        Always defined now, not gated on effective_serve: a one-shot
        (--console-port, non-serve) run simply never calls it -- there are
        no rounds to fall back into -- but the closure itself costs
        nothing to define."""
        if clients_stopped[0]:
            return
        transport.stop()
        if pool is not None:
            pool.quiesce()
        clients_stopped[0] = True

    def clients_live() -> bool:
        """True while Control's Arco clients are up in this process: a
        `--room` boot starts them before the tick loop, a NO_ROOM boot
        starts them on its first load_room via restart_clients(). D7's
        unload case: ConsoleAgent refuses unload_room while this holds,
        because pyarco cannot reconnect to the Arco a later load_room
        would spawn (arco.initialize() early-returns after the first
        sync) and the Terrarium would be stranded in NO_ROOM."""
        return not clients_stopped[0]

    def restart_clients():
        """Called from the NO_ROOM wait after a plain Console `load_room`
        succeeds. A no-op unless the clients were previously marked
        stopped -- either by `stop_clients()` above (the room went down
        under live Arco clients), by a NO_ROOM boot that never started them
        in the first place (D1), or by a failed `recycle()` that left the
        transport/pool stopped with no hub left to restart them against --
        the ordinary case (no prior stop, or `_recycle_room` already
        restarted them itself) does nothing here, avoiding a
        double-start.

        Always defined now, not gated on effective_serve -- see
        stop_clients' docstring for why.

        Prints markers.CONTROL_TRANSPORT_READY on a successful restart:
        this is the first time the transport comes up at all for a NO_ROOM
        boot, so it needs the same announcement main()'s own initial
        transport.start() would have printed had a Room existed to start
        it against."""
        if not clients_stopped[0]:
            return None
        o2 = o2lite
        reason = _restart_room_clients(transport=transport, pool=pool,
                                       o2lite=o2, pump=_arco_pump(terrarium))
        if reason is None:
            clients_stopped[0] = False
            print(f"{markers.CONTROL_TRANSPORT_READY} "
                  f"{config.o2_ensemble!r} (restarted)", flush=True)
            for callback in list(restart_callbacks):
                callback()
        return reason
    # A SEPARATE stack from `teardown` -- see shutdown()'s docstring for
    # why the o2lite transport must close before terrarium.room_stack
    # (Arco) rather than with the rest of the process-level steps.
    pre_room_teardown = TeardownStack()
    # Registered FIRST so it closes AFTER the transport (LIFO) and before
    # Arco: the pool is the o2lite connection the transport rides on. See
    # _register_room_audio for the D6 history behind this line.
    _register_room_audio(pre_room_teardown, room_audio)
    # Live from here on: a Console `load_room`/`unload_room` after this
    # point prints via the two markers.CONTROL_ROOM_* lines. The round-1
    # CLI-selected Room (if --room was given) loaded INSIDE build(), before
    # this observer existed to see it -- seeded from `terrarium.room` at
    # construction and announced explicitly just below instead.
    terrarium.add_observer(_TerrariumLogger(terrarium))
    # Keeps `agent`'s Room session/bridge live across a NO_ROOM boot's
    # later Console `load_room`/`unload_room` -- see _RoomWiring's own
    # docstring. Harmless to also register for the --room CLI path: build()
    # already wired `agent` correctly for round 1, so this observer's first
    # call (a later Console load/unload, if any) is the first time it does
    # anything.
    #
    # `restart_clients` (defined above) is called from exactly three sites:
    # this `_RoomWiring` on its own ROOM_READY handling, `_serve_roomless`'s
    # NO_ROOM wait, and ConsoleAgent's own `_ensure_room_for_bit`. All three
    # are safe to call unconditionally -- `clients_stopped` is what makes
    # the closure idempotent, so whichever of them actually finds the
    # clients down does the restart and the other two no-op.
    wiring = _RoomWiring(agent, terrarium, restart_clients=restart_clients)
    restart_callbacks.append(wiring.on_clients_restarted)
    terrarium.add_observer(wiring)

    # Device lifecycle on Control's stdout (2026-08-20 UAT: a denial was
    # invisible anywhere but the denied device's own terminal). Unconditional
    # -- unlike the Console below, this costs nothing and needs no port, so
    # it is wired for every invocation, not gated behind --console-port. The
    # deny sink is threaded through build() to DeviceLinkAgent's constructor
    # (above) rather than poked in here as agent._on_join_denied -- the
    # console-frame sink two functions below still does that (build() never
    # took an on_room_frame parameter), but on_join_denied has one, so
    # production wiring uses it rather than reaching past it.
    join_info = _join_info_provider(gs, ensemble=config.o2_ensemble,
                                    www_port=args.www_port)
    gs.add_observer(_JoinLogger(join_info))
    # Round 1's Bit (if any) loaded inside build(), before the observer
    # above existed; announce its join rows once here.
    _print_join_urls(join_info)

    gs.add_observer(_LifecycleLogger(gs))

    # build() already loaded round 1's Bit together with its Room, exactly
    # like the old boot() always did -- see build()'s own docstring. A
    # NO_ROOM boot (room_spec is None) skips that: console.agent
    # .ConsoleAgent's own LoadBitCommand handler refuses one outside
    # ROOM_READY ("no room loaded"), so the CLI's round-1 Bit would have
    # nothing to attach to anyway. main() just falls straight to the
    # NO_ROOM wait for that case; see the `if room_spec is not None:`
    # branch below.
    if room_spec is not None:
        print(f"{markers.CONTROL_ROOM_LOADED} {terrarium.room.name}",
             flush=True)
        # Round 1's own marker, printed exactly once here -- before any of
        # the round machinery (setup hold, run, _serve_rounds) runs at all
        # -- so every round (including this CLI-selected one) announces
        # itself exactly once. Gated on effective_serve because one-shot
        # mode has no "rounds" to announce; see _serve_rounds for every
        # later round's line.
        if effective_serve and gs.bit_name is not None:
            print(f"{markers.CONTROL_ROUND_LOADED} {gs.bit_name}", flush=True)

    # Once build() has returned, Arco and the simulator (if a Room was
    # given) are live subprocesses and room_audio's ArcoSynthPool is
    # running -- everything from here on must go through shutdown() on the
    # way out, including a failure to start the transport itself (its
    # clock-sync assertion is an expected failure mode, not a hypothetical
    # one). The console is constructed first, inside this same try, for
    # that reason: ConsoleServer.start() binding a busy port is a real
    # failure mode too, and it must unwind through the same
    # shutdown(teardown, terrarium) path rather than leaking Arco and the
    # simulator that build() already spawned.
    try:
        console_agent = None
        if console_port is not None:
            from console.agent import ConsoleAgent
            from console.server import ConsoleServer
            console_server = ConsoleServer(host=args.host,
                                           port=console_port)
            console_server.start()
            # Registered AFTER build(), so it is torn down FIRST. That is
            # correct here rather than an oversight: the console is a
            # monitor shell whose only clients are browsers, outside this
            # stack entirely.
            teardown.push("console-server", console_server.stop)
            # clock is main()'s own already-resolved o2lite.time_get, not a
            # fresh time.monotonic -- see build()'s clock= docstring for the
            # two-clocks bug this guards against.
            catalog_root = (terrarium_config.instrument_roots[0]
                            if terrarium_config.instrument_roots else None)
            rooms_root = (terrarium_config.room_roots[0]
                         if terrarium_config.room_roots else None)
            from harness.design_session import bench_session_factory
            console_agent = ConsoleAgent(gs, console_server,
                                         room_controllers=agent.controllers,
                                         clock=clock, registry=registry,
                                         canvas_urls=agent.canvas_urls,
                                         link_view=agent.link_view,
                                         terrarium=terrarium,
                                         catalog_root=catalog_root,
                                         rooms_root=rooms_root,
                                         bench_session_factory=bench_session_factory,
                                         captures_root=Path("captures"),
                                         join_info=join_info,
                                         stop_room_clients=stop_clients,
                                         restart_room_clients=restart_clients,
                                         clients_live=clients_live)
            agent._on_room_frame = console_agent.on_room_frame
            print(f"{markers.BROWSE_URL} Terrarium Console at "
                  f"http://{args.host}:{console_server.port}/", flush=True)
        o2proc = _o2proc_holder(args, config)
        www = _start_www_server(args, teardown, o2proc=o2proc,
                                room_loading=_room_loading_probe(terrarium))
        if www is not None:
            _register_o2proc(o2proc, config, terrarium)
            agent.start_requests = www.start_requests
            agent.prepare_requests = www.prepare_requests
            from control.prepare import PrepareAuthority
            agent.prepare_authority = PrepareAuthority(gs, registry, terrarium)
        uplink = _build_uplink(terrarium_config, gs, registry, terrarium, runs_dir,
                               clients_live=clients_live,
                               config_path=args.config,
                               admin_store=admin_store)
        if uplink is not None:
            mode = terrarium_config.uplink.url or "log-only"
            print(f"{markers.UPLINK} {mode} tenant={terrarium_config.uplink.tenant_slug}",
                  flush=True)
        # pump=arco.poll drains Arco's pty for the whole ownership hold;
        # see _restart_room_clients for why that is load-bearing.
        if arco is not None:
            transport.start(o2lite, pump=arco.poll)
            print(f"{markers.CONTROL_TRANSPORT_READY} "
                  f"{config.o2_ensemble!r} (Ctrl-C to stop)", flush=True)
            print(f"{markers.ARCO_WWW} http://127.0.0.1:{ARCO_HTTP_PORT}/ "
                  f"(www/ over Arco's HTTP server; o2ws on the same port)",
                  flush=True)
        else:
            # NO_ROOM boot: there is no hub yet. Both Arco clients (the
            # o2lite transport and the ArcoSynthPool) stay stopped until the
            # first Console load_room, when _serve_roomless's
            # restart_clients() brings them up in launch order (D1).
            clients_stopped[0] = True
        _register_o2lite_transport(pre_room_teardown, transport)
        if args.arco_start_audio:
            # After Control's own clock sync, so this cannot disturb it.
            console = getattr(arco, "_process", None)
            if hasattr(console, "write_console"):
                console.write_console("S")
                time.sleep(3.0)              # let the audio devices re-open
                print("pressed Arco's (S)tart key: audio re-opened, so Arco "
                      "serves clock sync to devices again")
            else:
                print("--arco-start-audio needs --arco-pty; ignoring",
                      file=sys.stderr)
        if room_spec is not None and gs.bit_name is not None:
            # Captured now, before any wait/run/abort: gs.bit_name is None
            # again by round end (the engine clears it on unload), and this
            # is round 1's only chance to still name it for the
            # CONTROL_ROUND_ENDED announcement below.
            round1_bit_name = gs.bit_name
            setup_seconds = cfg.launch.setup_seconds
            if cfg.start.when == "admin":
                print(f"{markers.CONTROL_SETUP_HOLD} until an admin start "
                      f"-- join now", flush=True)
            elif setup_seconds > 0:
                print(f"{markers.CONTROL_SETUP_HOLD} for {setup_seconds:g}s "
                      f"-- join now", flush=True)
            reason = _wait_in_setup(agent, setup_seconds,
                                    parent_pid=args.exit_with_parent,
                                    console_agent=console_agent,
                                    arco=arco, gs=gs,
                                    condition=cfg.start, game_server=gs,
                                    announce_swaps=effective_serve,
                                    terrarium=terrarium, uplink=uplink)
            if reason == "parent-gone":
                print("parent is gone; tearing down", file=sys.stderr)
            elif reason == "timeout-abort":
                print("start condition timed out without meeting players; "
                     "aborting", file=sys.stderr)
                scored = scored_count(gs)
                gs.abort()
                if effective_serve:
                    reason_text = f"timeout-abort ({scored} scored joined)"
                    print(f"{markers.CONTROL_ROUND_ENDED} {round1_bit_name} "
                         f"({reason_text})", flush=True)
                    if console_agent is not None:
                        console_agent.announce_round_ended(
                            round1_bit_name, reason_text)
                    _print_round_outcome(_serve_roomless(
                        gs, agent, terrarium,
                        console_agent=console_agent,
                        parent_pid=args.exit_with_parent,
                        restart_clients=restart_clients,
                        stop_clients=stop_clients, uplink=uplink))
            else:
                if gs.state is State.SETUP:
                    gs.request_start(None, TERRARIUM_ADMIN, "timer")
                else:
                    # The operator drove the engine from the Console during
                    # the hold. That is a handoff, not an error: run() from
                    # here would raise InvalidTransition into a live room.
                    print("operator changed state from the Console; "
                          "skipping harness run()", flush=True)
                reason = _serve_until_done(gs, agent, arco,
                                           parent_pid=args.exit_with_parent,
                                           console_agent=console_agent,
                                           terrarium=terrarium, uplink=uplink)
                if effective_serve and reason == "completed":
                    print(f"{markers.CONTROL_ROUND_ENDED} {round1_bit_name} "
                         "(completed)", flush=True)
                    if console_agent is not None:
                        console_agent.announce_round_ended(
                            round1_bit_name, "completed")
                    print("round complete; waiting for next load",
                         flush=True)
                    reason = _serve_roomless(
                        gs, agent, terrarium,
                        console_agent=console_agent,
                        parent_pid=args.exit_with_parent,
                        restart_clients=restart_clients,
                        stop_clients=stop_clients, uplink=uplink)
                elif effective_serve and reason == "no-room":
                    reason_text = "aborted"
                    print(f"{markers.CONTROL_ROUND_ENDED} {round1_bit_name} "
                         f"({reason_text})", flush=True)
                    if console_agent is not None:
                        console_agent.announce_round_ended(
                            round1_bit_name, reason_text)
                    if stop_clients is not None:
                        stop_clients()
                    reason = _serve_roomless(
                        gs, agent, terrarium,
                        console_agent=console_agent,
                        parent_pid=args.exit_with_parent,
                        restart_clients=restart_clients,
                        stop_clients=stop_clients, uplink=uplink)
                elif effective_serve and reason == "restarted":
                    print(f"{markers.CONTROL_ROUND_ENDED} "
                         f"{round1_bit_name} (restarted)", flush=True)
                    if console_agent is not None:
                        console_agent.announce_round_ended(
                            round1_bit_name, "restarted")
                    print(f"{markers.CONTROL_ROUND_LOADED} {gs.bit_name}",
                         flush=True)
                    reason = _serve_roomless(
                        gs, agent, terrarium,
                        console_agent=console_agent,
                        parent_pid=args.exit_with_parent,
                        restart_clients=restart_clients,
                        stop_clients=stop_clients, uplink=uplink)
                # else: one-shot (non-serve) mode. A "restarted" return
                # here makes no sense without rounds -- there is no next
                # round to hand off to -- so it simply falls through to
                # teardown like "completed" does.
                _print_round_outcome(reason)
        else:
            # NO_ROOM boot (no --room, a console port instead) OR a --no-bit
            # boot with a Room already loaded: wait for the Console to load
            # a Room (immediate when one is up), then serve rounds against
            # it -- _wait_for_load sits in IDLE until the Console loads a
            # Bit -- looping back to the NO_ROOM wait whenever the room is
            # unloaded mid-serve (see _serve_roomless).
            reason = _serve_roomless(gs, agent, terrarium,
                                     console_agent=console_agent,
                                     parent_pid=args.exit_with_parent,
                                     restart_clients=restart_clients,
                                     stop_clients=stop_clients, uplink=uplink)
            _print_round_outcome(reason)
    except KeyboardInterrupt:
        pass
    finally:
        shutdown(teardown, terrarium, pre_room_teardown=pre_room_teardown)


if __name__ == "__main__":
    main()
