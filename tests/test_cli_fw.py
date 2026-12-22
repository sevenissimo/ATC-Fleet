import yaml

import pytest

from atc_fleet.cli import main
from atc_fleet.client import DeviceClient
from tests.fake_transport import FakeTransport
from tests.fixtures.atc_example import CFG55_REPLY, COMFORT_REPLY, NAME_REPLY

MAC = "AA:BB:CC:DD:EE:FF"
KEY = "00112233445566778899aabbccddeeff"


class StubChecker:
    def __init__(self, value=0x59, fail=False):
        self.value = value
        self.fail = fail
        self.calls = 0

    def latest(self):
        self.calls += 1
        if self.fail:
            raise RuntimeError("network down")
        return self.value


def replies(ver=0x51):
    cfg = bytearray(CFG55_REPLY)
    cfg[1] = ver
    return {0x55: [bytes(cfg)], 0x20: [COMFORT_REPLY], 0x01: [NAME_REPLY],
            0x18: [b"\x18" + bytes.fromhex(KEY)]}


def inv_dir(tmp_path):
    (tmp_path / "common.yaml").write_text(yaml.safe_dump({
        "device_config": {"advertising_type": "bthome", "adv_crypto": False,
                          "rf_tx_power_dbm": 0.04, "rf_tx_supply": "vant"}}))
    (tmp_path / "AABBCCDDEEFF.yaml").write_text(yaml.safe_dump({
        "extends": "common.yaml", "device": {"mac": MAC, "name": "ATC_DDEEFF"}}))
    (tmp_path / "secrets.yaml").write_text(yaml.safe_dump({MAC: {"bthome_bindkey": KEY}}))
    return tmp_path


def factory(t):
    return lambda mac: DeviceClient(t)


def run_check(tmp_path, checker, *, tty=False, extra=(), env=None, monkeypatch=None, ver=0x51):
    if monkeypatch is not None and env is not None:
        monkeypatch.setenv("ATC_FLEET_NO_VERSION_CHECK", env)
    d = inv_dir(tmp_path)
    t = FakeTransport(replies(ver))
    return main(["check", "--inventory", str(d), *extra],
                make_client=factory(t), version_checker=checker, stderr_isatty=tty)


def test_failing_checker_does_not_change_exit(tmp_path, capsys):
    checker = StubChecker(fail=True)
    rc = run_check(tmp_path, checker, tty=True)
    out, err = capsys.readouterr()
    assert rc == 0  # converged fixture; fetch failure must be silent
    assert "Traceback" not in err and "firmware" not in err


def test_broken_default_cache_path_does_not_crash(tmp_path, capsys, monkeypatch):
    import atc_fleet.cli as cli

    def boom():
        raise RuntimeError("no home")

    monkeypatch.setattr(cli, "default_cache_path", boom)
    d = inv_dir(tmp_path)
    t = FakeTransport(replies(ver=0x59))
    rc = main(["check", "--inventory", str(d), "--version-check"], make_client=factory(t))
    assert rc == 0
    assert "Traceback" not in capsys.readouterr().err


def test_banner_on_stderr_when_tty(tmp_path, capsys):
    checker = StubChecker()
    rc = run_check(tmp_path, checker, tty=True)
    out, err = capsys.readouterr()
    assert "firmware 5.1 < latest 5.9" in err
    assert "firmware 5.1" not in out  # stdout purity
    assert rc in (0, 1)  # device converged/drift unaffected by banner


def test_banner_suppressed_and_no_fetch_when_not_tty(tmp_path, capsys):
    checker = StubChecker()
    rc = run_check(tmp_path, checker, tty=False)
    out, err = capsys.readouterr()
    assert "firmware" not in err and "firmware" not in out
    assert checker.calls == 0  # piped/cron runs must not contact GitHub


def test_version_check_flag_forces_banner_non_tty(tmp_path, capsys):
    run_check(tmp_path, StubChecker(), tty=False, extra=("--version-check",))
    assert "firmware 5.1 < latest 5.9" in capsys.readouterr().err


def test_no_version_check_skips_fetch(tmp_path, capsys):
    checker = StubChecker()
    run_check(tmp_path, checker, tty=True, extra=("--no-version-check",))
    assert checker.calls == 0
    assert "firmware" not in capsys.readouterr().err


def test_env_optout_wins_over_force_flag(tmp_path, capsys, monkeypatch):
    checker = StubChecker()
    run_check(tmp_path, checker, tty=True, extra=("--version-check",), env="1", monkeypatch=monkeypatch)
    assert checker.calls == 0
    assert "firmware" not in capsys.readouterr().err


def test_both_flags_is_cli_error(tmp_path):
    d = inv_dir(tmp_path)
    with pytest.raises(SystemExit) as ei:
        main(["check", "--inventory", str(d), "--version-check", "--no-version-check"],
             make_client=factory(FakeTransport(replies())), version_checker=StubChecker())
    assert ei.value.code == 2


def test_existing_warnings_stay_on_stdout_non_tty(tmp_path, capsys):
    # adv_crypto flip warning is a pre-existing stdout warning; banner suppression must not affect it.
    d = inv_dir(tmp_path)
    common = yaml.safe_load((d / "common.yaml").read_text())
    common["device_config"]["adv_crypto"] = True
    (d / "common.yaml").write_text(yaml.safe_dump(common))
    t = FakeTransport(replies(ver=0x59))
    main(["check", "--inventory", str(d)], make_client=factory(t),
         version_checker=StubChecker(), stderr_isatty=False)
    out = capsys.readouterr().out
    assert "adv_crypto" in out


def test_dump_banner_on_stderr_tty(tmp_path, capsys):
    d = inv_dir(tmp_path)
    t = FakeTransport(replies(ver=0x51))
    rc = main(["dump", "--mac", MAC, "--inventory", str(d)],
              make_client=factory(t), version_checker=StubChecker(), stderr_isatty=True)
    out, err = capsys.readouterr()
    assert rc == 0
    assert "firmware 5.1 < latest 5.9" in err
    assert CFG55_REPLY[:1].hex() in out  # raw dump still on stdout (ver byte mutated in fixture reply, first byte same)


def test_capture_banner_on_stderr_tty(tmp_path, capsys):
    t = FakeTransport(replies(ver=0x51))
    rc = main(["capture", "--mac", MAC, "--inventory", str(tmp_path)],
              make_client=factory(t), version_checker=StubChecker(), stderr_isatty=True)
    out, err = capsys.readouterr()
    assert rc == 0
    assert "firmware 5.1 < latest 5.9" in err
    assert "firmware" not in out
