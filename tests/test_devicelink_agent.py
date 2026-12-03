"""DeviceLinkAgent: inbound dispatch and the registration path, against an
in-process fake transport (no sockets)."""

import time
from dataclasses import replace
from pathlib import Path

import pytest

# devicelink.agent imports harness.device_bridge, which needs the sibling
# luxaeterna checkout. Guard it the same way tests/test_device_bridge.py
# does, so the core suite still collects without it
# (requirements-dev.txt states that contract).
pytest.importorskip("luxaeterna")

from bits.test.test_bit import TestBit
from control.audio import AudioBridge, FakePool
from control.bit_registry import BitRegistry
from control.breath import BREATH_CC
from control.engine import GameServer
from control.room_binding import RoomBindingRegistry
from control.cues import ROOM, MuteCue, SolidCue, fixture_dev
from control.rooms import Room
from control.terrarium_config import load_terrarium_config

TEST_PROFILE = load_terrarium_config("terrarium.toml").rooms["TEST"].profile
DEMO_PROFILE = load_terrarium_config("terrarium.toml").rooms["DEMO"].profile
from control.state import State
from control.pixel_wire import blob_channels
from devicelink.agent import DeviceLinkAgent, _DEVICE_CHANNELS

# A player's /leds blob: its 48-channel RGBW frame as R, G, B, 36 bytes.
_DEVICE_BLOB = blob_channels(_DEVICE_CHANNELS)


class FakeServer:
    """Same tick-thread API as O2LiteTransport, no sockets."""

    def __init__(self):
        self.new_clients = []
        self.inbound = []
        self.sent = []          # (dev, msg)
        self.broadcasts = []
        self._devs = {}         # dev -> client
        self.protoversions = {}

    def drain_new_clients(self):
        out, self.new_clients = self.new_clients, []
        return out

    def drain_inbound(self):
        out, self.inbound = self.inbound, []
        return out

    def bind_dev(self, dev, client, *, protoversion=""):
        # Keyword-only, mirroring O2LiteTransport.bind_dev, and it records a
        # protoversion only when one was given: agent's _on_handshake re-binds
        # with the 2-argument form, and the real transport must not lose a
        # browser's wire flavor there.
        self._devs[dev] = client
        if protoversion:
            self.protoversions[dev] = protoversion

    def drop_dev(self, dev):
        self._devs.pop(dev, None)

    def send(self, dev, msg):
        # An unbound dev is a silent no-op
        # (boundary rule 2), not a recorded send.
        if dev not in self._devs:
            return
        self.sent.append((dev, msg))

    def broadcast(self, msg):
        self.broadcasts.append(msg)

    # --- test helpers ---
    def arrive(self, client):
        self.new_clients.append(client)

    def deliver(self, client, address, typespec="", args=None,
                timestamp=0.0):
        # `timestamp` is not optional decoration. The real o2lite transport
        # puts o2lite's msg_timestamp here (devicelink/o2_transport.py's
        # _on_message), and the real websocket transport leaves it 0.0
        # (devicelink/protocol.py's _event default). A double that could
        # only ever produce one of those would hide half the design --
        # boundary rule 5 covers what a double omits as much as what it
        # permits.
        self.inbound.append((client, {"address": address,
                                      "typespec": typespec,
                                      "args": args or [],
                                      "timestamp": timestamp}))

    def addressed(self, address):
        return [m for _, m in self.sent if m["address"] == address]


class RaisingSendServer(FakeServer):
    """A FakeServer whose send() always raises -- exercises the boundary
    guarantee that a transport failure notifying one device can never
    strand another device's bridge or wedge the engine in UNLOADING."""

    def send(self, dev, msg):
        raise RuntimeError("transport exploded")


@pytest.fixture
def rig():
    gs = GameServer({"test_bit": TestBit})
    server = FakeServer()
    agent = DeviceLinkAgent(gs, server, clock=time.monotonic)
    return gs, server, agent


class _FakeAudioBridge:
    """In-process room_audio double satisfying the slice of AudioBridge's
    API DeviceLinkAgent actually calls (on_grant/on_release/feed_midi/
    start_drone/stop_drone/silence/tick), all fixture-name-keyed. Records
    every call
    so per-fixture routing (which real dev got which grant/feed) can be
    asserted directly, the same role control/audio.py's own FakePool/
    FakeVoice play at the unit level."""

    def __init__(self) -> None:
        self.granted: dict[str, object] = {}
        self.released: list[str] = []
        self.fed: list[tuple[str, int, int, int]] = []
        self.droned: set[str] = set()
        self.silenced: list[str] = []
        self.notes: list[tuple[int, int, int, float]] = []
        self.controls: list[tuple[str, int, int]] = []
        self.ticks = 0

    def on_grant(self, dev, role) -> None:
        self.granted[dev] = role

    def on_release(self, dev) -> None:
        self.granted.pop(dev, None)
        self.droned.discard(dev)
        self.released.append(dev)

    def feed_midi(self, dev, status, d1, d2) -> None:
        self.fed.append((dev, status, d1, d2))

    def start_drone(self, dev) -> None:
        self.droned.add(dev)

    def stop_drone(self, dev) -> None:
        self.droned.discard(dev)

    def silence(self, dev) -> None:
        self.silenced.append(dev)

    def play_note(self, program, key, vel, duration) -> None:
        self.notes.append((program, key, vel, duration))

    def set_control(self, dev, cc, value) -> None:
        self.controls.append((dev, cc, value))

    def tick(self, now=None) -> None:
        self.ticks += 1


class FakeFixtureSession:
    """Stands in for a luxaeterna LightSession built by _setup_room: records
    fed MIDI, renders a frame whose bytes encode the last cc value so a
    test can tell fixtures apart."""

    def __init__(self, manifest, cap):
        self.manifest = manifest
        self.cap = cap
        self.fed = []
        self.state = "running"
        self._last = 0

    def feed_midi(self, status, d1, d2):
        self.fed.append((status, d1, d2))
        self._last = d2

    def swap(self, manifest):
        self.manifest = manifest
        self.swaps = getattr(self, "swaps", []) + [manifest]

    def render_into(self, universe):
        universe.set_range(0, bytes([self._last & 0xFF]) * (self.cap.pixel_count * len(self.cap.color_order)))


def _fake_sessions(monkeypatch):
    """Patch devicelink.agent.build_session so every fixture session is a
    FakeFixtureSession; returns the dict the agent's sessions land in, keyed
    by capability surface_id (f"{profile}_{fixture}")."""
    import devicelink.agent as agent_mod
    built = {}

    def build(manifest, cap, clock=None):
        built[cap.surface_id] = FakeFixtureSession(manifest, cap)
        return built[cap.surface_id]

    monkeypatch.setattr(agent_mod, "build_session", build)
    return built


def _no_lobby_config():
    """TestBit's own manifest with [lobby] switched off. For tests that
    assert on the Bit's OWN ROOM light declaration, or on an exact fed
    list: from SETUP the lobby otherwise swaps its own aurora manifest on
    top of every fixture and sounds its drone (see tests/
    test_lobby_agent.py, which covers that behavior on purpose)."""
    cfg = BitRegistry.scan([Path("bits")]).resolve_config("TestBit")
    return replace(cfg, lobby=replace(cfg.lobby, enabled=False))


def _hello(server, agent, client="c1", dev="ie1"):
    server.arrive(client)
    server.deliver(client, "/game/hello", "sss", [dev, "sim", "1"])
    agent.poll()


def _handshake(server, agent, gs, client="c1", dev="ie1",
               node="TEST_PLAYER_NODE"):
    """Answer this round's invite: /game/handshake (spec 2026-10-01
    section 3.4). In SETUP a scored node is validated, not granted."""
    server.deliver(client, "/game/handshake", "sss",
                   [dev, gs.round_id or "", node])
    agent.poll()


def _start(agent, gs):
    """Admin start: materializes every validated dev's scored role and a
    jam role for every other pooled dev, each sent as /<dev>/role."""
    from control.lobby import TERRARIUM_ADMIN
    assert gs.request_start(None, TERRARIUM_ADMIN, "test") is None
    agent.poll()


def _join(server, agent, gs, client="c1", dev="ie1", node="TEST_PLAYER_NODE"):
    """The contract v3 path to a held scored role: handshake in SETUP,
    the role at start."""
    _handshake(server, agent, gs, client=client, dev=dev, node=node)
    _start(agent, gs)


class _Clock:
    """A hand-advanced clock. The breath only changes value every ~47 ms of
    7-bit quantization, so a test has to move time deliberately to see a new
    one; real time between two statements never would."""

    def __init__(self, t=0.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, dt):
        self.t += dt


def _agent_with_joined_device(dev="ie1"):
    """An agent with one device already joined to TEST_PLAYER_NODE -- the
    role that declares aurora's `level` param and so needs Control to drive
    its breath (see control/breath.py). Same deliver-then-poll() shape every
    other join test in this file uses (e.g.
    test_granted_join_builds_a_light_session), just factored out since the
    breath tests below all need the same joined-device starting point. Built
    on a hand-advanced clock (see tests at :202 and :239 for this file's
    existing clock=clk convention) rather than real time, since the join
    poll() itself already sends the device's first breath -- the tests need
    to move time deliberately to observe a change from there, not rely on
    however many microseconds elapse between two Python statements.

    gs shares this SAME clk with the agent -- control/engine.py's own
    comment on GameServer.__init__'s clock= param ("MUST be the same
    callable DeviceLinkAgent was built with") is not just about frame
    timestamps: GameServer.reap_stale() (poll()'s stale-device check) reads
    its own clock against DevicePool.last_seen, which DeviceLinkAgent
    writes using ITS clock on every touch() call. Two unsynced clocks here
    would make every device look enormously stale on the very next poll()."""
    clk = _Clock()
    gs = GameServer({"test_bit": TestBit}, clock=clk)
    server = FakeServer()
    agent = DeviceLinkAgent(gs, server, clock=clk)
    gs.load_bit("test_bit")
    _hello(server, agent, client="c1", dev=dev)
    _join(server, agent, gs, dev=dev)
    return gs, server, agent, dev, clk


# A fake clock with coarse-enough steps that the ~0.6s sys:closing
# GainSignature (luxaeterna's synth/status.py) finishes within a handful of
# render_into() calls -- see tests/test_devicelink_frames.py for the
# detailed fade-then-release test; this file's release tests only need to
# know it eventually finishes, not observe the fade frames themselves.
_CLOSING_CLOCK_SCHEDULE = [i * 0.1 for i in range(5000)]

# Released devices now stay in DeviceLinkAgent.bridges until their closing
# fade finishes (devicelink/agent.py _on_release/_render_frames), so
# release-path tests must drive poll() forward instead of asserting
# immediately after gs.abort(). Bounded so a regression here fails fast
# instead of hanging.
_CLOSING_POLL_LIMIT = 200


def _drain_releases(agent, devs, limit=_CLOSING_POLL_LIMIT):
    """Poll until every dev in `devs` is gone from agent.bridges (its
    closing fade -- or the stuck-session guard -- has finished), or fail."""
    remaining = set(devs)
    for _ in range(limit):
        agent.poll()
        remaining &= set(agent.bridges)
        if not remaining:
            return
    pytest.fail(f"release never finished for {remaining}")


def test_hello_registers_the_device_in_the_pool(rig):
    gs, server, agent = rig
    _hello(server, agent)
    assert [d.dev for d in gs.devices.all()] == ["ie1"]


def test_hello_with_a_fourth_arg_carries_the_declared_instrument(rig):
    """A 4-arg hello (dev, name, protoversion, instrument) must reach
    GameServer.hello's `instrument` parameter, so the resolved carried
    Instrument is "tuneshroom" rather than the DEFAULTSHROOM fallback."""
    gs, server, agent = rig
    server.arrive("c1")
    server.deliver("c1", "/game/hello", "ssss",
                   ["ie1", "sim", "1", "tuneshroom"])
    agent.poll()
    devices = gs.devices.all()
    assert len(devices) == 1
    assert devices[0].carried.name == "tuneshroom"


def test_hello_without_a_fourth_arg_still_works(rig):
    """The old 3-arg hello must keep working -- no instrument declared
    means `instrument=None` reaches GameServer.hello, which resolves to
    the DEFAULTSHROOM default rather than raising."""
    gs, server, agent = rig
    _hello(server, agent)
    devices = gs.devices.all()
    assert len(devices) == 1
    assert devices[0].carried.name == "defaultshroom"


def test_granted_join_carries_the_declared_instrument_in_the_blob(rig):
    """End-to-end smoke: a 4-arg hello declaring "tuneshroom" survives
    through join into the role blob's config["instrument"], and an
    undeclared client still resolves to "defaultshroom" (Task 4's wire
    shape, exercised here through the full hello->join->role round trip)."""
    gs, server, agent = rig
    gs.load_bit("test_bit")

    server.arrive("c1")
    server.deliver("c1", "/game/hello", "ssss",
                   ["ie1", "sim", "1", "tuneshroom"])
    agent.poll()
    _handshake(server, agent, gs)
    server.arrive("c2")
    server.deliver("c2", "/game/hello", "sss", ["ie2", "sim", "1"])
    agent.poll()
    _handshake(server, agent, gs, client="c2", dev="ie2")
    # Roles are sent at start (spec 2026-10-01 section 3.4).
    _start(agent, gs)

    roles = server.addressed("/ie1/role")
    assert len(roles) == 1
    blob = roles[0]["args"][0]
    assert blob["instrument"]["name"] == "tuneshroom"
    assert blob["instrument"]["pixels"] == 12

    roles2 = server.addressed("/ie2/role")
    assert len(roles2) == 1
    blob2 = roles2[0]["args"][0]
    assert blob2["instrument"]["name"] == "defaultshroom"


def test_granted_join_sends_role_blob_byte_identical(rig):
    gs, server, agent = rig
    gs.load_bit("test_bit")
    _hello(server, agent)
    _join(server, agent, gs)

    roles = server.addressed("/ie1/role")
    assert len(roles) == 1
    blob = roles[0]["args"][0]
    assert blob["role"] == "player"
    assert blob["light_manifest"]["bit_name"] == "test_bit"
    assert blob["light_manifest"]["instruments"][0]["instrument"] == "aurora"


def test_granted_join_builds_a_light_session(rig):
    gs, server, agent = rig
    gs.load_bit("test_bit")
    _hello(server, agent)
    _handshake(server, agent, gs)
    # A validation alone builds nothing: the bridge comes with the role.
    assert "ie1" not in agent.bridges
    assert server.addressed("/ie1/validated")[0]["args"] == [gs.round_id,
                                                             "player"]
    _start(agent, gs)
    assert agent.bridges["ie1"].session is not None


def test_denied_join_sends_deny_with_engine_reason(rig):
    gs, server, agent = rig
    gs.load_bit("test_bit")
    _hello(server, agent)
    _handshake(server, agent, gs, node="NO_SUCH_NODE")

    denies = server.addressed("/ie1/deny")
    assert denies[0]["args"][0] == "no such node"
    assert "ie1" not in agent.bridges


def test_denied_join_calls_the_on_join_denied_sink():
    gs = GameServer({"test_bit": TestBit})
    server = FakeServer()
    calls = []
    agent = DeviceLinkAgent(gs, server,
                            on_join_denied=lambda dev, node, reason: calls.append(
                                (dev, node, reason)), clock=time.monotonic)
    gs.load_bit("test_bit")
    _hello(server, agent)
    _handshake(server, agent, gs, node="NO_SUCH_NODE")

    assert calls == [("ie1", "NO_SUCH_NODE", "no such node")]


def test_a_raising_on_join_denied_sink_does_not_stop_the_deny_reply():
    """Same guarantee as on_room_frame: a failing sink must not strand the
    device without its /deny reply."""
    gs = GameServer({"test_bit": TestBit})
    server = FakeServer()

    def boom(dev, node, reason):
        raise RuntimeError("sink exploded")

    agent = DeviceLinkAgent(gs, server, on_join_denied=boom, clock=time.monotonic)
    gs.load_bit("test_bit")
    _hello(server, agent)
    _handshake(server, agent, gs, node="NO_SUCH_NODE")   # must not raise

    denies = server.addressed("/ie1/deny")
    assert denies[0]["args"][0] == "no such node"


def test_handshake_with_no_bit_loaded_is_denied(rig):
    gs, server, agent = rig
    _hello(server, agent)
    _handshake(server, agent, gs)
    # Spec 2026-10-01 section 3.4: the v3 reason for "no Bit" is
    # "registration closed".
    assert server.addressed("/ie1/deny")[0]["args"] == [
        "registration closed", "no Bit loaded"]


def test_verb_refusal_becomes_an_error_event(rig):
    gs, server, agent = rig
    gs.load_bit("test_bit")
    _hello(server, agent)
    _start(agent, gs)              # ie1 holds the jam role from start
    assert gs.registration.assignments["ie1"][1] == "jammer"
    server.deliver("c1", "/game/wiggle", "s", ["ie1"])
    agent.poll()
    assert server.addressed("/ie1/error")[0]["args"] == \
        ["wiggle", "unknown verb 'wiggle'"]


def test_malformed_envelope_is_dropped_silently(rig):
    gs, server, agent = rig
    server.arrive("c1")
    server.inbound.append(("c1", {"nonsense": True}))
    agent.poll()          # must not raise
    assert server.sent == []


def test_release_sends_release_and_clears_the_bridge():
    """gs.abort() starts the release path (DeviceLinkAgent._on_release),
    which now plays the device's closing fade before dropping it -- see
    tests/test_devicelink_frames.py for the detailed fade-then-release test.
    A fake clock (rather than the `rig` fixture's real one) is needed so the
    fade actually finishes within a bounded number of poll()s here. gs
    shares the SAME clk as the agent -- see _agent_with_joined_device's
    docstring for why an unsynced GameServer clock now makes poll()'s
    reap_stale() reap the device immediately."""
    clk = iter(_CLOSING_CLOCK_SCHEDULE).__next__
    gs = GameServer({"test_bit": TestBit}, clock=clk)
    server = FakeServer()
    agent = DeviceLinkAgent(gs, server, clock=clk)
    gs.load_bit("test_bit")
    _hello(server, agent)
    _join(server, agent, gs)
    gs.abort()
    _drain_releases(agent, ["ie1"])
    assert server.addressed("/ie1/release")
    assert "ie1" not in agent.bridges


def test_hello_then_canvas_is_stored(rig):
    gs, server, agent = rig
    _hello(server, agent)
    server.deliver("c1", "/game/canvas", "ss", ["ie1", "http://h:1/"])
    agent.poll()
    assert agent.canvas_urls() == {"ie1": "http://h:1/"}


def test_bad_scheme_canvas_url_is_refused_not_stored(rig):
    gs, server, agent = rig
    _hello(server, agent)
    server.deliver("c1", "/game/canvas", "ss", ["ie1", "javascript:x"])
    agent.poll()
    assert agent.canvas_urls() == {}


def test_canvas_urls_returns_a_copy(rig):
    gs, server, agent = rig
    _hello(server, agent)
    server.deliver("c1", "/game/canvas", "ss", ["ie1", "http://h:1/"])
    agent.poll()
    agent.canvas_urls().clear()
    assert agent.canvas_urls() == {"ie1": "http://h:1/"}


class _RecordingObserver:
    """Records every on_devices_change() call -- see control/engine.py's
    GameServer.add_observer for the observer protocol this mimics."""

    def __init__(self):
        self.calls = 0

    def on_devices_change(self):
        self.calls += 1


def test_canvas_for_non_fixture_dev_fires_devices_changed(rig):
    """A canvas url for a non-fixture dev arrives strictly after hello's own
    devices_changed broadcast (which went out with url still null), and
    nothing else re-fires devices_changed for it -- so _on_canvas has to poke
    the engine's observers itself. Room-fixture devs need no such poke:
    poll()'s _broadcast_room_if_changed diff already covers them (see
    docs/MM_TERRARIUM.md and this file's other canvas tests)."""
    gs, server, agent = rig
    observer = _RecordingObserver()
    gs.add_observer(observer)
    _hello(server, agent)
    before = observer.calls
    server.deliver("c1", "/game/canvas", "ss", ["ie1", "http://h:1/"])
    agent.poll()
    assert observer.calls == before + 1
    assert agent.canvas_urls() == {"ie1": "http://h:1/"}


def test_repeat_canvas_with_same_url_does_not_refire(rig):
    gs, server, agent = rig
    observer = _RecordingObserver()
    gs.add_observer(observer)
    _hello(server, agent)
    server.deliver("c1", "/game/canvas", "ss", ["ie1", "http://h:1/"])
    agent.poll()
    after_first = observer.calls

    server.deliver("c1", "/game/canvas", "ss", ["ie1", "http://h:1/"])
    agent.poll()
    assert observer.calls == after_first


def test_release_clears_the_canvas_url():
    """Same release path as test_release_sends_release_and_clears_the_bridge
    above: gs.abort() starts the closing fade, and _finish_release is what
    actually pops per-dev state once it completes."""
    clk = iter(_CLOSING_CLOCK_SCHEDULE).__next__
    gs = GameServer({"test_bit": TestBit}, clock=clk)
    server = FakeServer()
    agent = DeviceLinkAgent(gs, server, clock=clk)
    gs.load_bit("test_bit")
    _hello(server, agent)
    server.deliver("c1", "/game/canvas", "ss", ["ie1", "http://h:1/"])
    agent.poll()
    _join(server, agent, gs)
    assert "ie1" in agent.bridges
    gs.abort()
    _drain_releases(agent, ["ie1"])
    assert agent.canvas_urls() == {}


def test_light_cue_reaches_the_devices_session(rig):
    gs, server, agent = rig
    gs.load_bit("test_bit")
    _hello(server, agent)
    _join(server, agent, gs)
    session = agent.bridges["ie1"].session
    gs.on_light_cue("ie1", 0xB0, 74, 100)     # must not raise
    assert session is agent.bridges["ie1"].session


def test_a_raising_transport_does_not_strand_any_device_on_release():
    """A release-notify send failure for one device must not leave any
    device's bridge stranded, nor wedge the engine outside IDLE -- the
    boundary-rule-2 guarantee that both DeviceLinkAgent._on_release and
    GameServer._unload's release loop now provide independently. This holds
    all the way through the closing fade too: every /<dev>/leds and the
    eventual /<dev>/release send can fail (RaisingSendServer always raises)
    without preventing the fade from finishing or the bridge from being
    dropped -- _finish_release's map cleanup does not depend on the send
    succeeding, see devicelink/agent.py. gs shares the SAME clk as the
    agent -- see _agent_with_joined_device's docstring."""
    clk = iter(_CLOSING_CLOCK_SCHEDULE).__next__
    gs = GameServer({"test_bit": TestBit}, clock=clk)
    server = RaisingSendServer()
    agent = DeviceLinkAgent(gs, server, clock=clk)
    gs.load_bit("test_bit")

    _hello(server, agent, client="c1", dev="ie1")
    _handshake(server, agent, gs)
    _hello(server, agent, client="c2", dev="ie2")
    _start(agent, gs)        # ie1 scored, ie2 jam

    assert set(agent.bridges) == {"ie1", "ie2"}

    gs.abort()          # must not raise, must not wedge

    assert gs.state == State.IDLE
    _drain_releases(agent, ["ie1", "ie2"])   # must not raise, must not wedge
    assert agent.bridges == {}


def test_failing_on_grant_sends_error_not_role_and_omits_the_bridge(rig, monkeypatch):
    gs, server, agent = rig
    gs.load_bit("test_bit")

    class ExplodingBridge:
        def __init__(self, capability=None, clock=None):
            pass

        def on_grant(self, result):
            raise RuntimeError("boom")

    monkeypatch.setattr("devicelink.agent.DeviceBridge", ExplodingBridge)
    _hello(server, agent)
    _join(server, agent, gs)

    assert server.addressed("/ie1/role") == []
    assert server.addressed("/ie1/error")[0]["args"] == \
        ["role", "could not build light session"]
    assert "ie1" not in agent.bridges


def test_joined_device_receives_the_breath_on_cc11():
    # Declaring `level` opts aurora out of its own breathing clock, so Control
    # has to drive it. Without this, a devicelink device renders a static
    # surface: the regression this task exists to prevent. The join poll()
    # already sent this device's first breath (see _agent_with_joined_device),
    # so time has to move deliberately for a further poll() to send another
    # one -- a real clock's microseconds between statements would not clear
    # the ~47 ms quantization step, which is why this fixture hands us clk.
    gs, server, agent, dev, clk = _agent_with_joined_device()
    seen = []
    agent.bridges[dev].session.feed_midi = lambda s, a, b: seen.append((s, a, b))
    clk.advance(1.0)
    agent.poll()
    assert [m for m in seen if m[0] == 0xB0 and m[1] == BREATH_CC]


def test_breath_is_only_sent_when_the_value_changes():
    # 44 Hz tick, ~6 s envelope: resending an unchanged 7-bit value every frame
    # is pure noise on the render path. Pin both directions: no time movement
    # means no resend, and moving time means exactly one.
    gs, server, agent, dev, clk = _agent_with_joined_device()
    seen = []
    agent.bridges[dev].session.feed_midi = lambda s, a, b: seen.append((s, a, b))
    for _ in range(3):
        agent.poll()                      # clock does not move: no resend
    assert not [m for m in seen if m[1] == BREATH_CC]
    clk.advance(1.0)
    agent.poll()
    breaths = [m for m in seen if m[1] == BREATH_CC]
    assert len(breaths) == 1


def _agent_with_a_breathless_device(dev="ie1"):
    """_agent_with_joined_device's sibling, with TEST_PLAYER_NODE's role
    declaring Role.breath=False. Mutated on the registration's own role-table
    snapshot (the same object GameServer.join composes from), because a Bit
    rebuilds role_table on every property access."""
    clk = _Clock()
    gs = GameServer({"test_bit": TestBit}, clock=clk)
    server = FakeServer()
    agent = DeviceLinkAgent(gs, server, clock=clk)
    gs.load_bit("test_bit")
    table = gs.registration.role_table.roles
    name = gs.registration.role_table.node_map["TEST_PLAYER_NODE"][0]
    table[name] = replace(table[name], breath=False)
    _hello(server, agent, client="c1", dev=dev)
    _join(server, agent, gs, dev=dev)
    return gs, server, agent, dev, clk


def test_a_role_that_opts_out_of_the_breath_is_never_fed_cc11():
    """Role.breath=False (control/roles.py) says the Bit drives cc:11
    itself. Control's breath is on that same lane and is fed every tick, so
    without the opt-out it overwrites the Bit's own values within a frame or
    two -- exactly what made MetronomeBit 1.0.0's every-beat pulse
    invisible in the live run of 2026-09-08. Non-vacuous the same way the closing test
    below is: clk.advance(1.0) guarantees a changed breath value, and the
    identical advance DOES produce one in
    test_joined_device_receives_the_breath_on_cc11."""
    gs, server, agent, dev, clk = _agent_with_a_breathless_device()
    seen = []
    agent.bridges[dev].session.feed_midi = lambda s, a, b: seen.append((s, a, b))
    clk.advance(1.0)
    agent.poll()
    assert not [m for m in seen if m[1] == BREATH_CC]


def test_a_breathless_dev_breathes_again_when_it_rejoins_a_breathing_role():
    """The flag is a property of the role a dev currently holds, not of the
    dev. A role never switches mid-round in contract v3 (spec 2026-10-01
    section 3.3), so the rejoin is the next round's: abort, reload the
    Bit (whose player breathes), handshake, start. The device must breathe
    again rather than stay breathless for the rest of the process."""
    gs, server, agent, dev, clk = _agent_with_a_breathless_device()
    assert dev in agent._breathless
    gs.abort()
    _drain_releases(agent, [dev])
    gs.load_bit("test_bit")
    _join(server, agent, gs, dev=dev)
    assert agent.bridges[dev].session is not None
    assert dev not in agent._breathless
    seen = []
    agent.bridges[dev].session.feed_midi = lambda s, a, b: seen.append((s, a, b))
    clk.advance(1.0)
    agent.poll()
    assert [m for m in seen if m[1] == BREATH_CC]


def test_a_closing_device_is_not_fed_the_breath():
    # It is rendering its release fade; the breath would fight it. Genuinely
    # non-vacuous: clk.advance(1.0) guarantees a changed value, so without the
    # closing guard this would produce exactly one breath (see
    # test_joined_device_receives_the_breath_on_cc11, same advance, same
    # starting state, breath IS sent there).
    gs, server, agent, dev, clk = _agent_with_joined_device()
    agent._closing[dev] = 0
    seen = []
    agent.bridges[dev].session.feed_midi = lambda s, a, b: seen.append((s, a, b))
    clk.advance(1.0)
    agent.poll()
    assert not [m for m in seen if m[1] == BREATH_CC]


def test_play_cue_is_sent_to_the_device():
    """A Bit's PlayCue reaches the joined device as /<dev>/play."""
    from control.cues import PlayCue

    gs = GameServer({"test_bit": TestBit})
    server = FakeServer()
    agent = DeviceLinkAgent(gs, server, clock=time.monotonic)
    gs.load_bit("test_bit")

    client = object()
    server.arrive(client)
    server.inbound.append((client, {
        "timestamp": 0.0, "address": "/game/hello",
        "typespec": "sss", "args": ["ie1", "fake", "1"]}))
    server.inbound.append((client, {
        "timestamp": 0.0, "address": "/game/handshake",
        "typespec": "sss", "args": ["ie1", gs.round_id, "TEST_PLAYER_NODE"]}))
    agent.poll()
    # The scored "player" role is validated in SETUP and granted at
    # start (spec 2026-10-01 section 3.4).
    gs.run()
    assert gs.registration.assignments["ie1"][1] == "player"

    gs.bit.verb_handlers = lambda: {
        "boop": lambda d, args, at: [PlayCue(d, "click", "hard")]}
    gs.data("ie1", "boop", ["ie1"])

    plays = [m for _c, m in server.sent if m["address"] == "/ie1/play"]
    assert plays == [{"timestamp": 0.0, "address": "/ie1/play",
                      "typespec": "ss", "args": ["click", "hard"]}]


def test_play_cue_for_unknown_device_is_dropped():
    """_send with no registered client must not raise."""
    from control.cues import PlayCue

    gs = GameServer({"test_bit": TestBit})
    server = FakeServer()
    agent = DeviceLinkAgent(gs, server, clock=time.monotonic)
    gs.load_bit("test_bit")
    gs.run()

    agent._on_play_cue("ie9", "click", "")
    assert server.sent == []


# --- Room light wiring (devicelink/agent.py's own routing, see design spec
# section 5's approved behavior plus this task's brief for why the check
# lives here rather than in control/engine.py's cue dispatch) -------------

def _room_ready_game_server(bound=None):
    """A GameServer with TestBit loaded and its Room's `main` fixture
    already bound to 'sim-room-main' -- the state DeviceLinkAgent sees once
    harness/terrarium_boot.py has already called boot(). `accent` is left
    unbound by default: these tests are fundamentally about cue
    timing/routing on ONE fixture, and leaving `accent` unbound doubles as
    coverage that a partially bound Room still renders (design spec section
    6)."""
    if bound is None:
        bound = {"main": "sim-room-main"}
    binding = RoomBindingRegistry()
    gs = GameServer({"TestBit": TestBit}, room_binding=binding)
    gs.room = Room(name="TEST", profile=TEST_PROFILE, node_id="ROOM_TEST_NODE")
    # Lobby off: the agent is built after this load_bit, so it stands the
    # lobby up at construction, and these tests are about the Bit's own
    # ROOM declaration.
    gs.load_bit("TestBit", config=_no_lobby_config())
    for fixture, dev in bound.items():
        gs.room.bound[fixture] = dev
        binding.bind("TEST", fixture, dev)
    return gs


def _demo_room_ready_game_server(bound=None):
    """DEMO-flavored sibling of _room_ready_game_server(): TestBit loaded
    against RoomType.DEMO instead of TEST, with DEMO's one fixture ("array",
    864px / 3456 channels -- see control/room_profile.py's ROOM_PROFILES)
    bound. This is the regression coverage for the ChannelError bug: nothing
    before this test drove _render_room() above 512 channels."""
    if bound is None:
        bound = {"array": "sim-room-array"}
    binding = RoomBindingRegistry()
    gs = GameServer({"TestBit": TestBit}, room_binding=binding)
    gs.room = Room(name="DEMO", profile=DEMO_PROFILE, node_id="ROOM_DEMO_NODE")
    gs.load_bit("TestBit")
    for fixture, dev in bound.items():
        gs.room.bound[fixture] = dev
        binding.bind("DEMO", fixture, dev)
    return gs


def test_render_room_does_not_raise_for_a_profile_wider_than_512_channels():
    """Regression test for the DEMO Room ChannelError bug: DEMO's profile is
    864px / 3456 channels, well past one DMX universe. Before the
    channel_count fix, _setup_room() built the Room's light sink over a
    hardcoded 512-channel Universe, so every render_into() call raised
    ChannelError -- caught and silently swallowed by _render_room(), so the
    Room's light never rendered a single frame against a real Arco."""
    gs = _demo_room_ready_game_server()
    server = FakeServer()
    agent = DeviceLinkAgent(gs, server, clock=time.monotonic)
    agent.transport.bind_dev("sim-room-array", object())   # simulate the hello handshake

    array = next(f for f in DEMO_PROFILE.fixtures if f.name == "array")
    universe = agent._fixtures["array"].universe
    assert len(universe) == array.pixel_count * 4

    agent._render_room()   # must not raise, and must actually send a frame

    sent = server.addressed("/sim-room-array/leds")
    assert sent


def _agent_with_bound_room(monkeypatch):
    """An agent with its Room's `main` fixture bound to 'sim-room-main',
    every fixture session replaced by a FakeFixtureSession rather than a
    real luxaeterna one -- for tests about cue routing/timing, where what
    matters is which MIDI tuple reached the session and when, not the
    rendered frame."""
    gs = _room_ready_game_server()
    sessions = _fake_sessions(monkeypatch)
    agent = DeviceLinkAgent(gs, FakeServer(), clock=time.monotonic)
    return gs, agent, sessions["room_test_main"]


def test_room_light_session_built_from_bit_declaration():
    gs = _room_ready_game_server()
    server = FakeServer()

    agent = DeviceLinkAgent(gs, server, clock=time.monotonic)

    assert set(agent._fixtures) == {"main", "accent"}


def test_room_dev_cue_routes_to_its_fixture_session_not_normal_bridges():
    """Real wall-clock time (the DeviceLinkAgent default) can't advance the
    session past its ~1.5s sys:loaded signature within a synchronous test
    body -- same fake-clock idiom as tests/test_devicelink_frames.py's
    CLOCK_SCHEDULE. Settle the session into RUNNING (and let aurora's level
    glide converge, luxaeterna's synth/presets.py _AURORA_LEVEL_GLIDE_TAU)
    before taking the baseline frame, so the room's aurora is not still
    breathing/fading on its own -- the room role declares `level` with no
    cc:11 lane, so once settled the frame is otherwise static, and any
    change after feeding cc:74 can only come from the cue actually reaching
    the session (not a tautological "frames differ" from an unrelated
    transition)."""
    clk = _Clock()
    gs = _room_ready_game_server()
    server = FakeServer()
    agent = DeviceLinkAgent(gs, server, clock=clk)
    session = agent._fixtures["main"].session
    universe = agent._fixtures["main"].universe

    for _ in range(5):
        clk.advance(2.0)
        session.render_into(universe)
    assert session.state == "running"
    baseline = bytes(universe.get_frame()[:36])

    gs.on_light_cue("sim-room-main", 0xB0, 74, 100)
    agent._render_room()   # the untimed cue above already reached the
                            # session synchronously inside on_light_cue; this
                            # call renders+sends the resulting frame, it
                            # does not feed anything
    clk.advance(2.0)
    session.render_into(universe)
    after = bytes(universe.get_frame()[:36])

    assert "sim-room-main" not in agent.bridges   # never treated as a player device
    assert after != baseline   # the fed cc:74 actually changed aurora's hue


def test_render_room_sends_leds_event_when_frame_changes():
    gs = _room_ready_game_server()
    server = FakeServer()
    agent = DeviceLinkAgent(gs, server, clock=time.monotonic)
    client = object()
    agent.transport.bind_dev("sim-room-main", client)   # simulate the hello handshake

    agent._render_room()

    sent = server.addressed("/sim-room-main/leds")
    assert sent


def test_no_room_configured_leaves_room_wiring_inert():
    gs = GameServer({"TestBit": TestBit})   # no room_binding, no room
    gs.load_bit("TestBit")
    server = FakeServer()

    agent = DeviceLinkAgent(gs, server, clock=time.monotonic)   # no Room configured at all

    assert agent._fixtures == {}
    agent._render_room()   # must not raise


# --- Ambient rendering (Task 7, spec section 6): a Room with no Bit's ROOM
# role renders each fixture's own instrument's ambient declaration instead of
# going unbuilt -- DEMO's `array` fixture declares venue_array (aurora light
# + flsyn drone); TEST's fixtures declare dev_strip_main/dev_strip_accent
# (no ambient). ---------------------------------------------------------

def _instrument_names(manifest_calls):
    """The `instrument` name of every LightInstrumentDecl LightManifest.
    from_dict actually parsed, across every call recorded by the spy below
    -- what matters for these tests is WHICH declaration reached the
    session factory, not any other manifest detail."""
    return [decl.instrument for call in manifest_calls
            for decl in call.instruments]


def _spy_on_light_manifest(monkeypatch):
    """Wrap LightManifest.from_dict so every parsed manifest -- the actual
    input _setup_room fed it, ambient or role-composed -- is recorded, in
    call order. This is the file's existing spy-on-a-collaborator pattern
    (see test_failing_on_grant_sends_error_not_role_and_omits_the_bridge),
    applied to the seam Task 7's brief calls out: assert on the manifest
    fed to the session factory."""
    from luxaeterna.synth.manifest import LightManifest
    calls = []
    orig = LightManifest.from_dict

    def spy(d):
        manifest = orig(d)
        calls.append(manifest)
        return manifest

    monkeypatch.setattr(LightManifest, "from_dict", staticmethod(spy))
    return calls


def _demo_room_no_bit_game_server():
    """A GameServer with a DEMO Room already set but NO Bit loaded -- the
    state ambient rendering exists to cover (spec section 6). `array` is
    bound so the audio tests below have a canonical dev to grant against,
    mirroring _demo_room_ready_game_server()'s own default binding."""
    gs = GameServer({"TestBit": TestBit})
    gs.room = Room(name="DEMO", profile=DEMO_PROFILE, node_id="ROOM_DEMO_NODE")
    gs.room.bound["array"] = "sim-room-array"
    return gs


def test_ambient_session_built_with_no_bit_loaded(monkeypatch):
    calls = _spy_on_light_manifest(monkeypatch)
    gs = _demo_room_no_bit_game_server()

    agent = DeviceLinkAgent(gs, FakeServer(), clock=time.monotonic)

    assert set(agent._fixtures) == {"array"}
    assert "aurora" in _instrument_names(calls)


def test_ambient_session_is_empty_when_fixtures_declare_no_ambient(monkeypatch):
    """TEST's fixtures are dev_strip_main/dev_strip_accent, which declare no
    ambient. Every fixture still gets a session from Room load -- the Room is
    loaded with all its instruments -- it just has nothing to render."""
    gs = GameServer({"TestBit": TestBit})
    gs.room = Room(name="TEST", profile=TEST_PROFILE, node_id="ROOM_TEST_NODE")
    _fake_sessions(monkeypatch)

    agent = DeviceLinkAgent(gs, FakeServer(), clock=time.monotonic)

    assert set(agent._fixtures) == {"main", "accent"}
    assert agent._fixtures["main"].session.manifest.instruments == []
    assert agent._fixtures["accent"].session.manifest.instruments == []


def test_bitless_bound_fixture_still_gets_an_audio_voice(monkeypatch):
    """An audio-capable fixture on a Bit-less, ambient-less Room (TEST's
    dev_strip_main/dev_strip_accent, which declare no ambient at all)
    still gets its own AudioBridge voice, keyed by fixture NAME -- the
    built-ins (ping's note pair, stop's silence) need somewhere to land
    even with no Bit loaded and no ambient declaration. `accent` is never
    bound in this test, and gets a voice too: audio is granted from Room
    load now, regardless of binding (Task 7)."""
    gs = GameServer({"TestBit": TestBit})
    gs.room = Room(name="TEST", profile=TEST_PROFILE, node_id="ROOM_TEST_NODE")
    gs.room.bound["main"] = "sim-room-main"
    audio = _FakeAudioBridge()
    _fake_sessions(monkeypatch)

    agent = DeviceLinkAgent(gs, FakeServer(), room_audio=audio, clock=time.monotonic)

    # Still nothing to render on either fixture ...
    assert agent._fixtures["main"].session.manifest.instruments == []
    # ... but both hold a voice, keyed by name.
    assert set(audio.granted) == {"main", "accent"}
    assert agent._room_audio_fixtures == {"main", "accent"}


def _animated_ambient_game_server():
    """A DEMO-shaped Room whose one fixture's instrument declares a
    GENERATOR Function on cc:74, no Bit loaded -- the fixture case Task 5's
    brief carves out (terrarium.toml's shipped dev_strip_main/dev_strip_accent
    stay unanimated;
    this is the animated case the test fixtures carry)."""
    from control.cues import TARGET
    from control.functions import Function, FunctionKind, GeneratorSpec
    from control.instrument import Instrument
    from control.room_profile import RoomBlock, RoomFixture, RoomProfile, RoomZone

    animated = Instrument(
        name="animated_surface",
        capabilities=frozenset({"light.surface", "audio.flsyn"}),
        accepted_cues=("midi",),
        light_manifest={"instruments": [
            {"instrument": "aurora", "target": "primary"}]},
        ugen_manifest={"instruments": [
            {"instrument": "flsyn", "program": 89,
             "drone": {"key": 48, "velocity": 80}}]},
        functions=(Function(
            name="glow", description="ambient breathing glow",
            kind=FunctionKind.GENERATOR,
            generator=GeneratorSpec(dev=TARGET, status=0xB0, data1=74,
                                    waveform="triangle", period=12.0,
                                    lo=0, hi=127)),))
    profile = RoomProfile(surface_id="room_anim", fixtures=(
        RoomFixture(name="main", blocks=(RoomBlock("main", 0, 10),),
                   zones=(RoomZone("all", 0, 10),), instrument=animated),))
    gs = GameServer({"TestBit": TestBit})
    # Named DEMO (not a fresh room type) so gs.load_bit("TestBit") below
    # resolves TestBit's declared ROOM role via room_role_name("DEMO") --
    # the swap this file's other ambient<->Bit tests already exercise.
    gs.room = Room(name="DEMO", profile=profile, node_id="ROOM_ANIM_NODE")
    gs.room.bound["main"] = "sim-anim-main"
    return gs, profile


def test_ambient_generator_feeds_the_room_session_on_tick():
    gs, profile = _animated_ambient_game_server()
    clock_value = [0.0]

    agent = DeviceLinkAgent(gs, FakeServer(), clock=lambda: clock_value[0])

    # period=12.0, lo=0, hi=127: at elapsed=3.0 (quarter cycle) the triangle
    # waveform is a quarter of the way up -- frac=0.5, value=round(63.5)=64,
    # matching GeneratorRunner.value's own contract.
    clock_value[0] = 3.0
    agent.poll()

    assert agent.controllers()["main"].get(74) == 64


def test_ambient_generator_is_not_fed_once_a_bit_is_loaded():
    gs, profile = _animated_ambient_game_server()
    clock_value = [0.0]
    agent = DeviceLinkAgent(gs, FakeServer(), clock=lambda: clock_value[0])

    gs.load_bit("TestBit")   # TestBit declares DEMO room_manifests -> ROOM role
    assert agent._fixtures["main"].generators is None

    clock_value[0] = 3.0
    agent.poll()   # must not raise, and must not consult the dropped runner


def test_ambient_generator_unwire_then_rewire_resets_elapsed():
    """Fix-round-1 regression (Important finding 1): unwire_room() must
    drop the ambient runner/start time so a stale feed can never reach a
    gone Room, and a later rewire must rebuild the runner with a FRESH
    start time -- elapsed measured from the new session, not carried over
    from the old one."""
    gs, profile = _animated_ambient_game_server()
    clock_value = [0.0]
    agent = DeviceLinkAgent(gs, FakeServer(), clock=lambda: clock_value[0])

    clock_value[0] = 3.0
    agent.poll()
    assert agent.controllers()["main"].get(74) == 64   # ambient is live

    # Mirror control/terrarium.py's unload_room(): gs.room is cleared to
    # None BEFORE the observer notification fires unwire_room() (see
    # test_unwire_room_releases_the_ambient_audio_grant_and_stops_the_drone
    # above for the same ordering).
    gs.room = None
    agent.unwire_room()

    assert agent._fixtures == {}
    assert agent._ambient_start is None
    clock_value[0] = 9.0
    agent.poll()   # must not raise, and must not feed a gone Room
    assert agent.controllers() == {}

    # Rewire onto the SAME (still-live) profile -- mirrors a Console
    # `load_room` reloading the same room.
    gs.room = Room(name="DEMO", profile=profile, node_id="ROOM_ANIM_NODE")
    gs.room.bound["main"] = "sim-anim-main"
    agent.rewire_room()

    assert agent._ambient_start == 9.0   # fresh start, not the old run's 0.0
    # Immediately at rewire time (elapsed=0), the triangle waveform is at
    # its origin: phase=0, frac=0, value=lo=0.
    agent.poll()
    assert agent.controllers()["main"].get(74) == 0


def test_load_bit_swaps_ambient_for_the_bits_room_declaration(monkeypatch):
    calls = _spy_on_light_manifest(monkeypatch)
    gs = _demo_room_no_bit_game_server()
    agent = DeviceLinkAgent(gs, FakeServer(), clock=time.monotonic)
    assert "aurora" in _instrument_names([calls[-1]])

    # Lobby off: this test is about the ambient <-> Bit ROOM swap, and the
    # lobby's own SETUP swap would be the last manifest built instead.
    gs.load_bit("TestBit", config=_no_lobby_config())

    assert set(agent._fixtures) == {"array"}
    assert "rainbow" in _instrument_names([calls[-1]])


def test_unload_bit_swaps_back_to_ambient(monkeypatch):
    calls = _spy_on_light_manifest(monkeypatch)
    gs = _demo_room_no_bit_game_server()
    agent = DeviceLinkAgent(gs, FakeServer(), clock=time.monotonic)
    gs.load_bit("TestBit", config=_no_lobby_config())
    assert "rainbow" in _instrument_names([calls[-1]])

    gs.abort()   # -> UNLOADING -> IDLE; no Bit, no ROOM role any more

    assert set(agent._fixtures) == {"array"}
    assert "aurora" in _instrument_names([calls[-1]])


def test_ambient_audio_drone_starts_at_room_ready():
    gs = _demo_room_no_bit_game_server()
    pool = FakePool()
    room_audio = AudioBridge(pool)

    agent = DeviceLinkAgent(gs, FakeServer(), room_audio=room_audio, clock=time.monotonic)

    assert len(pool.acquired) == 1
    voice = pool.acquired[0]
    assert any(call[0] == "note_on" for call in voice.sent)
    assert agent.room_audio is room_audio


def test_ambient_audio_swaps_to_the_bits_drone_at_load(monkeypatch):
    gs = _demo_room_no_bit_game_server()
    pool = FakePool()
    room_audio = AudioBridge(pool)
    agent = DeviceLinkAgent(gs, FakeServer(), room_audio=room_audio, clock=time.monotonic)
    ambient_voice = pool.acquired[0]

    gs.load_bit("TestBit")

    assert len(pool.acquired) == 2   # ambient voice released, Bit's granted fresh
    assert ambient_voice.sent[-1][0] in ("note_off", "all_off")


def test_unwire_room_releases_the_ambient_audio_grant_and_stops_the_drone():
    """Final-review Important finding: unload_room only requires gs.state ==
    IDLE, which ambient audio (granted at ROOM_READY with no Bit loaded)
    routinely satisfies. unwire_room() -- the NO_ROOM-entry counterpart Console
    `unload_room` triggers -- must release the Room's outstanding audio grant
    and stop its drone the same way _setup_room()'s own ambient<->Bit swap
    does, or the AudioBridge's finite voice pool leaks a voice and the drone
    note is left sounding on every ambient-Room unload cycle."""
    gs = _demo_room_no_bit_game_server()
    pool = FakePool()
    room_audio = AudioBridge(pool)
    agent = DeviceLinkAgent(gs, FakeServer(), room_audio=room_audio, clock=time.monotonic)
    voice = pool.acquired[0]
    assert any(call[0] == "note_on" for call in voice.sent)   # drone is live

    # Mirror control/terrarium.py's unload_room(): it clears gs.room to None
    # BEFORE the ROOM_READY -> NO_ROOM observer notification fires
    # unwire_room(), so unwire_room cannot recover the canonical dev from
    # gs.room -- it must have cached it at grant time.
    gs.room = None
    agent.unwire_room()

    assert voice in pool.released
    assert voice.sent[-1][0] in ("note_off", "all_off")


# --- Room cue timing: the Room branch of _on_light_cue queues on
# self._room_cues (a TimedQueue) instead of feeding immediately, so the
# Room's light waits for its declared time the same way Task 7's per-device
# path (a different mechanism -- a held frame, not held MIDI) will. Only
# _render_room's drain, at the top of the existing render step, actually
# feeds the bridge. ---------------------------------------------------------

def test_a_timed_room_cue_is_withheld_until_its_time(monkeypatch):
    """The Room's light must not jump ahead to its declared time before
    that time arrives."""
    gs, agent, bridge = _agent_with_bound_room(monkeypatch)
    agent._clock = lambda: 100.0

    gs.on_light_cue("sim-room-main", 0xB0, 74, 100, 100.5)
    agent.poll()
    assert bridge.fed == []

    agent._clock = lambda: 100.5
    agent.poll()
    assert bridge.fed == [(0xB0, 74, 100)]


def test_an_untimed_room_cue_still_applies_on_arrival(monkeypatch):
    gs, agent, bridge = _agent_with_bound_room(monkeypatch)
    gs.on_light_cue("sim-room-main", 0xB0, 74, 100)
    agent.poll()
    assert bridge.fed == [(0xB0, 74, 100)]


def test_a_late_room_cue_applies_and_counts_as_clamped(monkeypatch):
    gs, agent, bridge = _agent_with_bound_room(monkeypatch)
    agent._clock = lambda: 100.0
    gs.on_light_cue("sim-room-main", 0xB0, 74, 100, 99.0)
    agent.poll()
    assert bridge.fed == [(0xB0, 74, 100)]
    assert agent.clamped == 1


# --- Room audio wiring: room_audio (a real AudioBridge) exercised for the
# first time, plus DeviceLinkAgent.on_state_change() starting/stopping the
# Room's Arco drone as the Bit transitions RUNNING/UNLOADING -------------

def test_room_audio_bridge_gets_on_grant_at_setup():
    """Audio is granted from Room load now, bound or not (Task 7): TEST has
    two audio-capable fixtures, `main` (bound by _room_ready_game_server)
    and `accent` (left unbound), so both get their own instrument voice --
    one instrument per fixture, TestBit's room_test role has no welcome."""
    gs = _room_ready_game_server()
    pool = FakePool()
    room_audio = AudioBridge(pool)
    agent = DeviceLinkAgent(gs, FakeServer(), room_audio=room_audio, clock=time.monotonic)

    assert len(pool.acquired) == 2


def test_on_state_change_running_starts_the_drone():
    gs = _room_ready_game_server()
    pool = FakePool()
    room_audio = AudioBridge(pool)
    agent = DeviceLinkAgent(gs, FakeServer(), room_audio=room_audio, clock=time.monotonic)

    agent.on_state_change(State.SETUP, State.RUNNING)

    voice = pool.acquired[0]
    assert any(call[0] == "note_on" for call in voice.sent)


def test_on_state_change_unloading_stops_the_drone():
    gs = _room_ready_game_server()
    pool = FakePool()
    room_audio = AudioBridge(pool)
    agent = DeviceLinkAgent(gs, FakeServer(), room_audio=room_audio, clock=time.monotonic)
    agent.on_state_change(State.SETUP, State.RUNNING)

    agent.on_state_change(State.RUNNING, State.UNLOADING)

    voice = pool.acquired[0]
    assert voice.sent[-1][0] in ("note_off", "all_off")


def test_no_room_audio_injected_state_change_is_a_noop():
    gs = _room_ready_game_server()
    agent = DeviceLinkAgent(gs, FakeServer(), clock=time.monotonic)

    agent.on_state_change(State.SETUP, State.RUNNING)   # must not raise


# --- Audio bridge tick: poll() is the driver-loop step, so it is what has
# to drive AudioBridge.tick() -- nothing else in the stack ever calls it
# (see control/audio.py's tick() docstring: "Called once per driver-loop
# iteration"). Left uncalled, welcome-cue voices are acquired and never
# released (leaking the pool), and a real ArcoSynthPool's poll() -- which
# drives pyarco's scheduler -- never runs either. -------------------------

def test_poll_ticks_the_room_audio_bridge():
    gs = _room_ready_game_server()
    pool = FakePool()
    room_audio = AudioBridge(pool)
    agent = DeviceLinkAgent(gs, FakeServer(), room_audio=room_audio, clock=time.monotonic)
    assert pool.polls == 0   # nothing ticks at construction time

    agent.poll()

    assert pool.polls == 1


def test_poll_with_no_room_audio_injected_does_not_raise():
    gs = _room_ready_game_server()
    agent = DeviceLinkAgent(gs, FakeServer(), clock=time.monotonic)

    agent.poll()   # room_audio defaults to None -- must not raise


def test_poll_releases_a_pending_welcome_cue_after_elapsed_time():
    """Pins the leak: a welcome-cue voice acquired by AudioBridge.on_grant()
    must actually come back to the pool once its declared duration has
    elapsed and poll() has ticked. TestBit's room role (see bits/test_bit.py)
    declares no welcome, so the pending cue here is granted directly against
    the SAME AudioBridge the agent already has wired -- the same shape a
    real player join's welcome chime would take, without threading a whole
    join through DeviceLinkAgent for a case control/audio.py's own
    test_welcome_cue_note_off_fires_after_its_duration_and_frees_the_voice
    already covers at the unit level. clock=clk is shared by both the
    AudioBridge and the agent, matching the fixed construction in
    harness/terrarium_boot.py -- see this task's report for why that
    matters."""
    clk = _Clock()
    gs = _room_ready_game_server()
    pool = FakePool()
    room_audio = AudioBridge(pool, clock=clk)
    agent = DeviceLinkAgent(gs, FakeServer(), room_audio=room_audio, clock=clk)
    player_role = gs.bit.role_table.roles["player"]   # declares welcome.audio
    room_audio.on_grant("extra-dev", player_role)
    cue_voice = pool.acquired[-1]                     # welcome voice, acquired last
    assert cue_voice not in pool.released

    clk.advance(1.0)
    agent.poll()                # welcome duration is 1.5s -- not due yet
    assert cue_voice not in pool.released

    clk.advance(1.0)
    agent.poll()                # now 2.0s elapsed: past due
    assert cue_voice in pool.released


class _RaisingAudioBridge:
    """A room_audio double whose tick() always raises -- exercises the
    boundary guarantee that an audio failure cannot escape into the engine
    tick (boundary rule 2), the same guarantee RaisingSendServer above
    exercises for transport failures. on_grant() is a no-op rather than
    raising too: _setup_room() calls it at construction time, before poll()
    is ever reached, and only the tick() failure is under test here."""

    def on_grant(self, dev, role) -> None:
        pass

    def on_release(self, dev) -> None:
        pass

    def tick(self, now=None) -> None:
        raise RuntimeError("audio tick exploded")


def test_poll_survives_a_raising_audio_tick():
    gs = _room_ready_game_server()
    agent = DeviceLinkAgent(gs, FakeServer(), room_audio=_RaisingAudioBridge(), clock=time.monotonic)

    agent.poll()   # must not raise; must not wedge the engine tick


def test_gesture_stamp_reaches_the_engine():
    """The stamp is already on the envelope and already decoded; only
    _on_verb dropped it. Design Rule 4, timestamps at the source: jitter on
    the way up must not become jitter in the output."""
    gs, server, agent, dev, clk = _agent_with_joined_device()
    seen = []
    gs.data = lambda d, v, a, gesture_time=None: seen.append(gesture_time)
    server.deliver("c1", "/game/tilt", "sf", [dev, 12.0], timestamp=987.5)
    agent.poll()
    assert seen == [987.5]


def test_unstamped_gesture_reaches_the_engine_as_zero():
    """The websocket transport never stamps. GameServer falls back to its
    own clock there, and it can only do that if it is told 0.0 rather than
    something invented by the transport."""
    gs, server, agent, dev, clk = _agent_with_joined_device()
    seen = []
    gs.data = lambda d, v, a, gesture_time=None: seen.append(gesture_time)
    server.deliver("c1", "/game/tilt", "sf", [dev, 12.0])
    agent.poll()
    assert seen == [0.0]


def test_sensed_at_argument_is_the_gesture_time():
    """tap and tilt are "sft": sent deliver-now (timestamp 0) with the
    device's onset as the trailing time argument, which Control reads in
    place of the envelope. An unsynced device's -1 passes through so
    GameServer falls back to its own clock."""
    gs, server, agent, dev, clk = _agent_with_joined_device()
    seen = []
    gs.data = lambda d, v, a, gesture_time=None: seen.append((v, gesture_time))
    server.deliver("c1", "/game/tap", "sft", [dev, 0.0, 41.25], timestamp=0.0)
    server.deliver("c1", "/game/tilt", "sft", [dev, 12.0, 42.5], timestamp=0.0)
    server.deliver("c1", "/game/tap", "sft", [dev, 0.0, -1.0], timestamp=0.0)
    agent.poll()
    assert seen == [("tap", 41.25), ("tilt", 42.5), ("tap", -1.0)]


def test_squeeze_reaches_the_engine_at_its_sensed_at():
    """squeeze is "st": deliver-now, with its onset as the only time."""
    gs, server, agent, dev, clk = _agent_with_joined_device()
    seen = []
    gs.data = lambda d, v, a, gesture_time=None: seen.append((v, a, gesture_time))
    server.deliver("c1", "/game/squeeze", "st", [dev, 43.75], timestamp=0.0)
    agent.poll()
    assert seen == [("squeeze", [dev, 43.75], 43.75)]


def test_room_audio_waits_for_its_moment_and_light_does_not(monkeypatch):
    """One anchor, two releases. Light is fed immediately because its frame
    still has to cross the wire; audio waits until `at` because it reaches
    Arco from Control with no wire in between."""
    gs = _room_ready_game_server()
    sessions = _fake_sessions(monkeypatch)
    audio = _FakeAudioBridge()
    now = [1000.0]
    agent = DeviceLinkAgent(gs, FakeServer(),
                            room_audio=audio, horizon=0.060,
                            clock=lambda: now[0])
    light = sessions["room_test_main"]
    audio.fed.clear()   # drop the RUNNING-transition drone start, if any

    gs.on_light_cue("sim-room-main", 0xB0, 74, 100, 1000.05)
    assert light.fed == [(0xB0, 74, 100)]     # fed on arrival
    agent._render_room()
    assert audio.fed == []                    # not yet: at is 1000.05

    now[0] = 1000.06
    agent._render_room()
    assert audio.fed == [("main", 0xB0, 74, 100)]


def test_room_frame_carries_a_time():
    """Room frames carried NO when at all before this: _render_room called
    leds_event with no timestamp, so they bypassed the device's queue and its
    clamp counter entirely while every per-device frame was scheduled."""
    gs = _room_ready_game_server()
    now = [1000.0]
    server = FakeServer()
    agent = DeviceLinkAgent(gs, server,
                            horizon=0.060, clock=lambda: now[0])
    server.bind_dev("sim-room-main", "c-room")

    gs.on_light_cue("sim-room-main", 0xB0, 74, 100, 1000.05)
    agent._render_room()

    leds = [m for d, m in server.sent if m["address"] == "/sim-room-main/leds"]
    assert leds
    assert leds[-1]["timestamp"] == pytest.approx(1000.05)


def test_a_room_audio_cue_already_past_clamps_and_counts():
    """The horizon being too small must be VISIBLE, not silent. This counter
    is what the separate horizon-measurement task consumes."""
    gs = _room_ready_game_server()
    audio = _FakeAudioBridge()
    now = [1000.0]
    agent = DeviceLinkAgent(gs, FakeServer(),
                            room_audio=audio, horizon=0.060,
                            clock=lambda: now[0])
    audio.fed.clear()

    gs.on_light_cue("sim-room-main", 0xB0, 74, 100, 999.0)   # already past
    agent._render_room()
    assert audio.fed == [("main", 0xB0, 74, 100)]   # released anyway
    assert agent.clamped == 1


# --- Per-fixture audio voices: the Room owns no audio channel of its own
# any more -- every bound, audio-capable fixture gets its own AudioBridge
# grant, keyed by its own real dev. TEST's main/accent fixtures both declare
# audio.flsyn (instruments/dev_strip_main.toml, dev_strip_accent.toml), so
# binding both is what proves two DISTINCT voices, not one shared one. -----

@pytest.fixture
def two_fixture_agent():
    """A TestBit-loaded TEST Room with BOTH fixtures bound, wired to a
    _FakeAudioBridge room_audio so grants/feeds can be asserted per real
    fixture dev. Both devs are pre-bound on the FakeServer so /leds sends
    for either fixture are actually recorded (see FakeServer.send's
    unbound-dev no-op).

    A frozen clock, not time.monotonic: TestBit's ROOM role renders
    `rainbow` (bits/test_bit.py), which -- unlike aurora -- never settles
    and keeps scrolling hue from ctx.time by design (see
    test_an_unchanged_fixture_slice_is_not_resent_after_settling's
    docstring above). A live clock lets real time drift an untouched
    fixture's own rendered frame between two poll()s, which several tests
    below compare byte-for-byte; nothing here needs real time to advance."""
    gs = _room_ready_game_server(
        bound={"main": "sim-room-main", "accent": "sim-room-accent"})
    audio = _FakeAudioBridge()
    server = FakeServer()
    server.bind_dev("sim-room-main", "c-main")
    server.bind_dev("sim-room-accent", "c-accent")
    agent = DeviceLinkAgent(gs, server, room_audio=audio, clock=_Clock())
    return agent, audio, "sim-room-main", "sim-room-accent"


def test_every_audio_fixture_gets_its_own_voice(two_fixture_agent):
    agent, audio, main_dev, accent_dev = two_fixture_agent
    assert set(audio.granted) == {"main", "accent"}
    assert agent._room_audio_fixtures == {"main", "accent"}


def test_audio_is_granted_for_every_audio_fixture_even_when_unbound(monkeypatch):
    """Audio is granted from Room load now, the same way each fixture's own
    session is -- an unbound fixture still holds a voice."""
    gs = _room_ready_game_server(bound={})
    _fake_sessions(monkeypatch)
    audio = _FakeAudioBridge()
    DeviceLinkAgent(gs, FakeServer(), room_audio=audio, clock=time.monotonic)
    assert sorted(d for d, _role in audio.granted.items()) == ["accent", "main"]


def test_a_fixture_midi_cue_feeds_that_fixtures_voice_by_name(two_fixture_agent):
    agent, audio, main, accent = two_fixture_agent
    audio.fed.clear()
    agent.game_server.on_light_cue(accent, 0x90, 60, 100, None)
    agent._render_room()
    assert audio.fed == [("accent", 0x90, 60, 100)]


def test_fixture_midi_feeds_that_fixtures_voice(two_fixture_agent):
    agent, audio, main_dev, accent_dev = two_fixture_agent
    agent._on_light_cue(accent_dev, 0x90, 57, 100, when=agent._clock())
    agent._render_room()
    assert ("accent", 0x90, 57, 100) in audio.fed
    assert all(f[0] != "main" for f in audio.fed)


def test_mute_of_one_fixture_blacks_only_its_slice(two_fixture_agent):
    agent, audio, main_dev, accent_dev = two_fixture_agent
    # Paint main non-black first so the assertion below cannot be satisfied
    # by an idle Room frame that just happens to already be all zero.
    agent._on_solid_cue(main_dev, (0, 0, 0, 255), 0.9, 5.0, agent._clock())
    agent.poll()
    agent._on_mute_change(accent_dev, True)
    agent.poll()

    accent_frame = _last_leds_payload(agent.transport, accent_dev)
    main_frame = _last_leds_payload(agent.transport, main_dev)
    assert set(accent_frame) == {0}
    assert set(main_frame[3::4]) == {round(255 * 0.9)}


def test_mute_of_one_fixture_silences_only_its_voice(two_fixture_agent):
    agent, audio, main_dev, accent_dev = two_fixture_agent
    agent._on_mute_change(accent_dev, True)
    assert audio.silenced == ["accent"]


def test_solid_cue_at_one_fixture_paints_only_its_slice(two_fixture_agent):
    agent, audio, main_dev, accent_dev = two_fixture_agent
    agent.poll()   # settle the initial render
    main_before = _last_leds_payload(agent.transport, main_dev)

    agent._on_solid_cue(accent_dev, (0, 0, 0, 255), 0.9, 5.0, agent._clock())
    agent.poll()

    accent_frame = _last_leds_payload(agent.transport, accent_dev)
    main_frame = _last_leds_payload(agent.transport, main_dev)
    assert set(accent_frame[3::4]) == {round(255 * 0.9)}
    assert main_frame == main_before


def test_only_the_first_granted_fixture_plays_the_welcome():
    """The Room welcomes once, not per fixture -- the second (and every
    later) grant's role is stripped of its welcome declaration before it
    reaches on_grant. TestBit's room role declares no welcome of its own, so
    this is asserted at the AudioBridge level instead (per this task's
    brief), against a role that does."""
    from control.audio import AudioBridge, FakePool
    from control.roles import Role, RoleClass

    welcome_role = Role(
        name="fixture-with-welcome", role_class=RoleClass.ROOM,
        capacity=None, scored=False,
        ugen_manifest={"instruments": [{"instrument": "flsyn"}]},
        welcome={"audio": {"instrument": "chime", "duration": 1.5}})
    pool = FakePool()
    bridge = AudioBridge(pool)

    bridge.on_grant("dev1", welcome_role)
    acquired_after_first = len(pool.acquired)
    from dataclasses import replace
    bridge.on_grant("dev2", replace(welcome_role, welcome=None))

    # First grant: one voice for the instrument, one for the welcome cue.
    assert acquired_after_first == 2
    # Second grant, welcome stripped: only the instrument voice, no cue.
    assert len(pool.acquired) == 3


# --- Per-fixture sessions: every fixture in the profile is loaded with its
# own instrument from Room load, over its OWN strip with its own LOCAL zone
# names (harness/room_surface.py's to_fixture_capability), bound or not.
# Devices are outputs that attach to a fixture. -----------------------------

def test_every_fixture_gets_its_own_session_from_room_load(monkeypatch):
    gs = _room_ready_game_server(bound={})          # nothing bound at all
    sessions = _fake_sessions(monkeypatch)
    agent = DeviceLinkAgent(gs, FakeServer(), clock=time.monotonic)

    assert agent._room_profile == TEST_PROFILE
    assert set(sessions) == {"room_test_main", "room_test_accent"}
    assert sessions["room_test_main"].cap.pixel_count == 60
    assert sessions["room_test_accent"].cap.pixel_count == 30


def test_unbound_fixture_renders_to_the_console_and_sends_nothing(monkeypatch):
    gs = _room_ready_game_server(bound={})
    _fake_sessions(monkeypatch)
    frames = []
    server = FakeServer()
    agent = DeviceLinkAgent(gs, server,
                            on_room_frame=lambda name, frame: frames.append(name), clock=time.monotonic)
    agent._render_room()
    assert sorted(frames) == ["accent", "main"]
    assert server.sent == []


def test_bound_fixture_receives_its_own_frame_stamped_when(monkeypatch):
    gs = _room_ready_game_server(bound={"main": "sim-room-main"})
    _fake_sessions(monkeypatch)
    now = [100.0]
    server = FakeServer()
    server.bind_dev("sim-room-main", "c")
    agent = DeviceLinkAgent(gs, server, horizon=0.5, clock=lambda: now[0])
    agent._render_room()
    (dev, msg), = server.sent
    assert dev == "sim-room-main"
    assert len(msg["args"][0]) == 180      # 60 px x R, G, B
    assert msg["timestamp"] == 100.5


def test_a_light_cue_at_the_accent_feeds_only_the_accents_session(monkeypatch):
    gs = _room_ready_game_server(
        bound={"main": "sim-room-main", "accent": "sim-room-accent"})
    sessions = _fake_sessions(monkeypatch)
    DeviceLinkAgent(gs, FakeServer(), clock=time.monotonic)
    gs.on_light_cue("sim-room-accent", 0xB0, 74, 99, None)
    assert sessions["room_test_accent"].fed == [(0xB0, 74, 99)]
    assert sessions["room_test_main"].fed == []


def test_controllers_are_recorded_per_fixture(monkeypatch):
    gs = _room_ready_game_server(
        bound={"main": "sim-room-main", "accent": "sim-room-accent"})
    _fake_sessions(monkeypatch)
    agent = DeviceLinkAgent(gs, FakeServer(), clock=time.monotonic)
    gs.on_light_cue("sim-room-accent", 0xB0, 74, 99, None)
    assert agent.controllers() == {"main": {}, "accent": {74: 99}}


def test_room_manifest_is_sliced_per_fixture(monkeypatch):
    """TestBit's ROOM role declares rainbow on `primary`: each fixture's
    session must receive one rainbow decl targeting its own `primary`."""
    gs = _room_ready_game_server(bound={"main": "sim-room-main"})
    sessions = _fake_sessions(monkeypatch)
    DeviceLinkAgent(gs, FakeServer(), clock=time.monotonic)
    for key in ("room_test_main", "room_test_accent"):
        decls = sessions[key].manifest.instruments
        assert [(d.instrument, d.target) for d in decls] == [("rainbow", "primary")]


def test_player_devices_still_get_the_shroom_capability():
    """Players remain Testshrooms. Only the Room changed."""
    gs, server, agent, dev, clk = _agent_with_joined_device("ie1")
    assert agent.bridges["ie1"].session.cap.pixel_count == 12


def test_room_frame_is_the_bound_fixtures_own_width():
    gs = _room_ready_game_server()
    server = FakeServer()
    server.bind_dev("sim-room-main", "c-room")
    agent = DeviceLinkAgent(gs, server, clock=time.monotonic)

    for _ in range(3):
        agent.poll()

    frames = [m for dev, m in server.sent if m["address"] == "/sim-room-main/leds"]
    assert frames, "the Room emitted no frame for its bound fixture"
    main = next(f for f in TEST_PROFILE.fixtures if f.name == "main")
    assert len(frames[-1]["args"][0]) == main.pixel_count * 3   # R, G, B
    assert len(frames[-1]["args"][0]) == 180


def test_two_bound_fixtures_each_receive_their_own_width():
    """Each fixture renders its OWN session over its OWN strip, so the two
    frames differ in width by construction -- 60 px of main, 30 px of
    accent. They no longer share one render, so they no longer share one
    presentation time either (each is stamped by its own fixture's pending
    cue time, or this render's own clock reading)."""
    gs = _room_ready_game_server(
        bound={"main": "sim-room-main", "accent": "sim-room-accent"})
    server = FakeServer()
    server.bind_dev("sim-room-main", "c-main")
    server.bind_dev("sim-room-accent", "c-accent")
    agent = DeviceLinkAgent(gs, server, clock=time.monotonic)

    for _ in range(3):
        agent.poll()

    main_frames = [m for d, m in server.sent if m["address"] == "/sim-room-main/leds"]
    accent_frames = [m for d, m in server.sent if m["address"] == "/sim-room-accent/leds"]
    assert main_frames and accent_frames
    assert len(main_frames[-1]["args"][0]) == 180     # main: 60 px x RGB
    assert len(accent_frames[-1]["args"][0]) == 90     # accent: 30 px x RGB


def test_an_unbound_second_fixture_does_not_block_the_first_from_rendering():
    """Partial binding renders -- design spec section 6. One unplugged
    fixture must not black out the rest of the room mid-show."""
    gs = _room_ready_game_server(bound={"main": "sim-room-main"})
    server = FakeServer()
    server.bind_dev("sim-room-main", "c-main")
    agent = DeviceLinkAgent(gs, server, clock=time.monotonic)

    for _ in range(3):
        agent.poll()

    main_frames = [m for d, m in server.sent if m["address"] == "/sim-room-main/leds"]
    accent_frames = [m for d, m in server.sent if m["address"] == "/sim-room-accent/leds"]
    assert main_frames
    assert accent_frames == []   # never bound, never sent to


def test_a_rebind_forces_a_resend_to_the_new_dev_even_with_an_unchanged_frame():
    """_render_room's `dev != st.last_dev` check has to catch a rebind even
    when the fixture's own rendered bytes have not moved -- otherwise the
    newly-bound dev would never receive a first frame at all. A frozen
    clock keeps the two renders' bytes byte-identical, isolating the rebind
    behavior from the Room's own idle animation."""
    clk = _Clock()
    gs = _room_ready_game_server(bound={"main": "sim-room-main"})
    server = FakeServer()
    server.bind_dev("sim-room-main", "c-main")
    server.bind_dev("sim-room-main-2", "c-main-2")
    agent = DeviceLinkAgent(gs, server, clock=clk)

    agent._render_room()
    assert server.addressed("/sim-room-main/leds")

    gs.room.bound["main"] = "sim-room-main-2"
    agent._render_room()   # same clock instant: frame bytes are unchanged

    assert server.addressed("/sim-room-main-2/leds")


def test_a_raising_fixture_render_does_not_block_the_others_frame(monkeypatch):
    """One fixture's session raising out of render_into must not stop the
    other fixture's frame from going out -- _render_room logs and skips the
    failing fixture per iteration, it does not abort the whole loop."""
    gs = _room_ready_game_server(
        bound={"main": "sim-room-main", "accent": "sim-room-accent"})
    sessions = _fake_sessions(monkeypatch)
    server = FakeServer()
    server.bind_dev("sim-room-main", "c-main")
    server.bind_dev("sim-room-accent", "c-accent")
    agent = DeviceLinkAgent(gs, server, clock=time.monotonic)

    def boom(universe):
        raise RuntimeError("session exploded")
    sessions["room_test_main"].render_into = boom

    agent._render_room()

    assert server.addressed("/sim-room-main/leds") == []
    assert server.addressed("/sim-room-accent/leds")


def test_a_room_cue_reaches_every_bound_fixtures_session(monkeypatch):
    """A ROOM-sentinel cue resolves to every bound fixture dev
    (control/engine.py's _resolve_devs), and each of those feeds THAT
    fixture's own session -- there is no shared session left to collapse
    onto."""
    gs = _room_ready_game_server(
        bound={"main": "sim-room-main", "accent": "sim-room-accent"})
    sessions = _fake_sessions(monkeypatch)
    DeviceLinkAgent(gs, FakeServer(), clock=time.monotonic)
    gs._dispatch_cues([(ROOM, 0xB0, 74, 7)], at=None)
    assert sessions["room_test_main"].fed == [(0xB0, 74, 7)]
    assert sessions["room_test_accent"].fed == [(0xB0, 74, 7)]


def test_an_unchanged_fixture_slice_is_not_resent_after_settling():
    """Each fixture's `last_frame` lives on its own _FixtureState now (Task
    6), so once each fixture's OWN session output is stable, neither
    fixture keeps resending on every tick -- there is no shared session or
    shared last-sent cache to collapse the comparison onto.

    TestBit's Room manifest targets "primary" (the whole concatenated
    surface) with one instrument, so there is no way to change only ONE
    fixture's pixels through its real declaration -- proving per-fixture
    selectivity that way is not available at this integration level. What
    IS provable, and is the same underlying last_frame mechanism: with
    no NEW cue and no elapsed time (no breath reaching the Room either --
    TestBit's Room role declares no cc:11 lane, unlike player), a second
    render produces byte-identical output to the first, and NEITHER
    fixture resends it -- which could only hold if each fixture's slice is
    compared against its OWN last-sent bytes rather than some shared or
    always-different state.

    Uses a fake, manually-advanced clock (same idiom as
    test_room_dev_cue_routes_to_its_fixture_session_not_normal_bridges
    above) so
    the settling loop's Smooth-driven params (hue/level glide) actually
    converge before the counts being compared are captured -- with the
    default wall clock, successive polls advance real time by
    microseconds, nowhere near enough to settle, and this assertion would
    be flaky by construction without it.

    The final "before" vs "after" comparison deliberately does NOT advance
    the clock further, unlike the settling loop above it. TestBit's Room
    declares rainbow (see bits/test_bit.py), which -- unlike aurora's
    settle-to-a-constant behavior -- keeps its hue scrolling forever from
    ctx.time even with no new cue, by design (that animation is the whole
    point of the instrument). So "render again after real time passes,
    expect no resend" is no longer a universally true property once the
    Room's instrument can be a perpetually-animating one; "render again at
    the SAME instant, expect no resend" still is, for any instrument,
    because RenderContext.time IS the injected clock's reading
    (luxaeterna's LightSession.render_into: t = now, since its O2-time
    slice; before that, t = now - self._start), so a
    frozen clock yields byte-identical output regardless of which
    instrument computed it. This isolates the property actually under
    test (each fixture's own last_frame comparison logic) from whichever
    instrument the Room happens to declare."""
    clk = _Clock()
    gs = _room_ready_game_server(
        bound={"main": "sim-room-main", "accent": "sim-room-accent"})
    server = FakeServer()
    server.bind_dev("sim-room-main", "c-main")
    server.bind_dev("sim-room-accent", "c-accent")
    agent = DeviceLinkAgent(gs, server, clock=clk)

    for _ in range(5):
        clk.advance(2.0)
        agent.poll()   # let hue/level glide converge

    def counts():
        main = len([m for d, m in server.sent if m["address"] == "/sim-room-main/leds"])
        accent = len([m for d, m in server.sent if m["address"] == "/sim-room-accent/leds"])
        return main, accent

    before = counts()
    agent.poll()   # same clock instant, no new cue: output must be identical
    after = counts()

    assert after == before   # neither fixture resent an unchanged frame


def test_setup_room_builds_the_sessions_even_with_nothing_bound_yet():
    """A late admin tap must not need a session rebuild -- every fixture is
    loaded from Room load regardless of binding state."""
    gs = _room_ready_game_server(bound={})
    agent = DeviceLinkAgent(gs, FakeServer(), clock=time.monotonic)

    assert set(agent._fixtures) == {"main", "accent"}
    assert agent._room_profile is not None


def test_an_explicit_room_profile_overrides_the_resolved_one():
    from control.room_profile import RoomBlock, RoomFixture, RoomProfile, RoomZone
    from tests.instrument_fixtures import GENERIC_SURFACE
    profile = RoomProfile(surface_id="custom", fixtures=(
        RoomFixture(name="only", blocks=(RoomBlock("only", 0, 24),),
                   zones=(RoomZone("all", 0, 24),),
                   instrument=GENERIC_SURFACE),))
    gs = _room_ready_game_server()
    agent = DeviceLinkAgent(gs, FakeServer(), room_profile=profile, clock=time.monotonic)

    assert set(agent._fixtures) == {"only"}
    assert agent._fixtures["only"].session.cap.pixel_count == 24


def test_no_room_configured_leaves_the_profile_unset():
    """A GameServer built the pre-Room way must keep working."""
    gs = GameServer({"TestBit": TestBit})
    agent = DeviceLinkAgent(gs, FakeServer(), clock=time.monotonic)
    assert agent._room_profile is None
    assert agent._fixtures == {}


def test_rewire_room_builds_the_sessions_after_a_no_room_boot():
    """harness/terrarium_boot.py's NO_ROOM boot constructs this agent
    BEFORE any Room exists: _setup_room() at __init__ time is a no-op then,
    same as test_no_room_configured_leaves_the_profile_unset above.
    rewire_room() is what a later Console `load_room` drives (via the
    harness's own Terrarium observer) -- re-running Room setup now that
    gs.room/gs.bit both actually exist, exactly as if boot() had always
    known about them."""
    gs = GameServer({"TestBit": TestBit})
    agent = DeviceLinkAgent(gs, FakeServer(), clock=time.monotonic)
    assert agent._fixtures == {}

    gs.room = Room(name="TEST", profile=TEST_PROFILE, node_id="ROOM_TEST_NODE")
    gs.room.bound["main"] = "sim-room-main"
    gs.load_bit("TestBit")

    agent.rewire_room()

    assert set(agent._fixtures) == {"main", "accent"}
    assert agent._room_profile is not None


def test_unwire_room_clears_a_previously_wired_session():
    """The NO_ROOM-entry counterpart: a Console `unload_room` must not
    leave a stale session/profile behind for the next NO_ROOM wait (or a
    subsequent, differently-shaped Room) to render against."""
    gs = _room_ready_game_server()
    agent = DeviceLinkAgent(gs, FakeServer(), clock=time.monotonic)
    assert agent._fixtures

    agent.unwire_room()

    assert agent._fixtures == {}
    assert agent._room_profile is None


def test_unwire_room_drops_queued_cues(monkeypatch):
    """Minor finding 5: unwire_room() must drop pending room/light cues the
    same way on_state_change's UNLOADING branch does. A same-type Room
    reloaded within a horizon must not receive a stale cue queued for the
    Room that just left -- unwire_room() clears the fixture sessions but,
    before this fix, left _room_cues/_light_cues standing."""
    gs, agent, _session = _agent_with_bound_room(monkeypatch)
    now = agent._clock()
    agent._on_light_cue("sim-room-main", 0xB0, 74, 40, when=now + 5.0)
    assert agent._room_cues.pending() == 1
    assert agent._light_cues.pending() == 1

    agent.unwire_room()

    assert agent._room_cues.pending() == 0
    assert agent._light_cues.pending() == 0
    assert agent._room_cues.due(now + 10.0) == []
    assert agent._light_cues.due(now + 10.0) == []


# --- Room frame relay to the Console: an optional, guarded, best-effort
# sink (see this task's brief and boundary rule 2). --------------------------

def test_room_frames_reach_the_sink():
    gs = _room_ready_game_server()
    seen = []
    agent = DeviceLinkAgent(
        gs, FakeServer(),
        on_room_frame=lambda name, frame: seen.append((name, frame)), clock=time.monotonic)

    for _ in range(3):
        agent.poll()

    assert seen, "no room frame reached the sink"
    # Keyed by fixture NAME, not by dev: the Console draws a strip per
    # fixture, bound or not.
    assert seen[0][0] == "main"
    assert len(seen[0][1]) == 240
    assert {name for name, _frame in seen} == {"main", "accent"}


def test_a_raising_room_frame_sink_does_not_stop_the_leds_going_out():
    """Boundary rule 2, and the same guard the other two transport sinks
    already carry: a failing console must not wedge the Room."""
    gs = _room_ready_game_server()
    server = FakeServer()
    server.bind_dev("sim-room-main", "c-room")

    def boom(name, frame):
        raise RuntimeError("console exploded")

    agent = DeviceLinkAgent(gs, server, on_room_frame=boom, clock=time.monotonic)

    for _ in range(3):
        agent.poll()

    assert [m for _, m in server.sent if m["address"] == "/sim-room-main/leds"]


def test_no_sink_is_the_default_and_changes_nothing():
    gs = _room_ready_game_server()
    server = FakeServer()
    server.bind_dev("sim-room-main", "c-room")
    agent = DeviceLinkAgent(gs, server, clock=time.monotonic)

    for _ in range(3):
        agent.poll()

    assert [m for _, m in server.sent if m["address"] == "/sim-room-main/leds"]


# --- UNLOADING drops pending timed cues: a trigger's cue script can
# schedule a step past its Bit's own completion, and the Room's bridge
# persists across a Bit lifecycle by design, so without this the Room keeps
# gliding after the drone has stopped and the Bit is gone. ------------------

def test_pending_script_cues_are_dropped_at_unloading(monkeypatch):
    """A step scheduled past its Bit's completion must not still feed the Room
    after UNLOADING. Player devices are already safe by accident, because
    _feed_light_now returns early once _finish_release has cleared the bridge,
    but a fixture's session persists across a Bit lifecycle by design, so the
    Room is the case that needs saying."""
    gs, agent, bridge = _agent_with_bound_room(monkeypatch)
    now = agent._clock()
    # Far enough out that the room queue holds it AND the light-session feed
    # is deferred too (feed_at = when - horizon is still in the future).
    agent._on_light_cue("sim-room-main", 0xB0, 74, 40, when=now + 5.0)
    assert agent._room_cues.pending() == 1
    assert agent._light_cues.pending() == 1

    agent.on_state_change(State.RUNNING, State.UNLOADING)

    assert agent._room_cues.pending() == 0
    assert agent._light_cues.pending() == 0


def test_unloading_still_stops_the_room_drone():
    """The queue clear must not displace what this branch already did.

    No manual on_grant call here: _room_ready_game_server() binds the Room
    before the agent is constructed, so DeviceLinkAgent._setup_room() already
    grants "sim-room-main" during __init__ (see devicelink/agent.py's
    self._room_audio.on_grant call). Granting it again would acquire a
    second voice and desync pool.acquired[0] from the one start_drone/
    stop_drone actually operate on."""
    gs = _room_ready_game_server()
    pool = FakePool()
    room_audio = AudioBridge(pool)
    agent = DeviceLinkAgent(gs, FakeServer(), room_audio=room_audio, clock=time.monotonic)
    agent.on_state_change(State.SETUP, State.RUNNING)
    agent.on_state_change(State.RUNNING, State.UNLOADING)
    voice = pool.acquired[0]
    assert voice.sent[-1][0] in ("note_off", "all_off")


def test_unloading_clears_queues_even_with_no_room_audio_injected():
    """The clear sits before the room-audio early return on purpose."""
    gs = _room_ready_game_server()
    agent = DeviceLinkAgent(gs, FakeServer(), clock=time.monotonic)
    agent._light_cues.push(agent._clock() + 5.0, ("ie1", 0xB0, 74, 1, 0.0),
                           now=agent._clock())
    agent.on_state_change(State.RUNNING, State.UNLOADING)
    assert agent._light_cues.pending() == 0


def _room_msgs(server, dev="ie1"):
    return [m for d, m in server.sent if d == dev and m["address"] == f"/{dev}/room"]


def test_hello_is_answered_with_an_idle_room_snapshot(rig):
    gs, server, agent = rig
    _hello(server, agent)
    rooms = _room_msgs(server)
    assert len(rooms) == 1
    blob = rooms[0]["args"][0]
    assert blob == {"state": "IDLE", "bit": None, "version": None, "nodes": []}


def test_load_bit_broadcasts_setup_with_tappable_nodes_only(rig):
    gs, server, agent = rig
    _hello(server, agent, client="c1", dev="ie1")
    _hello(server, agent, client="c2", dev="ie2")
    gs.load_bit("test_bit")
    for dev in ("ie1", "ie2"):
        blob = _room_msgs(server, dev)[-1]["args"][0]
        assert blob["state"] == "SETUP"
        assert blob["bit"] == "test_bit"
        assert blob["version"] == TestBit.version
        ids = [n["id"] for n in blob["nodes"]]
        assert ids == ["TEST_PLAYER_NODE", "TEST_JAM_NODE"]
        player, jam = blob["nodes"]
        assert player == {"id": "TEST_PLAYER_NODE", "roles": ["player"],
                          "scored": True, "count": 0,
                          "capacity": gs.bit.role_table.roles["player"].capacity}
        assert jam["scored"] is False
        assert jam["count"] == 0


def test_validation_broadcasts_updated_count(rig):
    # A validated reservation counts against the scored role (spec
    # 2026-10-01 section 3.4), so the broadcast follows the handshake.
    gs, server, agent = rig
    _hello(server, agent)
    gs.load_bit("test_bit")
    _handshake(server, agent, gs)
    blob = _room_msgs(server)[-1]["args"][0]
    player = next(n for n in blob["nodes"] if n["id"] == "TEST_PLAYER_NODE")
    assert player["count"] == 1


def test_run_broadcasts_running(rig):
    gs, server, agent = rig
    _hello(server, agent)
    gs.load_bit("test_bit")
    gs.run()
    assert _room_msgs(server)[-1]["args"][0]["state"] == "RUNNING"


def test_room_broadcast_skips_unbound_devices_without_raising(rig):
    gs, server, agent = rig
    _hello(server, agent)
    server.drop_dev("ie1")
    gs.load_bit("test_bit")   # must not raise; FakeServer.send is a no-op for unbound
    assert _room_msgs(server)[-1]["args"][0]["state"] == "IDLE"


# --- Stale-device reaping and drop_dev cleanup: DeviceLinkAgent.poll() now
# calls GameServer.reap_stale() every tick, and _handle() touches last_seen
# on every inbound message (not just hello), so a device that stays quiet
# past stale_timeout is reaped even though it never sends another /game/hello.
# See docs/superpowers/specs/2026-08-25-device-liveness-detection-design.md.

def test_handle_touches_last_seen_on_every_inbound_message():
    gs, server, agent, dev, clk = _agent_with_joined_device()
    clk.advance(3.0)
    server.deliver("c1", "/game/tilt", "sf", [dev, 10.0])
    agent.poll()
    assert gs.devices.get(dev).last_seen == clk.t


def test_poll_reaps_a_device_silent_past_stale_timeout():
    # gs shares clk with the agent -- see _agent_with_joined_device's
    # docstring for why an unsynced GameServer clock breaks reap_stale.
    clk = _Clock()
    gs = GameServer({"test_bit": TestBit}, clock=clk)
    server = FakeServer()
    agent = DeviceLinkAgent(gs, server, clock=clk, stale_timeout=10.0)
    gs.load_bit("test_bit")
    _hello(server, agent, client="c1", dev="ie1")
    _join(server, agent, gs)
    assert "ie1" in agent.bridges

    clk.advance(11.0)
    agent.poll()   # no inbound traffic this tick -- ie1 has gone silent

    assert gs.devices.known("ie1") is False
    counts = dict((n, c) for n, c, _ in gs.registration.counts())
    assert counts["player"] == 0
    # Reaped through the SAME graceful path a normal release takes
    # (GameServer.reap_stale fires the on_release sink, exactly like
    # _unload does), not some separate hard-drop code path: the closing
    # fade started _and_ finished, sending /ie1/release and forgetting the
    # transport's connection mapping. It resolves within this one poll()
    # rather than staying mid-fade (contrast test_finish_release_calls_
    # drop_dev's fine-grained clock schedule) because the single 11s clock
    # jump is itself the render's dt on the next frame -- far past the
    # ~0.6s sys:closing signature's own duration -- so the same call that
    # starts CLOSING also renders it to completion (see
    # luxaeterna's synth/director.py StatusDirector.frame()).
    assert "ie1" not in agent._closing
    assert "ie1" not in agent.bridges
    assert server.addressed("/ie1/release")
    assert "ie1" not in server._devs


def test_a_fresh_heartbeat_prevents_reaping():
    # gs shares clk with the agent -- see _agent_with_joined_device's
    # docstring for why an unsynced GameServer clock breaks reap_stale.
    clk = _Clock()
    gs = GameServer({"test_bit": TestBit}, clock=clk)
    server = FakeServer()
    agent = DeviceLinkAgent(gs, server, clock=clk, stale_timeout=10.0)
    gs.load_bit("test_bit")
    _hello(server, agent, client="c1", dev="ie1")
    _join(server, agent, gs)

    clk.advance(8.0)
    server.deliver("c1", "/game/hello", "sss", ["ie1", "sim", "1"])
    agent.poll()   # heartbeat lands before the 10s timeout

    clk.advance(8.0)   # 16s since join, but only 8s since the heartbeat
    agent.poll()

    assert gs.devices.known("ie1") is True
    assert "ie1" in agent.bridges


def test_finish_release_calls_drop_dev():
    gs, server, agent, dev, clk = _agent_with_joined_device()
    assert dev in server._devs
    gs.abort()          # -> _unload -> on_release -> fade -> _finish_release
    # drive the closing fade to completion
    for _ in range(250):
        agent.poll()
        clk.advance(1.0 / 44.0)
    assert dev not in server._devs


def test_a_hello_mid_fade_survives_finish_release():
    """Final-review Finding 2 regression. A device that reconnects
    (hello-only, no rejoin -- exactly how the Room simulator's heartbeat
    resend behaves) while a PRIOR release's closing fade is still in
    flight must not have that FRESH connection severed once the STALE
    fade finishes. _on_hello rebinds server._devs[dev] to the new client
    but never touches self._closing (unlike _on_grant, which already pops
    self._closing on a rejoin); left unguarded, _finish_release's
    unconditional drop_dev(dev) would drop the connection that just
    proved dev is alive, not the stale one."""
    gs, server, agent, dev, clk = _agent_with_joined_device()
    old_client = server._devs[dev]
    gs.abort()   # -> _unload -> on_release -> fade starts, self._closing[dev] = 0

    # A fresh connection re-hellos mid-fade -- never rejoins. Queued here,
    # BEFORE the fade is driven at all: in this fixture the very next
    # poll() is what both delivers this hello AND can finish the stale
    # fade in the same call, which is exactly the race Finding 2 describes
    # -- so the assertion below must hold no matter how many poll()s it
    # actually takes.
    new_client = "c2"
    assert new_client != old_client
    server.arrive(new_client)
    server.deliver(new_client, "/game/hello", "sss", [dev, "sim", "1"])

    # Drive the closing fade to completion -- same bounded tick-by-tick
    # pattern as test_finish_release_calls_drop_dev above.
    for _ in range(250):
        agent.poll()
        clk.advance(1.0 / 44.0)

    # The fade itself still finished and cleaned up the OLD session state.
    assert dev not in agent.bridges
    assert dev not in agent._closing
    # But the FRESH connection must survive _finish_release's drop_dev.
    assert dev in server._devs
    assert server._devs[dev] == new_client


def test_on_release_with_no_bridge_calls_drop_dev(monkeypatch):
    """Mirrors test_failing_on_grant_sends_error_not_role... -- a device
    whose on_grant failed never got a bridge, so _on_release takes the
    early-return branch, not the fade. That branch must still forget the
    transport's connection mapping."""
    gs = GameServer({"test_bit": TestBit})
    server = FakeServer()
    agent = DeviceLinkAgent(gs, server, clock=time.monotonic)
    gs.load_bit("test_bit")
    _hello(server, agent, client="c1", dev="ie1")
    assert "ie1" in server._devs

    # A grant with no bridge ever created, exactly what devicelink/
    # agent.py's _on_grant does on a failing on_grant: the engine-level
    # assignment exists, but self.bridges never got an entry.
    class ExplodingBridge:
        def __init__(self, capability=None, clock=None):
            pass

        def on_grant(self, result):
            raise RuntimeError("boom")

    monkeypatch.setattr("devicelink.agent.DeviceBridge", ExplodingBridge)
    _join(server, agent, gs)
    assert "ie1" in gs.registration.assignments
    assert "ie1" not in agent.bridges
    # A canvas url can land for this dev before its release ever runs (the
    # protocol makes no ordering guarantee here); the no-bridge branch must
    # clear it just like _finish_release does for the faded path, or it
    # leaks in agent._canvas_urls forever.
    server.deliver("c1", "/game/canvas", "ss", ["ie1", "http://h:1/"])
    agent.poll()
    assert agent.canvas_urls() == {"ie1": "http://h:1/"}

    agent._on_release("ie1")

    assert "ie1" not in server._devs
    assert agent.canvas_urls() == {}


# --- solid-override rendering, expiry, and mute suppression ----------------
# See docs/superpowers/specs/2026-08-26-trigger-cards-and-surface-triggers-
# design.md section 2. These exercise the two send seams (_render_frames,
# _render_room) plus mute suppression at the transport boundary; PlayCue
# suppression itself is already engine-side (control/engine.py's data()).

def _last_leds_payload(server, dev):
    frames = [m for d, m in server.sent
              if d == dev and m["address"] == f"/{dev}/leds"]
    assert frames, f"no /{dev}/leds frame was sent"
    return frames[-1]["args"][0]


def test_solid_override_replaces_outgoing_frame():
    gs, server, agent, dev, clk = _agent_with_joined_device()
    agent._on_solid_cue(dev, (0, 0, 0, 255), 0.9, 5.0, when=clk())
    agent.poll()
    frame = _last_leds_payload(server, dev)
    assert set(frame[3::4]) == {round(255 * 0.9)}


def test_solid_override_expires_back_to_session():
    gs, server, agent, dev, clk = _agent_with_joined_device()
    agent._on_solid_cue(dev, (0, 0, 0, 255), 0.9, 0.5, when=clk())
    agent.poll()
    assert set(_last_leds_payload(server, dev)[3::4]) == {round(255 * 0.9)}
    clk.advance(1.0)
    agent.poll()
    assert set(_last_leds_payload(server, dev)) != {round(255 * 0.9)}


def test_mute_blackout_is_latched_and_suppresses_cues():
    gs, server, agent, dev, clk = _agent_with_joined_device()
    agent._on_mute_change(dev, True)
    agent._on_light_cue(dev, 0xB0, 74, 127)     # must be dropped, not raise
    clk.advance(10.0)
    agent.poll()
    assert set(_last_leds_payload(server, dev)) == {0}


def test_unmute_restores_session_rendering():
    gs, server, agent, dev, clk = _agent_with_joined_device()
    clk.advance(1.0)   # off t=0, or the breath's own value is 0 too
    agent._on_mute_change(dev, True)
    agent.poll()
    assert set(_last_leds_payload(server, dev)) == {0}
    agent._on_mute_change(dev, False)
    clk.advance(1.0)   # let the resumed breath actually move the frame
    agent.poll()
    assert set(_last_leds_payload(server, dev)) != {0}


def test_mute_purges_a_pending_timed_cue_so_unmute_does_not_replay_it():
    """A cue queued before the Stop that muted this surface must not still
    drain into its LightSession under the blackout override -- otherwise
    un-mute reveals stale mid-script state instead of the session's own
    idle/breath frame. See docs/superpowers/specs/
    2026-08-26-trigger-cards-and-surface-triggers-design.md section 4."""
    gs, server, agent, dev, clk = _agent_with_joined_device()
    seen = []
    agent.bridges[dev].session.feed_midi = lambda s, a, b: seen.append((s, a, b))

    # Beyond the horizon, so it lands on _light_cues rather than feeding now.
    agent._on_light_cue(dev, 0xB0, 74, 99, when=clk() + agent._horizon + 5.0)
    assert agent._light_cues.pending() == 1

    agent._on_mute_change(dev, True)
    assert agent._light_cues.pending() == 0

    clk.advance(agent._horizon + 5.0)
    agent.poll()
    agent._on_mute_change(dev, False)

    assert (0xB0, 74, 99) not in seen


def test_room_solid_cue_paints_every_bound_fixture(two_fixture_agent):
    """A ROOM-addressed SolidCue resolves to EVERY bound fixture dev, and
    each fixture's own override paints its own full-width frame."""
    agent, _audio, main, accent = two_fixture_agent
    gs = agent.game_server
    gs._dispatch_cues([SolidCue(ROOM, (255, 0, 0), 1.0, 5.0)], at=1.0)
    agent._render_room()
    frames = {dev: bytes(msg["args"][0]) for dev, msg in agent.transport.sent}
    # Every /leds blob is R, G, B: red is R=255.
    assert frames[main] == bytes([255, 0, 0]) * 60
    assert frames[accent] == bytes([255, 0, 0]) * 30


def test_unwire_room_drops_a_muted_fixtures_latched_override(two_fixture_agent):
    """A mute latches an override with NO expiry, so nothing lapses it on
    its own. Once unwire_room has dropped the fixtures (with gs.room already
    None, so the dev no longer resolves to any fixture), that entry must be
    gone: _render_frames' override-only pass would otherwise hand a Room
    fixture a 36-channel PLAYER frame over its 180-channel strip."""
    agent, _audio, main, _accent = two_fixture_agent
    gs = agent.game_server
    # Fixture simulators hello like any other device, which is what puts
    # them in range of the override-only pass at all.
    gs.hello(main, "sim", "1", None)
    agent.poll()
    agent._on_mute_change(main, True)
    assert agent._overrides[fixture_dev("main")] == ((0, 0, 0), 0.0, None)

    gs.room = None
    agent.unwire_room()
    agent.transport.sent.clear()
    agent.poll()

    assert fixture_dev("main") not in agent._overrides
    assert main not in agent._override_only
    assert not [m for dev, m in agent.transport.sent
                if dev == main and m["address"] == f"/{main}/leds"]


def test_override_expiry_clears_only_that_fixtures_last_frame():
    """_tick_overrides is per fixture: expiry must force a resend of only
    the fixture whose override expired, not fan out and clear every other
    bound fixture's cached frame too. Exercised directly against
    _tick_overrides/_invalidate_frame rather than through a full render,
    since the Room's own idle animation can legitimately change a fixture's
    frame between polls -- that would confound a send-count assertion taken
    across real time with the cache-clearing behavior this test is actually
    about."""
    gs = _room_ready_game_server(
        bound={"main": "sim-room-main", "accent": "sim-room-accent"})
    agent = DeviceLinkAgent(gs, FakeServer(), clock=time.monotonic)

    agent._fixtures["main"].last_frame = b"\x01"
    agent._fixtures["accent"].last_frame = b"\x02"
    agent._overrides[fixture_dev("main")] = ((0, 0, 0), 0.0, agent._clock() - 1.0)

    agent._tick_overrides()

    assert agent._fixtures["main"].last_frame is None
    assert agent._fixtures["accent"].last_frame == b"\x02"


def test_agent_requires_a_clock():
    """No default clock. The 2026-08-13 live run went dark because Control
    stamped frames on time.monotonic while the device ticked on O2 time;
    the only structural fix is that nobody can construct an agent without
    saying which clock it reads."""
    gs = GameServer({"TestBit": TestBit})
    with pytest.raises(TypeError):
        DeviceLinkAgent(gs, FakeServer())


def test_hello_protoversion_reaches_the_transport_binding(rig):
    """The transport picks the wire flavor from what hello announced
    (devicelink/o2_transport.py wire_flavor); the agent is the only thing
    that sees the hello, so it must pass the token along at bind time."""
    gs, server, agent = rig
    server.arrive("c1")
    server.deliver("c1", "/game/hello", "ssss",
                   ["ie-abc123", "flutter-sim", "o2ws/1", "tuneshroom"])
    agent.poll()
    assert server.protoversions["ie-abc123"] == "o2ws/1"


def test_hello_without_a_protoversion_binds_with_an_empty_one(rig):
    """Nothing announced means nothing recorded, which the transport reads
    back as the blob flavor -- see bind_dev on why an empty token never
    overwrites a recorded one."""
    gs, server, agent = rig
    server.arrive("c1")
    server.deliver("c1", "/game/hello", "s", ["ie1"])
    agent.poll()
    assert server.protoversions.get("ie1", "") == ""


def test_a_handshake_after_hello_keeps_the_browsers_wire_flavor(rig):
    """_on_handshake re-binds the same dev with no protoversion, and the
    role blob goes out at start. If that re-bind cleared the flavor the
    browser announced at hello, its role would be sent as a blob it cannot
    read."""
    gs, server, agent = rig
    gs.load_bit("test_bit")
    server.arrive("c1")
    server.deliver("c1", "/game/hello", "ssss",
                   ["ie-abc123", "flutter-sim", "o2ws/1", "tuneshroom"])
    agent.poll()
    _join(server, agent, gs, dev="ie-abc123")
    assert server.addressed("/ie-abc123/role")
    assert server.protoversions["ie-abc123"] == "o2ws/1"


# --- routing by fixture name (spec 2026-09-23 section 4.2) -----------------

def test_an_unbound_fixture_receives_a_room_cue_by_name(monkeypatch):
    gs = _room_ready_game_server(bound={})
    sessions = _fake_sessions(monkeypatch)
    DeviceLinkAgent(gs, FakeServer(), clock=lambda: 100.0)
    gs._dispatch_cues([(ROOM, 0xB0, 74, 99)], at=100.0)
    assert sessions["room_test_main"].fed[-1] == (0xB0, 74, 99)
    assert sessions["room_test_accent"].fed[-1] == (0xB0, 74, 99)


def test_a_solid_cue_paints_an_unbound_fixture(monkeypatch):
    gs = _room_ready_game_server(bound={})
    _fake_sessions(monkeypatch)
    frames = {}
    agent = DeviceLinkAgent(gs, FakeServer(), clock=lambda: 100.0,
                            on_room_frame=lambda n, f: frames.__setitem__(n, f))
    gs._dispatch_cues([SolidCue(fixture_dev("main"), (255, 0, 0), 1.0, 5.0)],
                      at=100.0)
    agent._render_room()
    assert frames["main"] == bytes([255, 0, 0, 0]) * 60     # RGBW red


def test_a_bound_devs_mute_is_keyed_by_its_fixture(monkeypatch):
    gs = _room_ready_game_server(bound={"main": "sim-room-main"})
    _fake_sessions(monkeypatch)
    agent = DeviceLinkAgent(gs, FakeServer(), clock=lambda: 100.0)
    agent._on_mute_change("sim-room-main", True)
    assert agent._overrides[fixture_dev("main")] == ((0, 0, 0), 0.0, None)
    assert "sim-room-main" not in agent._overrides
    assert fixture_dev("main") in agent._muted


def test_a_mute_latched_while_unbound_still_blacks_the_fixture_after_a_bind(monkeypatch):
    gs = _room_ready_game_server(bound={})
    _fake_sessions(monkeypatch)
    server = FakeServer()
    agent = DeviceLinkAgent(gs, server, clock=lambda: 100.0)
    agent._on_mute_change(fixture_dev("main"), True)
    gs.room.bound["main"] = "sim-room-main"
    server.bind_dev("sim-room-main", "c")
    agent._render_room()
    (frame,) = [m["args"][0] for d, m in server.sent if d == "sim-room-main"]
    assert bytes(frame) == bytes(180)


def test_a_play_cue_for_an_unbound_fixture_is_dropped_and_warned_once(monkeypatch, caplog):
    gs = _room_ready_game_server(bound={})
    _fake_sessions(monkeypatch)
    server = FakeServer()
    agent = DeviceLinkAgent(gs, server, clock=lambda: 100.0)
    caplog.clear()
    with caplog.at_level("WARNING"):
        agent._on_play_cue(fixture_dev("main"), "click", "")
        agent._on_play_cue(fixture_dev("main"), "click", "")
    assert server.sent == []
    assert sum("main" in r.message for r in caplog.records) == 1


def test_a_fixture_token_override_never_reaches_the_player_pass(monkeypatch):
    gs = _room_ready_game_server(bound={})
    _fake_sessions(monkeypatch)
    server = FakeServer()
    agent = DeviceLinkAgent(gs, server, clock=lambda: 100.0)
    agent._on_solid_cue(fixture_dev("main"), (0, 0, 255), 1.0, 5.0, 100.0)
    agent.poll()
    assert not [m for _d, m in server.sent if m["address"].startswith("/@")]


def test_accept_flash_reaches_an_unbound_fixture(monkeypatch):
    gs = _room_ready_game_server(bound={})
    _fake_sessions(monkeypatch)
    agent = DeviceLinkAgent(gs, FakeServer(), clock=lambda: 100.0)
    agent._flash_fixtures_now((0, 255, 0), 1)
    agent._drain_light_cues()
    assert agent._overrides[fixture_dev("main")][0] == (0, 255, 0)
    assert agent._overrides[fixture_dev("accent")][0] == (0, 255, 0)


# --- mute-key canonicalization across a bind/rebind (fix round 1, spec ----
# --- 2026-09-23 section 8.3) ------------------------------------------------

def test_a_mute_latched_while_unbound_lifts_after_a_bind_and_clear(monkeypatch):
    """Scenario A: a MuteCue against an unbound fixture's own token stores
    that token in GameServer.muted (GameServer._mute_key). Binding a device
    afterwards must not orphan the latch under a dev spelling nothing looks
    up again: _clear_mutes still has to find and lift it, and the agent's
    own override must go with it."""
    gs = _room_ready_game_server(bound={})
    _fake_sessions(monkeypatch)
    agent = DeviceLinkAgent(gs, FakeServer(), clock=lambda: 100.0)
    gs._dispatch_cues([MuteCue(fixture_dev("main"))], at=100.0)
    assert fixture_dev("main") in agent._muted

    gs.room.bound["main"] = "sim-room-main"
    gs._clear_mutes(["sim-room-main"])

    assert fixture_dev("main") not in agent._muted
    assert fixture_dev("main") not in agent._overrides
    assert not gs.is_muted("sim-room-main")


def test_a_mute_latched_while_bound_lifts_after_a_rebind(monkeypatch):
    """Scenario B: a MuteCue against a bound dev is stored under its
    fixture's token (not the bound dev). Rebinding to a different dev and
    then clearing via GameServer.muted's own current contents must still
    find and lift it -- a rebind must not leave a mute latched forever
    under a token no future bind ever reintroduces."""
    gs = _room_ready_game_server(bound={"main": "sim-room-A"})
    _fake_sessions(monkeypatch)
    agent = DeviceLinkAgent(gs, FakeServer(), clock=lambda: 100.0)
    gs._dispatch_cues([MuteCue("sim-room-A")], at=100.0)
    assert fixture_dev("main") in agent._muted

    gs.room.bound["main"] = "sim-room-B"
    gs._clear_mutes(list(gs.muted))

    assert fixture_dev("main") not in agent._muted


def test_a_mute_latched_as_a_player_survives_a_bind_then_unload(monkeypatch):
    """Regression (final review), companion to control/engine.py's
    test_clear_mutes_finds_raw_dev_after_it_binds_to_a_fixture: a dev muted
    while it was still a raw, unbound player -- not yet a fixture token --
    then bound to a fixture, then released by a Bit unload
    (GameServer._clear_mutes(list(gs.muted)), what _unload calls), must
    actually come free on both sides once it unbinds again: engine-side
    (GameServer.is_muted) and agent-side (_muted/_overrides), under EITHER
    spelling -- the raw dev or the fixture's own @fixture: token."""
    gs = _room_ready_game_server(bound={})
    _fake_sessions(monkeypatch)
    agent = DeviceLinkAgent(gs, FakeServer(), clock=lambda: 100.0)

    gs._dispatch_cues([MuteCue("sim-room-main")], at=100.0)
    assert "sim-room-main" in gs.muted

    gs.room.bound["main"] = "sim-room-main"
    gs._clear_mutes(list(gs.muted))
    gs.room.bound.pop("main")

    assert not gs.is_muted("sim-room-main")
    assert "sim-room-main" not in agent._muted
    assert fixture_dev("main") not in agent._muted
    assert "sim-room-main" not in agent._overrides
    assert fixture_dev("main") not in agent._overrides


# --- a player's mute carries over on bind (spec 2026-09-25 -----------------
# --- mute-key-bind-migration) -----------------------------------------------

def _player_then_room(monkeypatch, *, mute_as_player):
    """ie1 holds TEST_PLAYER_NODE's role from start (so it holds a player
    bridge), is optionally muted as that player, then handshakes in
    through the REAL path as the armed `main` fixture (GameServer.handshake
    -> _bind_room; a Room node binds in any state, spec 2026-10-01 section
    3.4). The ROOM grant drops the player bridge (spec 2026-09-25
    lobby-flash-mute-and-room-bridge section 3.2), so ie1 gets only the
    fixture's frames."""
    _fake_sessions(monkeypatch)
    clk = _Clock()
    binding = RoomBindingRegistry(clock=clk)
    gs = GameServer({"TestBit": TestBit}, room_binding=binding, clock=clk)
    gs.room = Room(name="TEST", profile=TEST_PROFILE, node_id="ROOM_TEST_NODE")
    server = FakeServer()
    agent = DeviceLinkAgent(gs, server, clock=clk)
    gs.load_bit("TestBit")
    _hello(server, agent, client="c1", dev="ie1")
    _join(server, agent, gs)
    assert "ie1" in agent.bridges
    if mute_as_player:
        gs._dispatch_cues([MuteCue("ie1")], at=clk())
        assert gs.muted == {"ie1"} and agent._muted == {"ie1"}
    binding.arm("TEST", "main", window_seconds=10.0)
    _handshake(server, agent, gs, node="ROOM_TEST_NODE")
    assert gs.room.bound["main"] == "ie1"
    assert "ie1" not in agent.bridges
    return gs, agent, clk, server


def _player_bound_directly(monkeypatch):
    """ie1 holds TEST_PLAYER_NODE's role from start, then `main` is bound to it by writing
    room.bound directly (the fast-path shape, no ROOM join), so ie1 still
    holds its player bridge. Covers the _fixture_key mute reads in
    _feed_breath and _render_frames for any bridge-holding bound dev."""
    _fake_sessions(monkeypatch)
    clk = _Clock()
    gs = GameServer({"TestBit": TestBit}, clock=clk)
    gs.room = Room(name="TEST", profile=TEST_PROFILE, node_id="ROOM_TEST_NODE")
    server = FakeServer()
    agent = DeviceLinkAgent(gs, server, clock=clk)
    gs.load_bit("TestBit")
    _hello(server, agent, client="c1", dev="ie1")
    _join(server, agent, gs)
    gs.room.bound["main"] = "ie1"
    assert "ie1" in agent.bridges
    return gs, agent, clk, server


def _breaths_after_advance(agent, clk, dev="ie1"):
    """Advance past the ~47 ms breath quantization step and poll once;
    return the cc:11 feeds `dev`'s bridge session received."""
    seen = []
    agent.bridges[dev].session.feed_midi = lambda s, a, b: seen.append((s, a, b))
    clk.advance(1.0)
    agent.poll()
    return [m for m in seen if m[0] == 0xB0 and m[1] == BREATH_CC]


def test_a_player_mute_carries_over_to_the_fixture_on_both_sides(monkeypatch):
    """The defect: muted as a player, then bound. Engine and agent must
    both hold ONLY the fixture token -- the Console (is_muted) and the
    device (blackout) agree the fixture is muted."""
    gs, agent, clk, server = _player_then_room(monkeypatch, mute_as_player=True)

    assert gs.muted == {fixture_dev("main")}
    assert gs.is_muted(fixture_dev("main"))
    assert agent._muted == {fixture_dev("main")}
    assert agent._overrides[fixture_dev("main")] == ((0, 0, 0), 0.0, None)
    assert "ie1" not in agent._overrides
    assert "ie1" not in agent.bridges


def test_a_carried_over_mute_lifts(monkeypatch):
    gs, agent, clk, server = _player_then_room(monkeypatch, mute_as_player=True)

    gs._clear_mutes(["ie1"])

    assert gs.muted == set()
    assert agent._muted == set()
    assert fixture_dev("main") not in agent._overrides


def test_a_muted_fixtures_bound_device_is_not_fed_breath(monkeypatch):
    """_feed_breath reads the mute by _fixture_key: a bridge-holding dev
    bound to a muted fixture is not breathed."""
    gs, agent, clk, server = _player_bound_directly(monkeypatch)
    assert _breaths_after_advance(agent, clk)      # breathing before the mute

    gs._dispatch_cues([MuteCue(fixture_dev("main"))], at=clk())

    assert agent._muted == {fixture_dev("main")}
    assert _breaths_after_advance(agent, clk) == []


def test_an_unmuted_bound_device_still_breathes(monkeypatch):
    """Guard against over-suppression from reading the mute by
    _fixture_key: nothing muted, the bound device keeps breathing."""
    gs, agent, clk, server = _player_bound_directly(monkeypatch)
    assert agent._muted == set()
    assert _breaths_after_advance(agent, clk)


def _player_frames_sent(server, dev="ie1"):
    """Every 36-channel (player-shaped) /<dev>/leds frame sent so far, as
    bytes. A fixture frame is longer than _DEVICE_CHANNELS, so this filters
    out any render that goes through the fixture-shaped path."""
    return [bytes(m["args"][0]) for d, m in server.sent
            if d == dev and m["address"] == f"/{dev}/leds"
            and len(m["args"][0]) == _DEVICE_BLOB]


def test_a_fixture_muted_by_its_own_token_blacks_its_bound_players_bridge(monkeypatch):
    """_render_frames reads the override by _fixture_key: a bridge-holding
    dev bound to a muted fixture gets black 36-channel frames."""
    gs, agent, clk, server = _player_bound_directly(monkeypatch)
    gs._dispatch_cues([MuteCue(fixture_dev("main"))], at=clk())
    # Isolate from the lobby's own scored-join ceremony.
    agent._lobby = None
    server.sent.clear()
    for _ in range(5):
        clk.advance(0.2)
        # Force a resend each tick: the override paints the same colour
        # every time, so without this the render would dedupe against its
        # own last frame and prove nothing either way.
        agent._last_frames.pop("ie1", None)
        agent.poll()
    frames = _player_frames_sent(server)
    assert frames, "no 36-channel /ie1/leds frame was sent after the bind"
    assert all(f == bytes(_DEVICE_BLOB) for f in frames)


@pytest.mark.parametrize("mute_as_player", [False, True])
def test_a_room_join_leaves_one_led_stream(monkeypatch, mute_as_player):
    """The double-stream defect: the stale player bridge kept sending
    36-channel frames to /ie1/leds beside the fixture's own frames."""
    gs, agent, clk, server = _player_then_room(monkeypatch,
                                               mute_as_player=mute_as_player)
    # The bind itself (inside _player_then_room) is a rebind for the
    # fixture, so it already forced one fixture frame out to /ie1/leds --
    # capture that before clearing. When muted, that frame's the last one:
    # _render_room dedupes against st.last_frame, and a latched blackout
    # never changes, so nothing more is sent for the rest of this test.
    # That is correct (not the defect under test), so the "still reaches
    # ie1" check below counts either that bind-time frame or a later one,
    # while player-frame absence is still checked only from here on.
    bound_fixture_frame_seen = any(
        d == "ie1" and m["address"] == "/ie1/leds"
        and len(m["args"][0]) != _DEVICE_BLOB
        for d, m in server.sent)
    server.sent.clear()
    for _ in range(int(2.0 / (1 / 44))):
        clk.advance(1 / 44)
        agent.poll()
    assert _player_frames_sent(server) == []
    assert bound_fixture_frame_seen or [
        m for d, m in server.sent
        if d == "ie1" and m["address"] == "/ie1/leds"], \
        "the fixture's own frames must still reach ie1"


def test_a_room_join_after_a_player_join_sends_no_error_and_no_role(monkeypatch):
    _fake_sessions(monkeypatch)
    clk = _Clock()
    binding = RoomBindingRegistry(clock=clk)
    gs = GameServer({"TestBit": TestBit}, room_binding=binding, clock=clk)
    gs.room = Room(name="TEST", profile=TEST_PROFILE, node_id="ROOM_TEST_NODE")
    server = FakeServer()
    agent = DeviceLinkAgent(gs, server, clock=clk)
    gs.load_bit("TestBit")
    _hello(server, agent, client="c1", dev="ie1")
    _join(server, agent, gs)
    roles_before = len(server.addressed("/ie1/role"))
    assert roles_before == 1
    binding.arm("TEST", "main", window_seconds=10.0)

    _handshake(server, agent, gs, node="ROOM_TEST_NODE")

    assert gs.room.bound["main"] == "ie1"
    assert server.addressed("/ie1/error") == []
    assert len(server.addressed("/ie1/role")) == roles_before
    assert "ie1" not in agent.bridges
    assert "ie1" not in agent._universes


def test_a_never_a_player_room_join_sends_no_error(monkeypatch, caplog):
    _fake_sessions(monkeypatch)
    clk = _Clock()
    binding = RoomBindingRegistry(clock=clk)
    gs = GameServer({"TestBit": TestBit}, room_binding=binding, clock=clk)
    gs.room = Room(name="TEST", profile=TEST_PROFILE, node_id="ROOM_TEST_NODE")
    server = FakeServer()
    agent = DeviceLinkAgent(gs, server, clock=clk)
    gs.load_bit("TestBit")
    _hello(server, agent, client="c2", dev="ie2")
    binding.arm("TEST", "main", window_seconds=10.0)

    _handshake(server, agent, gs, client="c2", dev="ie2", node="ROOM_TEST_NODE")

    assert gs.room.bound["main"] == "ie2"
    assert server.addressed("/ie2/error") == []
    assert server.addressed("/ie2/role") == []
    assert "ie2" not in agent.bridges
    assert not any("building the LightSession" in r.message
                   for r in caplog.records)


def test_unwire_room_drops_every_fixtures_muted_token(monkeypatch):
    """Belt and braces alongside GameServer's own canonicalization: even if
    a mute somehow survived under a fixture token, unwire_room must not let
    it haunt the next Room that declares a same-named fixture."""
    gs = _room_ready_game_server(bound={})
    _fake_sessions(monkeypatch)
    agent = DeviceLinkAgent(gs, FakeServer(), clock=lambda: 100.0)
    agent._on_mute_change(fixture_dev("main"), True)
    assert fixture_dev("main") in agent._muted

    gs.room = None
    agent.unwire_room()

    assert fixture_dev("main") not in agent._muted


def test_an_rgbw_solid_override_leaves_white_dark(monkeypatch):
    gs = _demo_room_ready_game_server(bound={})
    _fake_sessions(monkeypatch)
    frames = {}
    agent = DeviceLinkAgent(gs, FakeServer(), clock=lambda: 100.0,
                            on_room_frame=lambda n, f: frames.__setitem__(n, f))
    agent._on_solid_cue(fixture_dev("array"), (255, 0, 0), 1.0, 5.0, 100.0)
    agent._render_room()
    assert frames["array"] == bytes([255, 0, 0, 0]) * 864


# --- a muted surface ignores every SolidCue (spec 2026-09-25 ------------------
# --- lobby-flash-mute-and-room-bridge section 3.1) ----------------------------

_BLACKOUT = ((0, 0, 0), 0.0, None)


def test_a_solid_cue_on_a_muted_fixture_keeps_the_blackout(monkeypatch):
    """The core defect: a short SolidCue used to overwrite the latched
    blackout, then expire, leaving the fixture lit while still muted."""
    gs = _room_ready_game_server()
    _fake_sessions(monkeypatch)
    clk = _Clock(100.0)
    agent = DeviceLinkAgent(gs, FakeServer(), clock=clk)
    gs._dispatch_cues([MuteCue(fixture_dev("main"))], at=clk())
    assert agent._overrides[fixture_dev("main")] == _BLACKOUT

    agent._on_solid_cue("sim-room-main", (0, 255, 0), 1.0, 0.25, clk())
    assert agent._overrides[fixture_dev("main")] == _BLACKOUT
    clk.advance(1.0)
    agent.poll()
    assert agent._overrides[fixture_dev("main")] == _BLACKOUT
    assert fixture_dev("main") in agent._muted


def test_the_lobby_set_override_sink_respects_a_fixture_mute(monkeypatch):
    gs = _room_ready_game_server()
    _fake_sessions(monkeypatch)
    clk = _Clock(100.0)
    frames = {}
    agent = DeviceLinkAgent(gs, FakeServer(), clock=clk,
                            on_room_frame=lambda n, f: frames.__setitem__(n, f))
    gs._dispatch_cues([MuteCue(fixture_dev("main"))], at=clk())

    agent._lobby_sinks().set_override("sim-room-main", (0, 255, 0), 1.0, 0.25)

    assert agent._overrides[fixture_dev("main")] == _BLACKOUT
    agent._render_room()
    assert frames["main"] == bytes(len(frames["main"]))


def test_the_flash_sentinel_respects_a_fixture_mute(monkeypatch):
    gs = _room_ready_game_server(bound={})
    _fake_sessions(monkeypatch)
    agent = DeviceLinkAgent(gs, FakeServer(), clock=lambda: 100.0)
    gs._dispatch_cues([MuteCue(fixture_dev("main"))], at=100.0)

    agent._flash_fixtures_now((0, 255, 0), 1)
    agent._drain_light_cues()

    assert agent._overrides[fixture_dev("main")] == _BLACKOUT
    assert agent._overrides[fixture_dev("accent")][0] == (0, 255, 0)


def test_a_bit_solid_cue_is_dropped_for_a_muted_fixture(monkeypatch):
    gs = _room_ready_game_server()
    _fake_sessions(monkeypatch)
    agent = DeviceLinkAgent(gs, FakeServer(), clock=lambda: 100.0)
    gs._dispatch_cues([MuteCue(fixture_dev("main"))], at=100.0)

    gs._dispatch_cues([SolidCue(fixture_dev("main"), (255, 0, 0), 1.0, 0.5)],
                      at=100.0)

    assert agent._overrides[fixture_dev("main")] == _BLACKOUT


def test_a_bit_solid_cue_is_dropped_for_a_muted_player():
    gs, server, agent, dev, clk = _agent_with_joined_device()
    gs._dispatch_cues([MuteCue(dev)], at=clk())

    gs._dispatch_cues([SolidCue(dev, (255, 0, 0), 1.0, 0.5)], at=clk())
    clk.advance(1.0)
    agent.poll()

    assert agent._overrides[dev] == _BLACKOUT
    assert set(_last_leds_payload(server, dev)) == {0}


def test_a_non_mute_fire_still_unlatches_and_applies_its_solid(monkeypatch):
    """The guard must not block the one sanctioned un-latch: the engine
    clears the mute before it dispatches the fire's SolidCue."""
    gs = _room_ready_game_server()
    _fake_sessions(monkeypatch)
    agent = DeviceLinkAgent(gs, FakeServer(), clock=lambda: 100.0)
    gs._dispatch_cues([MuteCue(fixture_dev("main"))], at=100.0)

    assert gs.fire_function("flash", fired_by="admin-manual",
                            dev=fixture_dev("main")) is None

    assert fixture_dev("main") not in agent._muted
    assert agent._overrides[fixture_dev("main")][0] == (0, 0, 0, 255)


def test_a_queued_join_flash_cannot_unblack_a_carried_over_mute(monkeypatch):
    """The end-to-end case: ie1 validates as a scored player (the lobby
    queues its green join flash), starts, is muted, then binds to `main`.
    The queued flash resolves to @fixture:main and used to un-black it for
    good. The lobby stopped at start, but its queued ceremony drains on
    (spec 2026-10-01 section 5.5), so the flash is still pending here."""
    gs, agent, clk, server = _player_then_room(monkeypatch, mute_as_player=True)
    assert agent._draining_lobby is not None
    for _ in range(int(3.0 / (1 / 44))):
        clk.advance(1 / 44)
        agent.poll()
        assert agent._overrides.get(fixture_dev("main")) == _BLACKOUT
    assert fixture_dev("main") in agent._muted


class _FakeOutput:
    def __init__(self):
        self.frames, self.started, self.closed = [], 0, 0

    def start(self):
        self.started += 1

    def close(self):
        self.closed += 1

    def send_frame(self, frame, when):
        self.frames.append((bytes(frame), when))


def _outputs_rig(monkeypatch, bound=None):
    gs = _room_ready_game_server(bound={} if bound is None else bound)
    _fake_sessions(monkeypatch)
    calls, out = [], _FakeOutput()

    def outputs_for(room_name, profile):
        calls.append(room_name)
        return {"main": [out]}

    agent = DeviceLinkAgent(gs, FakeServer(), clock=lambda: 100.0,
                            outputs_for=outputs_for)
    return gs, agent, out, calls


def test_a_configured_output_starts_with_the_room_and_gets_unbound_frames(monkeypatch):
    gs, agent, out, calls = _outputs_rig(monkeypatch)
    assert calls == ["TEST"] and out.started == 1
    agent._render_room()
    assert len(out.frames) == 1 and len(out.frames[0][0]) == 240


def test_outputs_follow_the_room_not_the_bit(monkeypatch):
    gs, agent, out, calls = _outputs_rig(monkeypatch)
    agent._setup_room()
    agent.rewire_room()
    assert calls == ["TEST"] and out.closed == 0


def test_unwire_room_closes_outputs(monkeypatch):
    gs, agent, out, calls = _outputs_rig(monkeypatch)
    gs.room = None
    agent.unwire_room()
    assert out.closed == 1


class _FakeFailingStartOutput:
    """A sink whose start() always raises -- e.g. a socket bind failure."""

    def __init__(self):
        self.frames, self.closed = [], 0

    def start(self):
        raise OSError("no network")

    def close(self):
        self.closed += 1

    def send_frame(self, frame, when):
        self.frames.append((bytes(frame), when))


def test_a_sink_whose_start_raises_is_dropped_not_registered(monkeypatch):
    """_ensure_outputs: a sink whose start() raises is logged (as now) and
    DROPPED -- not kept in self._outputs to receive frames it never set
    itself up for. A sibling sink for the same fixture whose start()
    succeeds must still receive every frame normally."""
    gs = _room_ready_game_server(bound={})
    _fake_sessions(monkeypatch)
    good, bad = _FakeOutput(), _FakeFailingStartOutput()

    def outputs_for(room_name, profile):
        return {"main": [bad, good]}

    agent = DeviceLinkAgent(gs, FakeServer(), clock=lambda: 100.0,
                            outputs_for=outputs_for)
    assert good.started == 1

    agent._render_room()

    assert len(good.frames) == 1
    assert bad.frames == []
    assert bad not in agent._outputs.get("main", [])
    assert good in agent._outputs.get("main", [])


def test_a_raising_outputs_factory_never_breaks_the_room(monkeypatch):
    gs = _room_ready_game_server(bound={})
    _fake_sessions(monkeypatch)

    def boom(room_name, profile):
        raise RuntimeError("no network")

    agent = DeviceLinkAgent(gs, FakeServer(), clock=lambda: 100.0, outputs_for=boom)
    agent._render_room()                       # must not raise


# --- contract v3 handshake (spec 2026-10-01) over the real transport -------
# These run the agent over O2LiteTransport + FakeO2Lite, so the down
# transport (tcp vs udp) of each reply is observable (boundary rule 5).

from devicelink.o2_transport import FakeO2Lite, O2LiteTransport


@pytest.fixture
def agent_with_room(monkeypatch):
    """The Room-loaded lobby rig of tests/test_lobby_agent.py (TestBit in
    SETUP, lobby enabled, admin start), over the o2lite transport."""
    from tests.test_lobby_agent import _admin_cfg, _rig
    fake = FakeO2Lite(now=100.0)
    fake.set_services("actl")
    transport = O2LiteTransport()
    transport.start(fake)
    gs, _server, agent, _audio, _sessions, _clk = _rig(
        monkeypatch, _admin_cfg(), server=transport, clk=fake.time_get)
    return agent, fake, gs


def deliver_hello(fake, dev):
    fake.deliver("/game/hello", "sss", (dev, "sim", "1"))


def addrs(fake, address):
    """Every message sent to `address`, as its argument tuple."""
    return [s[3] for s in fake.sent if s[0] == address]


def test_invite_sends_handshake_over_tcp(agent_with_room):
    agent, fake, gs = agent_with_room          # SETUP, lobby enabled
    deliver_hello(fake, "ie1")
    agent.poll()
    sent = [(s[0], s[3], c) for s, c in zip(fake.sent, fake.channels)
            if s[0] == "/ie1/handshake"]
    assert sent and sent[0][1] == (gs.round_id,) and sent[0][2] == "tcp"


def test_ack_validates_then_role_at_start(agent_with_room):
    agent, fake, gs = agent_with_room
    deliver_hello(fake, "ie1"); agent.poll()
    fake.deliver("/game/handshake", "sss", ("ie1", gs.round_id, ""))
    agent.poll()
    assert addrs(fake, "/ie1/validated") and not addrs(fake, "/ie1/role")
    gs.request_start(None, "terrarium", "test"); agent.poll()
    assert addrs(fake, "/ie1/role")


def test_join_is_retired(agent_with_room):
    agent, fake, gs = agent_with_room
    deliver_hello(fake, "ie1"); agent.poll()
    fake.deliver("/game/join", "ss", ("ie1", "TEST_PLAYER_NODE"))
    agent.poll()
    err = [s[3] for s in fake.sent if s[0] == "/ie1/error"]
    assert ("join", "retired in contract v3: use /game/handshake") in err


def test_tap_is_never_a_handshake(agent_with_room):
    agent, fake, gs = agent_with_room
    deliver_hello(fake, "ie1"); agent.poll()
    fake.deliver("/game/tap", "sffi", ("ie1", 1.0, 50.0, 2)); agent.poll()
    assert "ie1" not in gs.registration.validated


def test_room_only_on_first_contact(agent_with_room):
    agent, fake, gs = agent_with_room
    deliver_hello(fake, "ie1"); agent.poll()
    n = len(addrs(fake, "/ie1/room"))
    deliver_hello(fake, "ie1"); agent.poll()
    assert len(addrs(fake, "/ie1/room")) == n


def test_reaped_unjoined_device_leaves_no_transport_state(agent_with_room):
    agent, fake, gs = agent_with_room
    deliver_hello(fake, "ie1")
    fake.deliver("/game/canvas", "ss", ("ie1", "http://h:1/"))
    agent.poll()
    assert agent.canvas_urls() == {"ie1": "http://h:1/"}
    assert agent._lobby.is_invited("ie1")
    fake.set_time(fake.time_get() + 30); agent.poll()
    assert "ie1" not in agent.transport._devs
    assert "ie1" not in agent.canvas_urls()
    assert not agent._lobby.is_invited("ie1")


def test_a_running_walk_up_gets_room_then_its_jam_role(agent_with_room):
    """A RUNNING hello is a walk-up (spec 2026-10-01 section 3.6): the
    jam role arrives at once, over TCP, after the first-contact /room."""
    agent, fake, gs = agent_with_room
    gs.request_start(None, "terrarium", "test"); agent.poll()
    deliver_hello(fake, "ie7"); agent.poll()
    order = [(s[0], c) for s, c in zip(fake.sent, fake.channels)
             if s[0] in ("/ie7/room", "/ie7/role")]
    assert order[0] == ("/ie7/room", "tcp")
    assert ("/ie7/role", "tcp") in order
    assert gs.registration.assignments["ie7"][1] == "jammer"
    assert "ie7" in agent.bridges


def test_a_stale_round_handshake_is_dropped_silently(agent_with_room):
    agent, fake, gs = agent_with_room
    deliver_hello(fake, "ie1"); agent.poll()
    fake.deliver("/game/handshake", "sss", ("ie1", "old-round", ""))
    agent.poll()
    assert "ie1" not in gs.registration.validated
    assert not addrs(fake, "/ie1/validated")
    assert not addrs(fake, "/ie1/deny")


def test_a_running_handshake_is_denied_with_the_jam_hint(agent_with_room):
    agent, fake, gs = agent_with_room
    gs.request_start(None, "terrarium", "test"); agent.poll()
    deliver_hello(fake, "ie7"); agent.poll()
    fake.deliver("/game/handshake", "sss", ("ie7", gs.round_id or "", ""))
    agent.poll()
    denies = addrs(fake, "/ie7/deny")
    assert denies and denies[0][0] == "registration closed"
    assert gs.registration.assignments["ie7"][1] == "jammer"   # unchanged


def test_validated_and_deny_go_over_tcp(agent_with_room):
    agent, fake, gs = agent_with_room
    deliver_hello(fake, "ie1"); deliver_hello(fake, "ie2"); agent.poll()
    fake.deliver("/game/handshake", "sss", ("ie1", gs.round_id, ""))
    fake.deliver("/game/handshake", "sss", ("ie2", gs.round_id, "NO_SUCH_NODE"))
    agent.poll()
    chans = {s[0]: c for s, c in zip(fake.sent, fake.channels)
             if s[0] in ("/ie1/validated", "/ie2/deny")}
    assert chans == {"/ie1/validated": "tcp", "/ie2/deny": "tcp"}


def test_join_from_a_never_hellod_sender_still_hears_the_retirement(agent_with_room):
    agent, fake, gs = agent_with_room
    fake.deliver("/game/join", "ss", ("ie5", "TEST_PLAYER_NODE"))
    agent.poll()
    assert ("join", "retired in contract v3: use /game/handshake") in addrs(
        fake, "/ie5/error")


# --- /<dev>/handshake does not need a lobby (spec 2026-10-01 3.1, 3.3) ------

def _bare_o2_agent(config=None, room=False, monkeypatch=None):
    """TestBit in SETUP over O2LiteTransport + FakeO2Lite, no Room unless
    asked for (then via the lobby rig with `config`)."""
    fake = FakeO2Lite(now=100.0)
    fake.set_services("actl")
    transport = O2LiteTransport()
    transport.start(fake)
    if room:
        from tests.test_lobby_agent import _rig
        gs, _s, agent, _a, _ss, _c = _rig(monkeypatch, config, server=transport,
                                          clk=fake.time_get)
    else:
        gs = GameServer({"test_bit": TestBit}, clock=fake.time_get)
        agent = DeviceLinkAgent(gs, transport, clock=fake.time_get)
        gs.load_bit("test_bit")
    return agent, fake, gs


def _handshake_sends(fake, dev="ie1"):
    return [(s[3], c) for s, c in zip(fake.sent, fake.channels)
            if s[0] == f"/{dev}/handshake"]


def _poll_for(agent, fake, seconds, dt=0.1):
    for _ in range(int(round(seconds / dt))):
        fake.set_time(fake.time_get() + dt)
        agent.poll()


def test_handshake_without_a_room_on_first_hello_and_each_cycle():
    agent, fake, gs = _bare_o2_agent()
    assert gs.room is None and agent._lobby is None
    deliver_hello(fake, "ie1"); agent.poll()
    assert _handshake_sends(fake) == [((gs.round_id,), "tcp")]
    _poll_for(agent, fake, 4.5)
    assert len(_handshake_sends(fake)) == 1
    _poll_for(agent, fake, 0.7)
    assert _handshake_sends(fake) == [((gs.round_id,), "tcp")] * 2


def test_handshake_with_the_lobby_disabled(monkeypatch):
    cfg = _no_lobby_config()
    agent, fake, gs = _bare_o2_agent(cfg, room=True, monkeypatch=monkeypatch)
    assert agent._lobby is None
    deliver_hello(fake, "ie1"); agent.poll()
    assert _handshake_sends(fake) == [((gs.round_id,), "tcp")]
    fake.deliver("/game/handshake", "sss", ("ie1", gs.round_id, ""))
    agent.poll()
    assert addrs(fake, "/ie1/validated")
    _poll_for(agent, fake, 6.0)
    assert len(_handshake_sends(fake)) == 1        # validated: no more invites


def test_full_stops_the_handshake():
    agent, fake, gs = _bare_o2_agent()
    gs.registration.role_table.roles["player"].capacity = 1
    deliver_hello(fake, "ie1"); agent.poll()
    fake.deliver("/game/handshake", "sss", ("ie1", gs.round_id, ""))
    agent.poll()
    assert gs.lobby_state() == "FULL"
    deliver_hello(fake, "ie2"); agent.poll()
    _poll_for(agent, fake, 6.0)
    assert _handshake_sends(fake, "ie2") == []


def test_no_scored_node_means_no_handshake():
    agent, fake, gs = _bare_o2_agent()
    roles = gs.registration.role_table.roles
    roles["player"] = replace(roles["player"], scored=False)
    assert gs.default_scored_node() is None
    deliver_hello(fake, "ie1"); agent.poll()
    _poll_for(agent, fake, 6.0)
    assert _handshake_sends(fake) == []


def test_exactly_one_handshake_per_cycle_with_a_lobby(agent_with_room):
    agent, fake, gs = agent_with_room
    assert agent._lobby is not None
    deliver_hello(fake, "ie1"); agent.poll()
    _poll_for(agent, fake, 5.2)
    assert len(_handshake_sends(fake)) == 2


def test_no_handshake_once_setup_ends(agent_with_room):
    agent, fake, gs = agent_with_room
    deliver_hello(fake, "ie1"); agent.poll()
    gs.request_start(None, "terrarium", "test"); agent.poll()
    _poll_for(agent, fake, 6.0)
    assert len(_handshake_sends(fake)) == 1


def test_player_frames_are_48_bytes_rgbw():
    from devicelink import agent as agent_mod
    assert agent_mod._DEVICE_CHANNELS == 48


def test_solid_frame_has_no_order_and_writes_w():
    from devicelink.agent import DeviceLinkAgent
    assert DeviceLinkAgent._solid_frame((0, 255, 0), 1.0, 8) == bytes([0, 255, 0, 0] * 2)
    assert DeviceLinkAgent._solid_frame((0, 0, 0, 255), 1.0, 8) == bytes([0, 0, 0, 255] * 2)
