import struct

from atc_fleet.cli import main
from atc_fleet.client import DeviceClient
from tests.fake_transport import FakeTransport
from tests.fixtures.atc_example import CFG55_REPLY, COMFORT_REPLY, NAME_REPLY

MAC = "AA:BB:CC:DD:EE:FF"
KEY = "00112233445566778899aabbccddeeff"


def factory(t):
    return lambda mac: DeviceClient(t)


def devinfo_reply():
    return bytes([0x00, 0]) + struct.pack("<HHHI", 4, 0x5900, 1, 0xB0) + struct.pack("<I", 0)


def memo_record(cnt, ts, temp=2350, humi=4560, vbat=3011):
    return bytes([0x35]) + struct.pack("<HIhHH", cnt, ts, temp, humi, vbat)


def test_info_human_and_json(tmp_path, capsys):
    replies = {
        0x00: [devinfo_reply()],
        0x02: [bytes([0x02, 0xE0, 0x78, 0x00])],
        0x05: [bytes([0x05]) + struct.pack("<I", 0x1234)],
        0x06: [bytes([0x06, 0xEF, 0x40, 0x18])],
        0x03: [bytes([0x03, 0x70, 0x3C])],
    }
    t = FakeTransport(replies)
    rc = main(["info", "--mac", MAC], make_client=factory(t), version_checker=None)
    out = capsys.readouterr().out
    assert rc == 0 and "hw=4" in out and "0x70" in out


def test_memo_csv_complete(tmp_path, capsys):
    end = bytes([0x35]) + struct.pack("<H", 2)
    t = FakeTransport({0x35: [memo_record(1, 1798000000), memo_record(2, 1798003600), end]})
    rc = main(["memo", "--mac", MAC, "--count", "50"], make_client=factory(t), version_checker=None)
    out = capsys.readouterr().out
    assert rc == 0
    assert out.splitlines()[0] == "count,timestamp,temp_c,humidity_pct,battery_mv"
    assert "1,20" in out and "23.5" in out and "45.6" in out and "3011" in out


def test_memo_interrupted_keeps_partial_and_exit2(tmp_path, capsys):
    t = FakeTransport({0x35: [memo_record(1, 1798000000)]})
    rc = main(["memo", "--mac", MAC], make_client=factory(t), version_checker=None)
    captured = capsys.readouterr()
    assert rc == 2
    assert "23.5" in captured.out  # partial row preserved
    assert "incomplete" in captured.err


def test_memo_malformed_record_keeps_partial_exit2(tmp_path, capsys):
    garbage = bytes([0x35, 1, 2, 3, 4])  # neither a record (13B) nor the 3B end marker
    t = FakeTransport({0x35: [memo_record(1, 1798000000), garbage]})
    rc = main(["memo", "--mac", MAC], make_client=factory(t), version_checker=None)
    captured = capsys.readouterr()
    assert rc == 2 and "23.5" in captured.out and "incomplete" in captured.err


def test_memo_count_cap_stops_early(tmp_path, capsys):
    end = bytes([0x35]) + struct.pack("<H", 3)
    t = FakeTransport({0x35: [memo_record(1, 1798000000), memo_record(2, 1798003600),
                              memo_record(3, 1798007200), end]})
    rc = main(["memo", "--mac", MAC, "--count", "2"], make_client=factory(t), version_checker=None)
    out = capsys.readouterr().out
    assert rc == 0 and out.count("23.5") == 2


def test_ext_data_refused_on_unknown_hw(tmp_path, capsys):
    cfg = bytearray(CFG55_REPLY)
    cfg[11] = 9  # unsupported HW class for ext-data format
    replies = {0x55: [bytes(cfg)], 0x20: [COMFORT_REPLY], 0x01: [NAME_REPLY],
               0x18: [b"\x18" + bytes.fromhex(KEY)], 0x00: [devinfo_reply()]}
    t = FakeTransport(replies)
    rc = main(["ext-data", "--mac", MAC, "--big", "1.0"], make_client=factory(t), version_checker=None)
    assert rc == 2
    assert all(not w.startswith(b"\x22") for w in t.writes)


def test_memo_clear_requires_yes_no_writes(tmp_path, capsys):
    t = FakeTransport({})
    rc = main(["memo-clear", "--mac", MAC], make_client=factory(t), version_checker=None)
    assert rc == 2
    assert [w for w in t.writes if len(w) > 1] == []


def test_memo_clear_with_yes_writes_magic(tmp_path):
    t = FakeTransport({})
    rc = main(["memo-clear", "--mac", MAC, "--yes"], make_client=factory(t), version_checker=None)
    assert rc == 0
    assert b"\x36\x12\x34" in t.writes


def test_sensor_default_with_yes_succeeds(tmp_path, capsys):
    reply26 = bytes([0x26]) + struct.pack("<IIhhI", 65536, 65536, 0, 0, 0x1234) + bytes([0xE0, 1])
    t = FakeTransport({0x26: [reply26]})
    rc = main(["sensor-default", "--mac", MAC, "--yes"], make_client=factory(t), version_checker=None)
    assert rc == 0
    assert "defaults restored" in capsys.readouterr().out


def test_sensor_default_requires_yes(tmp_path):
    t = FakeTransport({})
    rc = main(["sensor-default", "--mac", MAC], make_client=factory(t), version_checker=None)
    assert rc == 2
    assert t.writes == []


def test_listen_jsonl(tmp_path, capsys):
    measure = bytes([0x33]) + struct.pack("<HhHHB", 3011, 2350, 4560, 7, 0)
    t = FakeTransport({0x33: [measure]})
    rc = main(["listen", "--mac", MAC, "--seconds", "1", "--jsonl"],
              make_client=factory(t), version_checker=None)
    out = capsys.readouterr().out
    assert rc == 0 and '"temp_c": 23.5' in out
    assert b"\x33\xff" in t.writes and b"\x33\x00" in t.writes


def test_trg_out_and_ext_data_writes(tmp_path):
    replies = {0x55: [CFG55_REPLY], 0x20: [COMFORT_REPLY], 0x01: [NAME_REPLY],
               0x18: [b"\x18" + bytes.fromhex(KEY)], 0x00: [devinfo_reply()],
               0x22: [bytes([0x22]) + struct.pack("<hhHB", 235, 7, 60, 0)]}
    t = FakeTransport(replies)
    rc = main(["trg-out", "--mac", MAC, "1"], make_client=factory(t), version_checker=None)
    assert rc == 0 and b"\x45\x01" in t.writes
    rc2 = main(["ext-data", "--mac", MAC, "--big", "23.5", "--small", "7", "--valid-secs", "60"],
               make_client=factory(t), version_checker=None)
    assert rc2 == 0
    assert bytes([0x22]) + struct.pack("<hhHB", 235, 7, 60, 0) in t.writes
