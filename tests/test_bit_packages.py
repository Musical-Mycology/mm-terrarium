from control.bit_registry import BitRegistry


def test_testbit_package_resolves_and_constructs():
    reg = BitRegistry.discover()
    assert "TestBit" in reg.packages, reg.errors
    cls = reg.bit_class("TestBit")
    cfg = reg.resolve_config(
        "TestBit", {"defaults": {"run_duration_seconds": 0.5}})
    bit = cls(cfg)
    assert bit.run_duration == 0.5
    assert cfg.node_for("player") == "TEST_PLAYER_NODE"


def test_metronome_package_is_enabled():
    reg = BitRegistry.discover()
    assert reg.packages["MetronomeBit"].config.identity.enabled is True
    assert "MetronomeBit" in reg.lazy_class_map()


def test_capturebit_package_resolves_and_constructs():
    reg = BitRegistry.discover()
    assert "CaptureBit" in reg.packages, reg.errors
    cls = reg.bit_class("CaptureBit")
    bit = cls(config=reg.resolve_config("CaptureBit"))
    assert isinstance(bit.status(), dict)


def test_no_shipped_bit_shows_placeholder_copy_in_the_console():
    """A scaffolded bit.toml ships TODO description/notes; the Console
    shows them verbatim to the operator."""
    reg = BitRegistry.discover()
    for row in reg.list_view(include_hidden=True):
        for field in ("description", "notes"):
            assert "TODO" not in (row.get(field) or ""), (row["name"], field)
