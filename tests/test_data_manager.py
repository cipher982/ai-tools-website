from ai_tools_website.v1.data_manager import load_tools
from ai_tools_website.v1.data_manager import save_tools
from ai_tools_website.v1.storage import data_path
from ai_tools_website.v1.storage import read_json
from ai_tools_website.v1.storage import write_json


def _use_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))


def _sample_doc():
    return {
        "last_updated": "2026-03-01T00:00:00+00:00",
        "tools": [
            {
                "id": "tool-1",
                "name": "Example Tool",
                "slug": "example-tool",
                "description": "Original description.",
                "url": "https://example.com",
                "category": "Developer Tools",
            },
            {
                "id": "tool-2",
                "name": "Second Tool",
                "slug": "second-tool",
                "description": "Second description.",
                "url": "https://example.org",
                "category": "Developer Tools",
            },
        ],
    }


def test_load_tools_does_not_create_file_when_missing(tmp_path, monkeypatch):
    _use_data_dir(tmp_path, monkeypatch)

    loaded = load_tools()

    assert loaded["tools"] == []
    assert not (tmp_path / "tools.json").exists()


def test_save_tools_preserves_last_updated_when_content_is_unchanged(tmp_path, monkeypatch):
    _use_data_dir(tmp_path, monkeypatch)
    original = _sample_doc()
    write_json("tools.json", original)

    loaded = load_tools()
    save_tools(loaded)

    saved = read_json("tools.json", {})
    assert saved["tools"] == original["tools"]
    assert saved["last_updated"] == original["last_updated"]


def test_save_tools_updates_last_updated_when_content_changes(tmp_path, monkeypatch):
    _use_data_dir(tmp_path, monkeypatch)
    original = _sample_doc()
    write_json("tools.json", original)

    loaded = load_tools()
    loaded["tools"][0]["description"] = "Updated description."
    save_tools(loaded)

    saved = read_json("tools.json", {})
    assert saved["tools"][0]["description"] == "Updated description."
    assert saved["last_updated"] != original["last_updated"]


def test_save_tools_merges_concurrent_edits(tmp_path, monkeypatch):
    _use_data_dir(tmp_path, monkeypatch)
    original = _sample_doc()
    write_json("tools.json", original)

    loaded = load_tools()
    loaded["tools"][0]["description"] = "Our description."

    external = _sample_doc()
    external["tools"][1]["description"] = "Their description."
    write_json("tools.json", external)

    save_tools(loaded)

    saved = read_json("tools.json", {})
    by_id = {tool["id"]: tool for tool in saved["tools"]}
    assert by_id["tool-1"]["description"] == "Our description."
    assert by_id["tool-2"]["description"] == "Their description."


def test_write_json_is_atomic_and_world_readable(tmp_path, monkeypatch):
    _use_data_dir(tmp_path, monkeypatch)

    write_json("nested/example.json", {"ok": True})

    path = data_path("nested/example.json")
    assert read_json("nested/example.json", {}) == {"ok": True}
    assert path.stat().st_mode & 0o777 == 0o644
    assert [item.name for item in path.parent.iterdir()] == ["example.json"]
