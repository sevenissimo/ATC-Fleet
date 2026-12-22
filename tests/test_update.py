import asyncio
from types import SimpleNamespace

import pytest

from atc_fleet._vendor.ble_ota import (
    UpdateOutcome,
    UnsupportedDeviceError,
    UnsupportedImageError,
)
from atc_fleet.client import DeviceClient
from atc_fleet.inventory import DeviceDesired
from atc_fleet.update import UsageError, resolve_targets, run_update
from tests.fake_transport import FakeTransport
from tests.fixtures.atc_example import CFG55_REPLY, COMFORT_REPLY, NAME_REPLY

MAC1 = "AA:BB:CC:DD:EE:FF"
MAC2 = "11:22:33:44:55:66"
RELEASE = (0x59, ["bin/ATC_v59.bin"])


def inv():
    return {
        MAC1: DeviceDesired(mac=MAC1, name="ATC_DDEEFF"),
        MAC2: DeviceDesired(mac=MAC2, name=None),
    }


def cfg_reply(ver):
    raw = bytearray(CFG55_REPLY)
    raw[1] = ver
    return bytes(raw)


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    async def sleep(self, seconds):
        self.t += seconds


class FakeUpdate:
    """Scripted vendored update(): outcomes or exceptions, in call order."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    async def __call__(self, mac, release, image, check, force, allowed_hw_ids=None):
        self.calls.append({
            "mac": mac, "release": release, "image": image,
            "check": check, "force": force, "allowed_hw_ids": allowed_hw_ids,
        })
        action = self.script.pop(0)
        if isinstance(action, BaseException):
            raise action
        return action


def outcome(status, ver=0x51, hw=4):
    return UpdateOutcome(status, ver, hw, "bin/ATC_v59.bin", 0x59)


def make_factory(vers, counter):
    """Fresh FakeTransport per client; vers[i] is the _ver for the i-th client."""
    def factory(mac):
        counter.append(mac)
        ver = vers[min(len(counter) - 1, len(vers) - 1)]
        replies = {
            0x55: [cfg_reply(ver)],
            0x20: [COMFORT_REPLY],
            0x01: [NAME_REPLY],
            0x18: [b"\x18" + b"\x00" * 16],
        }
        return DeviceClient(FakeTransport(replies))
    return factory


def run(targets, script, *, check=False, force=False, vers=(0x59,), check_fn=None,
        deadline=120.0, pause=5.0):
    clock = FakeClock()
    counter = []
    upd = FakeUpdate(script)
    code, results = asyncio.run(run_update(
        targets=targets, inventory=inv(),
        release=None if check else RELEASE,
        check=check, force=force, update_fn=upd,
        make_client=make_factory(list(vers), counter),
        check_fn=check_fn, verify_deadline_s=deadline, poll_pause_s=pause,
        clock=clock.now, sleep=clock.sleep))
    return code, results, upd, counter


def test_resolve_targets_all_filter_unknown_empty():
    assert resolve_targets(inv(), []) == sorted(inv())
    assert resolve_targets(inv(), [MAC2.lower()]) == [MAC2]
    assert resolve_targets(inv(), [MAC1, MAC1, MAC2]) == [MAC1, MAC2]  # deduped, order kept
    with pytest.raises(UsageError, match="99:88"):
        resolve_targets(inv(), [MAC1, "99:88:77:66:55:44"])
    with pytest.raises(UsageError):
        resolve_targets({}, [])


def test_checked_outcome_no_verify_exit0(capsys):
    code, results, upd, counter = run([MAC1], [outcome("checked")], check=True)
    assert code == 0 and results[0].status == "checked"
    assert counter == []  # no verification connection in --check mode
    assert upd.calls[0]["allowed_hw_ids"] == {0, 3, 4, 5, 10, 14}


async def _converged(desired, make_client):
    return SimpleNamespace(status="converged")


def test_flashed_verified_exit0_and_profile_printed(capsys):
    code, results, upd, counter = run(
        [MAC1], [outcome("flashed", ver=0x51)], check_fn=_converged)
    out = capsys.readouterr().out
    assert code == 0 and results[0].status == "flashed"
    assert "profile: converged" in out


def test_flashed_verify_mismatch_failed_exit1(capsys):
    code, results, upd, counter = run(
        [MAC1], [outcome("flashed")], vers=(0x51,), check_fn=_converged,
        deadline=20.0, pause=5.0)
    assert code == 1 and results[0].status == "failed"
    assert "verification failed" in results[0].detail
    assert len(counter) >= 2  # polled more than once before giving up


def test_flashed_verify_retries_until_seen(capsys):
    code, results, upd, counter = run(
        [MAC1], [outcome("flashed")], vers=(0x51, 0x51, 0x59), check_fn=_converged)
    assert code == 0 and results[0].status == "flashed"
    assert len(counter) == 3


def test_up_to_date_first_attempt_no_verify(capsys):
    code, results, upd, counter = run([MAC1], [outcome("up-to-date", ver=0x59)])
    assert code == 0 and results[0].status == "up-to-date"
    assert counter == []


def test_up_to_date_after_retry_still_verified(capsys):
    code, results, upd, counter = run(
        [MAC1], [TimeoutError("ble blip"), outcome("up-to-date", ver=0x59)],
        check_fn=_converged)
    assert code == 0 and results[0].status == "up-to-date"
    assert counter  # verification ran despite the up-to-date outcome


def test_transient_error_retried_then_success(capsys):
    code, results, upd, counter = run(
        [MAC1], [TimeoutError("cfg reply without hardware id"), outcome("checked")],
        check=True)
    assert code == 0 and results[0].status == "checked"
    assert len(upd.calls) == 2


def test_transient_error_three_attempts_failed_exit1(capsys):
    code, results, upd, counter = run(
        [MAC1], [TimeoutError("t"), TimeoutError("t"), TimeoutError("t")], check=True)
    assert code == 1 and results[0].status == "failed"
    assert len(upd.calls) == 3


def test_runtime_error_not_retried_and_fleet_continues(capsys):
    code, results, upd, counter = run(
        [MAC1, MAC2], [RuntimeError("OTA error at block 3"), outcome("checked")],
        check=True)
    assert code == 1
    assert results[0].status == "failed" and results[1].status == "checked"
    assert [c["mac"] for c in upd.calls] == [MAC1, MAC2]


def test_force_first_attempt_only(capsys):
    code, results, upd, counter = run(
        [MAC1], [TimeoutError("t"), outcome("flashed")], force=True, check_fn=_converged)
    assert code == 0
    assert [c["force"] for c in upd.calls] == [True, False]


def test_unsupported_device_and_image_status(capsys):
    code, results, upd, counter = run(
        [MAC1, MAC2],
        [UnsupportedDeviceError("hw 7 not allowed"), UnsupportedImageError("no BLE image")],
        check=True)
    # note: in --check mode the real vendored update never raises these;
    # the wrapper classification is what is pinned here
    assert code == 1
    assert [r.status for r in results] == ["unsupported", "unsupported"]


async def _drift(desired, make_client):
    return SimpleNamespace(status="drift")


def test_profile_drift_advisory_exit0(capsys):
    code, results, upd, counter = run(
        [MAC1], [outcome("flashed")], check_fn=_drift)
    out = capsys.readouterr().out
    assert code == 0 and results[0].status == "flashed"
    assert f"atc-fleet apply {MAC1}" in out


def test_verify_factory_exception_fails_device_not_crash(capsys):
    def exploding_factory(mac):
        raise RuntimeError("factory boom")

    clock = FakeClock()
    code, results = asyncio.run(run_update(
        targets=[MAC1], inventory=inv(), release=RELEASE, check=False, force=False,
        update_fn=FakeUpdate([outcome("flashed")]), make_client=exploding_factory,
        check_fn=_converged, verify_deadline_s=10.0, poll_pause_s=5.0,
        clock=clock.now, sleep=clock.sleep))
    assert code == 1 and results[0].status == "failed"


async def _boom(desired, make_client):
    raise RuntimeError("profile read exploded")


def test_profile_check_exception_advisory(capsys):
    code, results, upd, counter = run(
        [MAC1], [outcome("flashed")], check_fn=_boom)
    captured = capsys.readouterr()
    assert code == 0 and results[0].status == "flashed"
    assert "profile:" in captured.out + captured.err
