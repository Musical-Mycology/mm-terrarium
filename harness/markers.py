"""The stdout contract harness/run_stack.py supervises processes through.

The runner has to know when Control is ready for devices to hello, and when
a device has actually been sent its role, because both are the difference
between a working run and a silent one. Waiting a fixed number of seconds
for either was tried and is not good enough: roles are granted at RUNNING,
and a device that handshakes after the SETUP window closes is a jam device.

Promoting these strings from incidental print() calls to named constants
matched on both sides is what makes stdout-watching honest. A reworded
print then breaks tests/test_markers.py rather than hanging the runner
forever with nothing to show for it.

FAILURE markers matter as much as ready ones. Waiting out a full timeout on
a failure the child has already diagnosed turns a 30-second answer into a
five-minute one, and both of the ones here are conditions the child knows
about precisely and the runner cannot infer.
"""

from __future__ import annotations

# --- Control (harness/terrarium_boot.py) -------------------------------

# The o2lite transport has claimed `game` on the hub and is serving.
CONTROL_TRANSPORT_READY = "DeviceLink running on o2lite ensemble"

# Registration is open. Devices must join scored roles inside this window.
CONTROL_SETUP_HOLD = "Holding in SETUP"

# The Bit signalled done from update(dt) and terrarium_boot is unwinding on
# purpose. A control child that exits ZERO after this line is the run
# ending on its own -- run_stack treats it as success, not child-exited.
# (TestBit under --hold never emits this; self-completing Bits like
# MetronomeBit, done one measure after its eighth round's ending, always do.)
CONTROL_BIT_COMPLETED = "Bit completed; tearing down"

# A Bit is loaded and about to run -- round 1's CLI-selected Bit (printed
# once by main() before the round machinery starts) and, under --serve,
# every later round's Console-loaded Bit (printed by _serve_rounds only for
# a round it watched _wait_for_load actually observe leave IDLE, never for
# the immediate-return case on entry). One line per round, always.
CONTROL_ROUND_LOADED = "round loaded:"

# A round ended -- printed once per round end (both a normal "completed"
# end, which also covers an in-round operator abort, and a "timeout-abort
# (N scored joined)" end where nobody ever ran) -- BEFORE the recycle that
# follows it runs. Spec 2026-08-31 section 4: a Bit that self-completed in
# 2 seconds or timeout-aborted with nobody joined must never be misread as
# "no load occurred" -- this line, paired with CONTROL_ROUND_LOADED, makes
# every round's full lifetime visible on stdout regardless of how briefly
# it ran.
CONTROL_ROUND_ENDED = "round ended:"

# A Room finished loading (control/terrarium.py's Terrarium reached
# ROOM_READY) -- printed once per successful load_room, CLI-selected (main())
# or Console-driven, "room loaded: TEST". run_stack gates on this where it
# used to gate on boot completion: room loading now happens before the
# devicelink transport is even reported ready.
CONTROL_ROOM_LOADED = "room loaded:"

# The active Room was torn down (Terrarium back to NO_ROOM) -- printed once
# per successful unload_room, "room unloaded: TEST".
CONTROL_ROOM_UNLOADED = "room unloaded:"

# Booted (or returned) to NO_ROOM with a Console and nothing to load --
# printed once on entry to the NO_ROOM wait. run_stack --no-bit with no
# --room gates on this: no Arco exists yet in that mode, so it is the only
# thing that says Control is up and waiting.
CONTROL_NO_ROOM_WAIT = "NO_ROOM: waiting for the Console to load a Room"

# --- Device (harness/o2_shroom.py) -------------------------------------

# o2lite.time_get() went non-negative. Until this, the device has no clock
# and cannot stamp a gesture. This is the step the documented upstream
# clock-sync defect stalls at, so it is the one the runner names when a CI
# run fails.
DEVICE_CLOCK_SYNCED = "clock synced at"

# Control validated this device's handshake for the current round
# (/<dev>/validated). Printed by harness/shroom_client.py as
# "HANDSHAKE VALIDATED: <dev> <role>". A validation is not a role: the role
# arrives at RUNNING. run_stack waits on this before an admin start so the
# start does not race the lobby.
HANDSHAKE_VALIDATED = "HANDSHAKE VALIDATED:"

# Control sent this device its role (/<dev>/role, at RUNNING). Printed by
# harness/shroom_client.py as "ROLE GRANTED: <dev> scored|jam <role>".
# Gestures start here, and run_stack --expect-scored counts these lines.
ROLE_GRANTED = "ROLE GRANTED:"

# Control denied the handshake. Informational, not a failure: a device
# over the scored cap is denied and becomes a jam device at start, and the
# run goes on. Printable and watched by run_stack, but not in
# FAILURE_MARKERS.
DEVICE_JOIN_DENIED = "JOIN DENIED:"

# The beat heartbeat's device-side state changed (spec 2026-10-08 section
# 6.1): "LINK STATE: linking|linked|looking|solo|down". Printed by the
# Testshroom, watched in live checks, never fatal.
DEVICE_LINK_STATE = "LINK STATE:"

# The hub refused this device's service announcement because another
# process already offers that name (o2/src/bridge.cpp:231-237). The device
# clock-syncs, prints a watch URL and then receives nothing at all, which
# is the single most confusing live failure in this stack. See
# docs/superpowers/specs/2026-08-14-room-simulator-service-collision-design.md.
DEVICE_SERVICE_CONFLICT = "FATAL: service"

# --- Browser surfaces (all three harness entry points) -----------------

# A line carrying a URL worth a browser tab: the Terrarium Console, a Room
# fixture canvas, or a Testshroom canvas. run_stack collects
# every such URL and, under --open, opens each in the default browser.
# Unlike the ready/failure markers this one is not waited on -- there is a
# variable number of them per run -- so it lives outside both dicts.
BROWSE_URL = "BROWSE_URL:"

# A line carrying a URL worth knowing but NOT worth an automatic browser
# tab: a Room fixture canvas, opened on demand from the Console's Room
# card instead. run_stack collects and echoes these, never opens them.
ROOM_URL = "ROOM_URL:"

# Arco's HTTP root (www/), printed once Arco is ready.
ARCO_WWW = "ARCO_WWW:"

# The Terrarium's own static server for the guest page (www/ on the LAN
# with correct MIME types; spec 2026-09-08-o2ws-browser-link-design.md
# section 4.1). Collected and opened by run_stack like BROWSE_URL.
WWW_URL = "WWW_URL:"

# One line per registration node of the Bit that just loaded:
# "JOIN_URL: <role> <node> <url>". The same rows the Console's Join card
# shows, for a headless box. Echoed by run_stack, never waited on (a
# variable count per load, like BROWSE_URL).
JOIN_URL = "JOIN_URL:"

# The admin start URL for a loaded Bit whose start condition is "admin"
# (spec 2026-09-11-metronome-lobby-and-admin-start-design.md section 3):
# hitting it enqueues a StartRequest that lifts the SETUP hold. Collected
# by run_stack like JOIN_URL, never waited on.
START_URL = "START_URL:"

# The keyed LAN prepare URL for the loaded Bit (spec 2026-09-13 section
# 4.5): MycoQuest sends it to load the Bit into the lobby. Printed right
# after START_URL; echoed by run_stack, never waited on.
PREPARE_URL = "PREPARE_URL:"

# Printed once at startup when terrarium.toml has an [uplink] table:
# "UPLINK: log-only tenant=<slug>" or "UPLINK: <url> tenant=<slug>". Never
# carries the secret. Echoed by run_stack, never waited on.
UPLINK = "UPLINK:"

# Printed when the broker reports another box is using this box's uplink
# identity and the box backs off: "SESSION_REPLACED: <message>". Never
# carries the secret. Echoed by run_stack, never waited on.
SESSION_REPLACED = "SESSION_REPLACED:"

READY_MARKERS = {
    "CONTROL_TRANSPORT_READY": CONTROL_TRANSPORT_READY,
    "CONTROL_SETUP_HOLD": CONTROL_SETUP_HOLD,
    "CONTROL_BIT_COMPLETED": CONTROL_BIT_COMPLETED,
    "CONTROL_ROUND_LOADED": CONTROL_ROUND_LOADED,
    "CONTROL_ROUND_ENDED": CONTROL_ROUND_ENDED,
    "CONTROL_ROOM_LOADED": CONTROL_ROOM_LOADED,
    "CONTROL_ROOM_UNLOADED": CONTROL_ROOM_UNLOADED,
    "CONTROL_NO_ROOM_WAIT": CONTROL_NO_ROOM_WAIT,
    "DEVICE_CLOCK_SYNCED": DEVICE_CLOCK_SYNCED,
    "HANDSHAKE_VALIDATED": HANDSHAKE_VALIDATED,
    "ROLE_GRANTED": ROLE_GRANTED,
}

# Printed and watched, never fatal. A deny is expected in the over-cap case.
INFO_MARKERS = {
    "DEVICE_JOIN_DENIED": DEVICE_JOIN_DENIED,
    "DEVICE_LINK_STATE": DEVICE_LINK_STATE,
}

FAILURE_MARKERS = {
    "DEVICE_SERVICE_CONFLICT": DEVICE_SERVICE_CONFLICT,
}
