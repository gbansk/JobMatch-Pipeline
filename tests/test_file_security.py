import json

import pytest

import file_security


def test_write_private_json_replaces_existing_file_atomically(tmp_path):
    target = tmp_path / "report_data.json"
    target.write_text(json.dumps({"old": True}), encoding="utf-8")

    file_security.write_private_json(target, {"new": True})

    assert json.loads(target.read_text(encoding="utf-8")) == {"new": True}
    assert not list(tmp_path.glob(".report_data.json.*"))


def test_write_private_json_preserves_existing_file_when_serialization_fails(
    monkeypatch, tmp_path
):
    target = tmp_path / "report_data.json"
    target.write_text(json.dumps({"old": True}), encoding="utf-8")

    def fail_dump(*args, **kwargs):
        raise ValueError("cannot serialize")

    monkeypatch.setattr(file_security.json, "dump", fail_dump)

    with pytest.raises(ValueError, match="cannot serialize"):
        file_security.write_private_json(target, {"new": True})

    assert json.loads(target.read_text(encoding="utf-8")) == {"old": True}
    assert not list(tmp_path.glob(".report_data.json.*"))
