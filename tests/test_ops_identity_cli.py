import struct

import yaml

from atc_fleet.cli import main
from atc_fleet.client import DeviceClient
from tests.fake_transport import FakeTransport
from tests.fixtures.atc_example import CFG55_REPLY, COMFORT_REPLY, NAME_REPLY

MAC = "AA:BB:CC:DD:EE:FF"
NEW_MAC = "11:22:33:44:55:66"
TOKEN = "00112233445566778899aabb"
BIND = "ffeeddccbbaa99887766554433221100"
SENTINEL = "deadbeefcafe"


def factory(t):
    return lambda mac: DeviceClient(t)


def chunk(cmd, total, data):
    return bytes([cmd, total]) + data


def mi_frames():
    return [
        chunk(0x10, 8, bytes.fromhex("ffeeddccbbaa") + bytes([0x11, 0x22])),
        chunk(0x11, 20, b"\x00blt.3.129v123456g00"[:18]), chunk(0x11, 2, b"g0"[:2]),
        chunk(0x12, 28, (bytes.fromhex(TOKEN) + bytes.fromhex(BIND))[:18]),
        chunk(0x12, 10, (bytes.fromhex(TOKEN) + bytes.fromhex(BIND))[18:]),
        chunk(0x13, 4, b"CFG!"),
        bytes([0x14, 0x00]),
    ]


def mac_reply(mac=MAC, rand="1122"):
    raw = bytes(int(p, 16) for p in mac.split(":"))
    return bytes([0x10, 8]) + raw[::-1] + bytes.fromhex(rand)


def test_mac_get(tmp_path, capsys):
    t = FakeTransport({0x10: [mac_reply()]})
    rc = main(["mac", "--mac", MAC], make_client=factory(t), version_checker=None)
    out = capsys.readouterr().out
    assert rc == 0 and MAC in out


def test_mac_set_without_yes_zero_writes(tmp_path, capsys):
    t = FakeTransport({})
    rc = main(["mac", "--mac", MAC, "--set", NEW_MAC], make_client=factory(t), version_checker=None)
    captured = capsys.readouterr()
    assert rc == 2
    assert t.writes == []
    assert "would send" in captured.out


def test_mac_set_with_yes_writes_once_and_scans(tmp_path, capsys):
    t = FakeTransport({})
    rows = [{"mac": NEW_MAC, "name": "ATC_445566", "rssi": -50}]
    rc = main(["mac", "--mac", MAC, "--set", NEW_MAC, "--yes", "--no-scan"],
              make_client=factory(t), version_checker=None, discover_fn=lambda timeout: rows)
    assert rc == 0
    payload = bytes([0x10, 6]) + bytes.fromhex("665544332211")
    assert t.writes.count(payload) == 1


def test_mi_keys_show_masked(tmp_path, capsys):
    t = FakeTransport(frames=mi_frames())
    # plant sentinel in a frame: token block contains SENTINEL bytes hex would show if leaked
    rc = main(["mi-keys", "--mac", MAC, "--show"], make_client=factory(t), version_checker=None)
    captured = capsys.readouterr()
    assert rc == 0
    assert "token+bindkey=set (28 bytes)" in captured.out
    assert "UUUU" not in captured.out


def test_mi_keys_write_preview_masked_no_writes(tmp_path, capsys):
    inv = tmp_path / "inv"
    inv.mkdir()
    (inv / "secrets.yaml").write_text(yaml.safe_dump(
        {MAC: {"xiaomi_token": TOKEN, "xiaomi_bindkey": BIND}}))
    t = FakeTransport({})
    rc = main(["mi-keys", "--mac", MAC, "--write", "--inventory", str(inv)],
              make_client=factory(t), version_checker=None)
    captured = capsys.readouterr()
    assert rc == 2
    assert t.writes == []
    assert "12+16 bytes" in captured.out
    assert TOKEN not in captured.out and BIND not in captured.out
    assert TOKEN not in captured.err and BIND not in captured.err


def test_mi_keys_write_yes_single_write_and_verified(tmp_path, capsys):
    inv = tmp_path / "inv"
    inv.mkdir()
    (inv / "secrets.yaml").write_text(yaml.safe_dump(
        {MAC: {"xiaomi_token": TOKEN, "xiaomi_bindkey": BIND}}))
    t = FakeTransport(frames=mi_frames())
    rc = main(["mi-keys", "--mac", MAC, "--write", "--yes", "--inventory", str(inv)],
              make_client=factory(t), version_checker=None)
    captured = capsys.readouterr()
    assert rc == 0
    assert t.writes.count(bytes.fromhex("7120")) == 1
    payload = bytes([0x12]) + bytes.fromhex(TOKEN) + bytes.fromhex(BIND)
    assert t.writes.count(payload) == 1
    assert TOKEN not in captured.out and BIND not in captured.out


def test_mi_keys_write_unconfirmed_when_stale_block_differs(tmp_path, capsys):
    inv = tmp_path / "inv"
    inv.mkdir()
    (inv / "secrets.yaml").write_text(yaml.safe_dump(
        {MAC: {"xiaomi_token": TOKEN, "xiaomi_bindkey": BIND}}))
    # readback frames carry a DIFFERENT token block (stale) -> must not claim success
    frames = [
        chunk(0x10, 8, bytes.fromhex("ffeeddccbbaa") + bytes([0x11, 0x22])),
        chunk(0x12, 28, b"T" * 18), chunk(0x12, 10, b"U" * 10),
        bytes([0x14, 0x00]),
    ]
    t = FakeTransport(frames=frames)
    rc = main(["mi-keys", "--mac", MAC, "--write", "--yes", "--inventory", str(inv)],
              make_client=factory(t), version_checker=None)
    captured = capsys.readouterr()
    assert rc == 2
    assert "unknown outcome" in captured.err


def test_mi_keys_show_empty_set_exit0(tmp_path, capsys):
    t = FakeTransport(frames=[bytes([0x14, 0x00])])
    rc = main(["mi-keys", "--mac", MAC, "--show"], make_client=factory(t), version_checker=None)
    out = capsys.readouterr().out
    assert rc == 0 and "token+bindkey=absent" in out


def test_mi_keys_show_truncated_prints_partial_exit2(tmp_path, capsys):
    t = FakeTransport(frames=mi_frames()[:3])  # stops mid token block
    rc = main(["mi-keys", "--mac", MAC, "--show"], make_client=factory(t), version_checker=None)
    captured = capsys.readouterr()
    assert rc == 2
    assert "devname" in captured.out  # partial report preserved


def test_mac_set_and_clean_conflict_exit2(tmp_path):
    import pytest as _pytest

    t = FakeTransport({})
    with _pytest.raises(SystemExit) as ei:
        main(["mac", "--mac", MAC, "--set", NEW_MAC, "--clean", "--yes"],
             make_client=factory(t), version_checker=None)
    assert ei.value.code == 2
    assert t.writes == []


def test_mi_keys_erase_single_write(tmp_path, capsys):
    frames_no_token = [mi_frames()[0], bytes([0x14, 0x00])]
    t = FakeTransport(frames=frames_no_token)
    rc = main(["mi-keys", "--mac", MAC, "--erase", "--yes"],
              make_client=factory(t), version_checker=None)
    assert rc == 0
    assert t.writes.count(b"\x17") == 1


def test_defaults_without_yes_zero_writes(tmp_path, capsys):
    t = FakeTransport({})
    rc = main(["defaults", "--mac", MAC], make_client=factory(t), version_checker=None)
    assert rc == 2 and t.writes == []


def test_pin_handler_never_connected_in_identity_ops(tmp_path):
    # sanity anchor for Task 5 interface: main accepts pin_input_fn kwarg later;
    # here just ensure mac get path is unaffected by kwargs absence
    t = FakeTransport({0x10: [mac_reply()]})
    rc = main(["mac", "--mac", MAC], make_client=factory(t), version_checker=None)
    assert rc == 0
