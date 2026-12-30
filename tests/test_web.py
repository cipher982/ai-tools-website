"""Tests for web routes and middleware."""

import os

# Set BASE_PATH before importing web module (must happen before import)
os.environ["BASE_PATH"] = "/aitools"

import pytest  # noqa: E402
from fastcore.xml import to_xml  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from ai_tools_website.v1 import web as web_module  # noqa: E402
from ai_tools_website.v1.web import app  # noqa: E402
from ai_tools_website.v1.web import get_canonical_url  # noqa: E402


@pytest.fixture
def editorial_dataset():
    return {
        "tools": [
            {
                "id": "keep-1",
                "name": "Visible Tool",
                "slug": "visible-tool",
                "category": "Developer Tools",
                "description": "A legitimate tool that should stay public.",
                "url": "https://example.com/visible-tool",
                "action": "keep",
                "editorial": {
                    "action": "keep",
                    "why": "This is a credible builder tool with a clear use case.",
                    "ideal_user": "Developers who want a practical workflow helper.",
                    "not_for": "People looking for a fully managed non-technical app.",
                    "decision_value": ["Clear workflow fit", "Practical builder value"],
                    "page_angle": "A pragmatic AI workflow tool for developers.",
                    "comparison_candidates": ["Aider", "Claude Code"],
                },
                "comparisons": {
                    "visible_tool_vs_other_tool": {
                        "slug": "visible-tool-vs-other-tool",
                        "title": "Visible Tool vs Other Tool",
                        "meta_description": "Visible comparison.",
                    }
                },
            },
            {
                "id": "noindex-1",
                "name": "Quiet Tool",
                "slug": "quiet-tool",
                "category": "Developer Tools",
                "description": "A real tool that should remain public but unlisted.",
                "url": "https://example.com/quiet-tool",
                "action": "noindex",
                "comparisons": {
                    "quiet_tool_vs_other_tool": {
                        "slug": "quiet-tool-vs-other-tool",
                        "title": "Quiet Tool vs Other Tool",
                        "meta_description": "Quiet comparison.",
                    }
                },
            },
            {
                "id": "delete-1",
                "name": "Deleted Tool",
                "slug": "deleted-tool",
                "category": "Developer Tools",
                "description": "This should not be publicly accessible.",
                "url": "https://example.com/deleted-tool",
                "action": "delete",
            },
            {
                "id": "review-1",
                "name": "Review Tool",
                "slug": "review-tool",
                "category": "Developer Tools",
                "description": "This should stay hidden until reviewed.",
                "url": "https://example.com/review-tool",
                "action": "needs_review",
            },
            {
                "id": "legacy-1",
                "name": "Legacy Tool",
                "slug": "legacy-tool",
                "category": "Workflow Tools",
                "description": "Legacy records should still default to keep.",
                "url": "https://example.com/legacy-tool",
            },
            {
                "id": "blocked-1",
                "name": "PrimeAIM",
                "slug": "primeaim",
                "category": "Gaming Tools",
                "description": "AI-powered aim assist for shooter games with ESP overlays.",
                "url": "https://example.com/primeaim",
            },
        ]
    }


@pytest.fixture
def editorial_client(monkeypatch, editorial_dataset):
    web_module.tools_cache.clear()
    monkeypatch.setattr(web_module, "load_tools", lambda: editorial_dataset)
    client = TestClient(app, raise_server_exceptions=False)
    yield client
    web_module.tools_cache.clear()


class TestCanonicalUrl:
    """Tests for the get_canonical_url helper function."""

    def test_canonical_url_root(self):
        """Root path returns base URL without trailing slash."""
        result = get_canonical_url()
        assert result == "https://drose.io/aitools"

    def test_canonical_url_root_explicit(self):
        """Explicit root path returns base URL."""
        result = get_canonical_url("/")
        assert result == "https://drose.io/aitools"

    def test_canonical_url_with_path(self):
        """Path is appended correctly."""
        result = get_canonical_url("tools/chatgpt")
        assert result == "https://drose.io/aitools/tools/chatgpt"

    def test_canonical_url_strips_leading_slash(self):
        """Leading slash in path is handled."""
        result = get_canonical_url("/tools/chatgpt")
        assert result == "https://drose.io/aitools/tools/chatgpt"


class TestTrailingSlashMiddleware:
    """Tests for the trailing slash redirect middleware."""

    @pytest.fixture
    def client(self, monkeypatch):
        """Create a test client for the app."""
        web_module.tools_cache.clear()
        monkeypatch.setattr(web_module, "load_tools", lambda: {"tools": []})
        return TestClient(app, raise_server_exceptions=False)

    def test_trailing_slash_redirects(self, client):
        """Trailing slash URLs should redirect to non-trailing-slash."""
        # Use follow_redirects=False to capture the redirect
        response = client.get("/tools/chatgpt/", follow_redirects=False)
        assert response.status_code == 308
        # Should include BASE_PATH in redirect location
        assert "/aitools/tools/chatgpt" in response.headers["location"]

    def test_non_trailing_slash_passes_through(self, client):
        """Non-trailing-slash URLs should pass through to router."""
        # This will 404 since we don't have real data, but it shouldn't redirect
        response = client.get("/tools/chatgpt", follow_redirects=False)
        # Should be 404 (tool not found) or 200, not 308
        assert response.status_code != 308

    def test_root_path_no_redirect(self, client):
        """Root path should not trigger trailing-slash redirect."""
        response = client.get("/", follow_redirects=False)
        # Should be 200, not redirect
        assert response.status_code == 200


class TestRoutes:
    """Tests for web routes."""

    @pytest.fixture
    def client(self, monkeypatch):
        """Create a test client for the app."""
        web_module.tools_cache.clear()
        monkeypatch.setattr(web_module, "load_tools", lambda: {"tools": []})
        return TestClient(app, raise_server_exceptions=False)

    def test_homepage_returns_200(self, client):
        """Homepage should return 200."""
        response = client.get("/")
        assert response.status_code == 200
        assert "AI Tools Directory" in response.text

    def test_homepage_has_canonical_link(self, client):
        """Homepage should have canonical link tag."""
        response = client.get("/")
        assert 'rel="canonical"' in response.text
        assert "https://drose.io/aitools" in response.text

    def test_homepage_has_visible_creator_and_structured_identity(self, editorial_client):
        response = editorial_client.get("/")
        assert "Curated by" in response.text
        assert response.text.count('data-umami-event="identity_link_click"') == 4
        assert 'data-umami-event-source="ai_tools"' in response.text
        assert 'data-umami-event-destination="drose_home"' in response.text
        assert 'data-umami-event-destination="github_profile"' in response.text
        assert "David W. Rose" in response.text
        assert "cipher982" in response.text
        assert '"creator"' in response.text
        assert "https://github.com/cipher982" in response.text

    def test_llms_txt_is_plain_text_and_links_canonical_pages(self, editorial_client):
        response = editorial_client.get("/llms.txt")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/plain")
        assert response.text.startswith("# AI Tools Directory")
        assert "https://drose.io/aitools/sitemap.xml" in response.text

    def test_comparisons_hub_returns_200(self, client):
        """Comparisons hub should be retired."""
        response = client.get("/comparisons")
        assert response.status_code == 410
        assert "Comparisons Retired" in response.text

    def test_comparisons_hub_has_canonical_link(self, client):
        """Retired comparisons hub should stay noindex."""
        response = client.get("/comparisons")
        assert response.status_code == 410
        assert 'content="noindex, follow"' in response.text

    def test_health_endpoint(self, client):
        """Health endpoint should return ok."""
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}

    def test_umami_scripts_send_drose_aggregate_identify(self, monkeypatch):
        """Dual tracking includes direct identify for the drose aggregate site."""
        monkeypatch.setattr(web_module, "UMAMI_WEBSITE_ID", "aitools-site")
        monkeypatch.setattr(web_module, "UMAMI_DROSE_ID", "drose-site")
        monkeypatch.setattr(web_module, "UMAMI_SCRIPT_SRC", "https://analytics.drose.io/script.js")
        monkeypatch.setattr(web_module, "UMAMI_DOMAINS", "drose.io")
        monkeypatch.setattr(web_module, "UMAMI_TAG", "prod")

        html = "".join(to_xml(script) for script in web_module.umami_scripts())

        assert "drose.visitor_id" in html
        assert "context_source" in html
        assert "x-umami-cache" in html
        assert "https://analytics.drose.io/api/send" in html
        assert 'var websiteId = "drose-site"' in html
        assert 'data-website-id="aitools-site"' in html
        assert 'data-website-id="drose-site"' in html
        assert html.index("drose.visitor_id") < html.index('data-website-id="aitools-site"')


class TestEditorialVisibility:
    def test_homepage_shows_only_indexable_tools(self, editorial_client):
        response = editorial_client.get("/")
        assert response.status_code == 200
        assert "Visible Tool" in response.text
        assert "Legacy Tool" in response.text
        assert "Quiet Tool" not in response.text
        assert "Deleted Tool" not in response.text
        assert "Review Tool" not in response.text
        assert "PrimeAIM" not in response.text

    def test_category_page_hides_noindex_and_hidden_tools(self, editorial_client):
        response = editorial_client.get("/category/developer-tools")
        assert response.status_code == 200
        assert "Visible Tool" in response.text
        assert "Quiet Tool" not in response.text
        assert "Deleted Tool" not in response.text
        assert "Review Tool" not in response.text

    def test_tool_page_renders_editorial_summary_when_present(self, editorial_client):
        response = editorial_client.get("/tools/visible-tool")
        assert response.status_code == 200
        assert "Key Information" in response.text
        assert "Structured Metrics" in response.text
        assert "Visit official website" in response.text

    def test_tool_page_omits_editorial_summary_for_legacy_records(self, editorial_client):
        response = editorial_client.get("/tools/legacy-tool")
        assert response.status_code == 200
        assert "Quick Take" not in response.text
        assert "Key Information" in response.text

    def test_noindex_tool_page_stays_public_with_noindex_meta(self, editorial_client):
        response = editorial_client.get("/tools/quiet-tool")
        assert response.status_code == 200
        assert 'content="noindex,follow"' in response.text
        assert "Quiet Tool | AI Developer Tools Tool" in response.text

    def test_deleted_tool_page_returns_404(self, editorial_client):
        response = editorial_client.get("/tools/deleted-tool")
        assert response.status_code == 404

    def test_needs_review_tool_page_returns_404(self, editorial_client):
        response = editorial_client.get("/tools/review-tool")
        assert response.status_code == 404

    def test_policy_blocked_tool_page_returns_404(self, editorial_client):
        response = editorial_client.get("/tools/primeaim")
        assert response.status_code == 404

    def test_comparisons_hub_hides_unlisted_tool_comparisons(self, editorial_client):
        response = editorial_client.get("/comparisons")
        assert response.status_code == 410
        assert "Comparisons Retired" in response.text

    def test_comparison_page_is_noindex(self, editorial_client):
        response = editorial_client.get("/compare/visible-tool-vs-other-tool")
        assert response.status_code == 410
        assert 'content="noindex, follow"' in response.text


def test_sitemap_index_is_not_shadowed_by_static_files(monkeypatch):
    monkeypatch.setattr(web_module, "_fetch_local_sitemap", lambda filename: f"<sitemapindex>{filename}</sitemapindex>")

    response = TestClient(app).get("/sitemap.xml")

    assert response.status_code == 200
    assert "sitemap-index.xml" in response.text
