from xml.etree import ElementTree

from ai_tools_website.v1 import sitemap_builder
from ai_tools_website.v1.sitemap_builder import build_sitemaps
from ai_tools_website.v1.sitemap_builder import fetch_sitemap
from ai_tools_website.v1.sitemap_builder import publish_sitemaps


def _example_tools_dataset():
    return {
        "last_updated": "2025-10-10T12:00:00+00:00",
        "tools": [
            {
                "id": "tool-1",
                "name": "Example Tool",
                "slug": "example-tool",
                "category": "Developer Tools",
                "discovered_at": "2025-09-15T00:00:00+00:00",
                "last_reviewed_at": "2025-10-09T00:00:00+00:00",
                "last_enhanced_at": "2025-10-08T00:00:00+00:00",
                "last_indexed_at": "2025-10-09T00:00:00+00:00",
                "action": "keep",
                "comparisons": {
                    "example_tool_vs_other_tool": {
                        "slug": "example-tool-vs-other-tool",
                        "last_generated_at": "2025-10-07T00:00:00+00:00",
                    }
                },
            },
            {
                "id": "tool-2",
                "name": "Noindex Tool",
                "slug": "noindex-tool",
                "category": "Shadow Tools",
                "action": "noindex",
                "last_reviewed_at": "2025-10-10T00:00:00+00:00",
            },
            {
                "id": "tool-3",
                "name": "Deleted Tool",
                "slug": "deleted-tool",
                "category": "Shadow Tools",
                "action": "delete",
                "last_reviewed_at": "2025-10-10T00:00:00+00:00",
            },
        ],
        "category_metadata": {
            "developer-tools": {
                "name": "Developer Tools",
                "slug": "developer-tools",
                "last_rebuilt_at": "2025-10-09T00:00:00+00:00",
            },
            "shadow-tools": {
                "name": "Shadow Tools",
                "slug": "shadow-tools",
                "last_rebuilt_at": "2025-10-10T00:00:00+00:00",
            },
        },
    }


def test_build_sitemaps_produces_expected_sections():
    data = _example_tools_dataset()
    base_url = "https://example.com/aitools"

    sitemaps = build_sitemaps(data, base_url)

    assert "sitemap-index.xml" in sitemaps
    assert "sitemap-tools.xml" in sitemaps
    assert "sitemap-categories.xml" in sitemaps

    index_root = ElementTree.fromstring(sitemaps["sitemap-index.xml"])
    sitemap_locs = {elem.findtext("{http://www.sitemaps.org/schemas/sitemap/0.9}loc") for elem in index_root}
    assert f"{base_url}/sitemaps/sitemap-tools.xml" in sitemap_locs
    assert f"{base_url}/sitemaps/sitemap-comparisons.xml" not in sitemap_locs

    tools_root = ElementTree.fromstring(sitemaps["sitemap-tools.xml"])
    tool_entries = {
        elem.findtext("{http://www.sitemaps.org/schemas/sitemap/0.9}loc"): elem.findtext(
            "{http://www.sitemaps.org/schemas/sitemap/0.9}lastmod"
        )
        for elem in tools_root
    }
    tool_locs = set(tool_entries)
    assert f"{base_url}/tools/example-tool" in tool_locs
    assert f"{base_url}/tools/noindex-tool" not in tool_locs
    assert f"{base_url}/tools/deleted-tool" not in tool_locs
    assert tool_entries[f"{base_url}/tools/example-tool"] == "2025-10-08"

    categories_root = ElementTree.fromstring(sitemaps["sitemap-categories.xml"])
    category_entries = {
        elem.findtext("{http://www.sitemaps.org/schemas/sitemap/0.9}loc"): elem.findtext(
            "{http://www.sitemaps.org/schemas/sitemap/0.9}lastmod"
        )
        for elem in categories_root
    }
    category_locs = set(category_entries)
    assert f"{base_url}/category/developer-tools" in category_locs
    assert f"{base_url}/category/shadow-tools" not in category_locs
    assert category_entries[f"{base_url}/category/developer-tools"] == "2025-10-08"

    static_root = ElementTree.fromstring(sitemaps["sitemap-static.xml"])
    static_entries = {
        elem.findtext("{http://www.sitemaps.org/schemas/sitemap/0.9}loc"): elem.findtext(
            "{http://www.sitemaps.org/schemas/sitemap/0.9}lastmod"
        )
        for elem in static_root
    }
    assert static_entries[base_url] == "2025-10-08"
    assert f"{base_url}/comparisons" not in static_entries


def test_publish_sitemaps_writes_files_below_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setattr(sitemap_builder, "load_tools", lambda: _example_tools_dataset())
    base_url = "https://example.com/aitools"

    sitemaps = publish_sitemaps(base_url)

    for filename, content in sitemaps.items():
        path = tmp_path / "sitemaps" / filename
        assert path.read_bytes() == content
        assert path.stat().st_mode & 0o777 == 0o644
    assert fetch_sitemap("sitemap-index.xml") == sitemaps["sitemap-index.xml"].decode("utf-8")
    assert fetch_sitemap("missing.xml") is None
