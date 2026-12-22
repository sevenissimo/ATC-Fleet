import json

from atc_fleet.version_check import VersionChecker, parse_latest


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def make_fetch(payload=b'{"version": 89, "betaver": 96}', fail=False):
    calls = []

    def fetch(url, timeout):
        calls.append((url, timeout))
        if fail:
            raise OSError("network down")
        return payload

    return fetch, calls


def test_parse_latest():
    assert parse_latest(b'{"version": 89, "betaver": 96}') == 89
    assert parse_latest(b"not json") is None
    assert parse_latest(b"{}") is None
    assert parse_latest(b'{"version": "x"}') is None


def test_fresh_cache_skips_fetch(tmp_path):
    cache = tmp_path / "firmware.json"
    cache.write_text(json.dumps({"version": 80, "fetched_at": 999_000.0}))
    fetch, calls = make_fetch()
    vc = VersionChecker(cache, fetch=fetch, now=Clock(1_000_000.0), ttl=86400)
    assert vc.latest() == 80
    assert calls == []


def test_stale_cache_refetches_and_rewrites(tmp_path):
    cache = tmp_path / "firmware.json"
    cache.write_text(json.dumps({"version": 80, "fetched_at": 0.0}))
    fetch, calls = make_fetch()
    vc = VersionChecker(cache, fetch=fetch, now=Clock(1_000_000.0), ttl=86400)
    assert vc.latest() == 89
    assert len(calls) == 1 and calls[0][1] == 5.0  # default timeout
    assert json.loads(cache.read_text())["version"] == 89
    # second call uses the fresh cache
    assert vc.latest() == 89
    assert len(calls) == 1


def test_fetch_failure_with_stale_cache_uses_stale(tmp_path):
    cache = tmp_path / "firmware.json"
    cache.write_text(json.dumps({"version": 80, "fetched_at": 0.0}))
    fetch, _ = make_fetch(fail=True)
    vc = VersionChecker(cache, fetch=fetch, now=Clock())
    assert vc.latest() == 80


def test_fetch_failure_without_cache_returns_none(tmp_path):
    fetch, _ = make_fetch(fail=True)
    vc = VersionChecker(tmp_path / "firmware.json", fetch=fetch, now=Clock())
    assert vc.latest() is None


def test_corrupt_cache_triggers_refetch(tmp_path):
    cache = tmp_path / "firmware.json"
    cache.write_text("{ not json !!!")
    fetch, calls = make_fetch()
    vc = VersionChecker(cache, fetch=fetch, now=Clock())
    assert vc.latest() == 89
    assert len(calls) == 1
    assert json.loads(cache.read_text())["version"] == 89


def test_insane_fetched_at_is_not_fresh(tmp_path):
    for bad_ts in (float("inf"), 2_000_000.0):  # Infinity and far-future
        cache = tmp_path / "firmware.json"
        cache.write_text(json.dumps({"version": 80, "fetched_at": bad_ts}))
        fetch, calls = make_fetch()
        vc = VersionChecker(cache, fetch=fetch, now=Clock(1_000_000.0), ttl=86400)
        assert vc.latest() == 89
        assert len(calls) == 1


def test_no_cache_path_fetch_only():
    fetch, calls = make_fetch()
    vc = VersionChecker(None, fetch=fetch, now=Clock())
    assert vc.latest() == 89
    assert len(calls) == 1
