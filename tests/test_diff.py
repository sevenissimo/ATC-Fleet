from atc_fleet.diff import deep_diff, render_diff

SECRET = "00112233445566778899aabbccddeeff"


def test_only_changed_leaves_reported():
    cur = {"device_config": {"a": 1, "b": 2}, "comfort": {"temp_lo_c": 21.0}}
    des = {"device_config": {"a": 1, "b": 3}, "comfort": {"temp_lo_c": 21.0}}
    entries = deep_diff(cur, des)
    assert [(e.path, e.kind) for e in entries] == [("device_config.b", "drift")]


def test_missing_in_current_is_drift():
    entries = deep_diff({}, {"comfort": {"temp_lo_c": 21.0}})
    assert entries[0].kind == "drift" and entries[0].path == "comfort.temp_lo_c"


def test_secret_compare_never_exposes_value():
    cur = {"secrets": {"bthome_bindkey": SECRET}}
    same = deep_diff(cur, {"secrets": {"bthome_bindkey": SECRET}}, secret_paths={"secrets"})
    assert [(e.kind, e.current, e.desired) for e in same] == [("secret-match", "matches", "matches")]
    diff = deep_diff(cur, {"secrets": {"bthome_bindkey": "ff" * 16}}, secret_paths={"secrets"})
    assert diff[0].kind == "secret-differ"
    missing = deep_diff({}, {"secrets": {"bthome_bindkey": SECRET}}, secret_paths={"secrets"})
    assert missing[0].kind == "secret-missing"
    for e in same + diff + missing:
        assert SECRET not in (str(e.current) + str(e.desired))
        assert SECRET not in render_diff([e])


def test_render_diff_shows_values_for_non_secret():
    entries = deep_diff({"a": 1}, {"a": 2})
    text = render_diff(entries)
    assert "a" in text and "1" in text and "2" in text
