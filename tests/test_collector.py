import json
from pathlib import Path

import pytest

from automation.collector import CollectorError, SamplePostCollector, load_sample_posts


def test_load_default_sample_posts() -> None:
    posts = load_sample_posts()
    assert len(posts) >= 10
    assert all(post.is_fictional is True for post in posts)


def test_missing_file_raises_collector_error(tmp_path: Path) -> None:
    missing = tmp_path / "does_not_exist.json"
    with pytest.raises(CollectorError, match="not found"):
        load_sample_posts(missing)


def test_invalid_json_raises_collector_error(tmp_path: Path) -> None:
    bad_file = tmp_path / "bad.json"
    bad_file.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(CollectorError, match="Invalid JSON"):
        load_sample_posts(bad_file)


def test_non_list_root_raises_collector_error(tmp_path: Path) -> None:
    obj_file = tmp_path / "obj.json"
    obj_file.write_text(json.dumps({"post_id": "1"}), encoding="utf-8")
    with pytest.raises(CollectorError, match="JSON array"):
        load_sample_posts(obj_file)


def test_skip_invalid_records_when_enabled(tmp_path: Path) -> None:
    mixed_file = tmp_path / "mixed.json"
    mixed_file.write_text(
        json.dumps([
            {"post_id": "valid-1", "content": "Java C2C role", "is_fictional": True},
            {"post_id": "", "content": "Missing id"},
            "not-a-dict",
        ]),
        encoding="utf-8",
    )

    with pytest.raises(CollectorError):
        SamplePostCollector(mixed_file, skip_invalid=False).collect()

    posts = SamplePostCollector(mixed_file, skip_invalid=True).collect()
    assert len(posts) == 1
    assert posts[0].post_id == "valid-1"
