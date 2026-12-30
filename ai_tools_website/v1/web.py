import asyncio
import copy
import json
import logging
import os
import re
import threading
import time
from datetime import datetime
from datetime import timezone
from pathlib import Path
from typing import Dict
from typing import List
from urllib.parse import urlsplit

from dotenv import load_dotenv
from fastcore.xml import to_xml
from fasthtml.common import H1
from fasthtml.common import H2
from fasthtml.common import H3
from fasthtml.common import H4
from fasthtml.common import H5
from fasthtml.common import A
from fasthtml.common import Body
from fasthtml.common import Code
from fasthtml.common import Div
from fasthtml.common import Head
from fasthtml.common import Html
from fasthtml.common import Input
from fasthtml.common import Li
from fasthtml.common import Link
from fasthtml.common import Meta
from fasthtml.common import P
from fasthtml.common import Pre
from fasthtml.common import Response
from fasthtml.common import Script
from fasthtml.common import Section
from fasthtml.common import Span
from fasthtml.common import Strong
from fasthtml.common import Style
from fasthtml.common import StyleX
from fasthtml.common import Title
from fasthtml.common import Ul
from fasthtml.fastapp import fast_app
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import RedirectResponse

from ai_tools_website.v1.cron_utils import calculate_next_run
from ai_tools_website.v1.cron_utils import get_cron_schedules
from ai_tools_website.v1.data_manager import load_tools
from ai_tools_website.v1.editorial import get_tool_noindex_status
from ai_tools_website.v1.editorial import is_indexable_tool
from ai_tools_website.v1.editorial import is_public_tool
from ai_tools_website.v1.logging_config import setup_logging
from ai_tools_website.v1.pipeline_analytics import calculate_health_score
from ai_tools_website.v1.pipeline_analytics import filter_outcome_metrics
from ai_tools_website.v1.pipeline_analytics import generate_insights
from ai_tools_website.v1.pipeline_analytics import get_contextual_summary
from ai_tools_website.v1.pipeline_analytics import render_progress_bar
from ai_tools_website.v1.pipeline_analytics import render_sparkline
from ai_tools_website.v1.pipeline_db import get_latest_pipeline_status
from ai_tools_website.v1.public_catalog import build_public_tool_record
from ai_tools_website.v1.public_catalog import category_sort_key
from ai_tools_website.v1.public_catalog import get_tool_summary
from ai_tools_website.v1.seo_utils import generate_breadcrumb_list
from ai_tools_website.v1.seo_utils import generate_category_slug
from ai_tools_website.v1.seo_utils import generate_meta_description
from ai_tools_website.v1.seo_utils import generate_meta_title
from ai_tools_website.v1.seo_utils import generate_product_schema
from ai_tools_website.v1.seo_utils import generate_tool_slug
from ai_tools_website.v1.sitemap_builder import SITEMAP_FILES
from ai_tools_website.v1.sitemap_builder import build_sitemaps
from ai_tools_website.v1.sitemap_builder import fetch_sitemap

load_dotenv()
setup_logging()

# Base path for subdirectory deployment
BASE_PATH = os.getenv("BASE_PATH", "").rstrip("/")

# Umami Analytics Configuration
UMAMI_WEBSITE_ID = os.getenv("UMAMI_WEBSITE_ID", "")
UMAMI_SCRIPT_SRC = os.getenv("UMAMI_SCRIPT_SRC", "https://analytics.drose.io/script.js")
UMAMI_DOMAINS = os.getenv("UMAMI_DOMAINS", "drose.io")
UMAMI_TAG = os.getenv("UMAMI_TAG", "prod")
UMAMI_DROSE_ID = os.getenv("UMAMI_DROSE_ID", "33e9b5a0-5fbf-474c-9d60-9bee34d577bd")

CREATOR_URL = "https://drose.io"
CREATOR_GITHUB_URL = "https://github.com/cipher982"
CREATOR_NAME = "David W. Rose"


def creator_schema() -> dict:
    """Return the stable creator identity shared by directory metadata."""
    return {
        "@type": "Person",
        "@id": f"{CREATOR_URL}/#person",
        "name": CREATOR_NAME,
        "alternateName": ["David Rose", "cipher982"],
        "url": CREATOR_URL,
        "sameAs": [CREATOR_GITHUB_URL, "https://www.linkedin.com/in/david-w-rose/"],
    }


def site_footer():
    """Visible ownership links for every public directory page."""

    def identity_attrs(destination: str) -> dict[str, str]:
        return {
            "data-umami-event": "identity_link_click",
            "data-umami-event-source": "ai_tools",
            "data-umami-event-placement": "footer",
            "data-umami-event-destination": destination,
        }

    return Div(
        "Curated by ",
        A(CREATOR_NAME, href=CREATOR_URL, rel="author me", **identity_attrs("drose_home")),
        " (",
        A("cipher982", href=CREATOR_GITHUB_URL, rel="me", **identity_attrs("github_profile")),
        "). ",
        A("GitHub", href=CREATOR_GITHUB_URL, **identity_attrs("github_profile")),
        " · ",
        A("About the curator", href=CREATOR_URL, **identity_attrs("drose_home")),
        _class="site-footer",
    )


# MinIO public endpoint for screenshots
MINIO_PUBLIC_URL = os.getenv("MINIO_PUBLIC_URL", "https://minio.drose.io")
MINIO_BUCKET_NAME = os.getenv("MINIO_BUCKET_NAME", "aitools")


def drose_aggregate_identify_script():
    """Send visitor context to the drose.io aggregate tracker.

    Umami exposes only one global `window.umami` helper, so dual-tracked pages
    cannot reliably call `identify()` for both the project and drose aggregate
    trackers. Post the aggregate identify payload directly to Umami instead.
    """
    if not UMAMI_DROSE_ID:
        return None

    api_url = f"{UMAMI_SCRIPT_SRC.rsplit('/', 1)[0]}/api/send"
    domains = [domain.strip() for domain in UMAMI_DOMAINS.split(",") if domain.strip()]
    script = f"""
(function () {{
  var sent = false;
  var websiteId = {json.dumps(UMAMI_DROSE_ID)};
  var apiUrl = {json.dumps(api_url)};
  var tag = {json.dumps(UMAMI_TAG or None)};
  var domains = {json.dumps(domains)};
  function domainAllowed() {{
    if (!domains.length) return true;
    for (var i = 0; i < domains.length; i++) {{
      if (location.hostname === domains[i]) return true;
    }}
    return false;
  }}
  function getVisitorId() {{
    try {{
      var key = "drose.visitor_id";
      var existing = localStorage.getItem(key);
      if (existing) return existing;
      var random = crypto && crypto.randomUUID
        ? crypto.randomUUID()
        : String(Date.now()) + Math.random().toString(36).slice(2);
      var id = "dv_" + random.replace(/[^a-zA-Z0-9]/g, "").slice(0, 47);
      localStorage.setItem(key, id);
      return id;
    }} catch (e) {{
      return undefined;
    }}
  }}
  function bucketViewport() {{
    var width = window.innerWidth || 0;
    if (width >= 1440) return "desktop_wide";
    if (width >= 1024) return "desktop";
    if (width >= 768) return "tablet";
    return "mobile";
  }}
  function bucketSource() {{
    var ref = document.referrer || "";
    var params = new URLSearchParams(location.search);
    var source = (params.get("utm_source") || "").toLowerCase();
    if (source) return source;
    if (!ref) return "direct";
    var host = "";
    try {{ host = new URL(ref).hostname.toLowerCase(); }} catch (e) {{}}
    if (/chatgpt|perplexity|claude|gemini|copilot/.test(host)) return "ai";
    if (/google|bing|duckduckgo|brave|yahoo|yandex|ecosia/.test(host)) return "search";
    if (/x\\.com|twitter|facebook|instagram|linkedin|reddit|threads|tiktok|bsky/.test(host)) return "social";
    if (/localhost|127\\.0\\.0\\.1|drose\\.local|ts\\.net/.test(host)) return "dev";
    return "other";
  }}
  function trafficQuality() {{
    var ua = navigator.userAgent || "";
    if (/HeadlessChrome|Playwright|Puppeteer|Selenium/i.test(ua)) return "headless_hint";
    if (/UptimeRobot|Pingdom|Better Stack|StatusCake|Healthchecks/i.test(ua)) return "monitor_hint";
    if (/localhost|127\\.0\\.0\\.1|\\.local$/.test(location.hostname)) return "dev";
    return "human";
  }}
  function landingPath() {{
    try {{
      if (!sessionStorage.getItem("drose.landing_path")) {{
        sessionStorage.setItem("drose.landing_path", location.pathname);
      }}
      return sessionStorage.getItem("drose.landing_path") || location.pathname;
    }} catch (e) {{
      return location.pathname;
    }}
  }}
  function externalReferrer() {{
    var ref = document.referrer || "";
    if (!ref) return "";
    try {{
      return new URL(ref).origin === location.origin ? "" : ref;
    }} catch (e) {{
      return ref;
    }}
  }}
  function send() {{
    if (sent || !domainAllowed() || typeof fetch !== "function") return;
    try {{
      var nav = navigator;
      var connection = nav.connection || nav.mozConnection || nav.webkitConnection;
      var visitorId = getVisitorId();
      var data = {{
        timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || "unknown",
        timezone_offset: new Date().getTimezoneOffset(),
        viewport: bucketViewport(),
        pixel_ratio: Math.round((window.devicePixelRatio || 1) * 100) / 100,
        touch: (nav.maxTouchPoints || 0) > 0,
        connection: connection && connection.effectiveType ? connection.effectiveType : "unknown",
        source_bucket: bucketSource(),
        traffic_quality: trafficQuality(),
        landing_path: landingPath(),
        context_source: "aitools"
      }};
      var payload = {{
        website: websiteId,
        screen: (screen.width || 0) + "x" + (screen.height || 0),
        language: nav.language,
        title: document.title,
        hostname: location.hostname,
        url: location.href,
        referrer: externalReferrer(),
        tag: tag || undefined,
        data: data
      }};
      if (visitorId) payload.id = visitorId;
      sent = true;
      fetch(apiUrl, {{
        keepalive: true,
        method: "POST",
        credentials: "omit",
        headers: {{ "Content-Type": "application/json", "x-umami-cache": "" }},
        body: JSON.stringify({{ type: "identify", payload: payload }})
      }}).catch(function () {{ sent = false; }});
    }} catch (e) {{}}
  }}
  send();
  try {{
    window.addEventListener("pageshow", send);
    document.addEventListener("visibilitychange", function () {{
      if (document.visibilityState === "visible") send();
    }});
  }} catch (e) {{}}
}})();
"""
    return Script(script)


def umami_scripts() -> list:
    """Generate Umami analytics scripts for dual tracking (project + drose.io aggregate).

    Returns empty list if UMAMI_WEBSITE_ID is not set (e.g., local dev).
    """
    if not UMAMI_WEBSITE_ID:
        return []

    recorder_src = UMAMI_SCRIPT_SRC.replace("script.js", "recorder.js")
    scripts = [
        # Direct aggregate identify for session_data on drose.io rollups.
        drose_aggregate_identify_script(),
        # Project-specific tracking
        Script(
            defer=True,
            src=UMAMI_SCRIPT_SRC,
            **{
                "data-website-id": UMAMI_WEBSITE_ID,
                "data-domains": UMAMI_DOMAINS,
                "data-tag": UMAMI_TAG,
                "data-performance": "true",
            },
        ),
        Script(
            defer=True,
            src=recorder_src,
            **{
                "data-website-id": UMAMI_WEBSITE_ID,
                "data-sample-rate": "1",
                "data-mask-level": "moderate",
                "data-max-duration": "1800000",
            },
        ),
        # Domain aggregate tracking (counts toward total drose.io traffic)
        Script(
            defer=True,
            src=UMAMI_SCRIPT_SRC,
            **{
                "data-website-id": UMAMI_DROSE_ID,
                "data-domains": UMAMI_DOMAINS,
                "data-tag": UMAMI_TAG,
                "data-performance": "true",
            },
        ),
    ]
    return [script for script in scripts if script is not None]


# Simple global cache
tools_cache: Dict = {}
TOOLS_REFRESH_TTL_SECONDS = 300
PIPELINE_STATUS_CACHE_TTL_SECONDS = 60
_tools_refresh_at: float | None = None
_tools_refresh_lock: asyncio.Lock | None = None
_tools_refresh_lock_loop: asyncio.AbstractEventLoop | None = None
_pipeline_status_cache: List[Dict] | None = None
_pipeline_status_cache_at: float | None = None
_pipeline_status_cache_lock = threading.Lock()
logger = logging.getLogger(__name__)
ALLOWED_SITEMAP_FILES = set(SITEMAP_FILES.keys()) | {"sitemap-index.xml"}


def _safe_json_ld(payload: object) -> str:
    """Serialize JSON-LD safely for embedding inside HTML script elements."""
    return json.dumps(payload).replace("<", r"\u003c")


def _safe_external_href(value: object) -> str | None:
    """Return an HTTP(S) external URL or None if scheme/host is invalid."""
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    parsed = urlsplit(raw)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return None
    return raw


def _get_tools_refresh_lock() -> asyncio.Lock:
    """Return an asyncio.Lock bound to the current running event loop."""
    global _tools_refresh_lock
    global _tools_refresh_lock_loop

    loop = asyncio.get_running_loop()
    if _tools_refresh_lock is None or _tools_refresh_lock_loop is not loop:
        _tools_refresh_lock = asyncio.Lock()
        _tools_refresh_lock_loop = loop
    return _tools_refresh_lock


def _build_tools_by_category() -> Dict:
    """Load tools from storage and group public records by category."""
    tools = load_tools()
    by_category = {}
    for raw_tool in tools["tools"]:
        tool = build_public_tool_record(raw_tool)
        if not is_public_tool(tool):
            continue
        category = tool.get("category", "Other")
        by_category.setdefault(category, []).append(tool)
    for category, category_tools in by_category.items():
        by_category[category] = sorted(category_tools, key=lambda tool: tool.get("name", "").lower())
    return by_category


class TrailingSlashMiddleware(BaseHTTPMiddleware):
    """Redirect trailing-slash URLs to non-trailing-slash with proper BASE_PATH.

    Starlette's default redirect_slashes doesn't know about BASE_PATH when
    behind a reverse proxy, causing redirects like /tools/foo/ -> /tools/foo
    instead of /aitools/tools/foo/ -> /aitools/tools/foo.
    """

    async def dispatch(self, request, call_next):
        path = request.url.path
        # Skip root path and paths without trailing slash
        if path != "/" and path.endswith("/"):
            stripped = path.strip("/")
            new_path = f"{BASE_PATH}/{stripped}" if stripped else f"{BASE_PATH}/"
            query = f"?{request.url.query}" if request.url.query else ""
            return RedirectResponse(url=f"{new_path}{query}", status_code=308)
        return await call_next(request)


def get_tools_by_category() -> Dict:
    """Get tools from cache, initialize if empty"""
    global _tools_refresh_at

    if not tools_cache:
        logger.info("Cache empty, loading tools from disk")
        by_category = _build_tools_by_category()
        tools_cache.update(by_category)
        _tools_refresh_at = time.monotonic()
        logger.info(f"Loaded {sum(len(tools) for tools in by_category.values())} tools into cache")
    return tools_cache


async def refresh_tools_background():
    """Background task to refresh tools cache with TTL and lock protection."""
    global _tools_refresh_at

    if tools_cache and _tools_refresh_at is not None:
        if (time.monotonic() - _tools_refresh_at) < TOOLS_REFRESH_TTL_SECONDS:
            return

    async with _get_tools_refresh_lock():
        if tools_cache and _tools_refresh_at is not None:
            if (time.monotonic() - _tools_refresh_at) < TOOLS_REFRESH_TTL_SECONDS:
                return

        logger.info("Starting background cache refresh")
        by_category = await asyncio.to_thread(_build_tools_by_category)
        tools_cache.clear()
        tools_cache.update(by_category)
        _tools_refresh_at = time.monotonic()
        logger.info(f"Background refresh complete, cached {sum(len(tools) for tools in by_category.values())} tools")


def url(path: str) -> str:
    """Prefix path with BASE_PATH for subdirectory deployment"""
    if not path.startswith("/"):
        path = f"/{path}"
    return f"{BASE_PATH}{path}"


def html_response(document, *, status_code: int = 200) -> Response:
    """Render a FastHTML document with an explicit HTTP status code."""
    return Response(to_xml(document), media_type="text/html", status_code=status_code)


def get_all_tools() -> list:
    """Get flat list of all tools"""
    tools_by_category = get_tools_by_category()
    all_tools = []
    for tools in tools_by_category.values():
        all_tools.extend(tools)
    return all_tools


def get_listed_tools_by_category() -> Dict:
    """Get tools that should appear in public listings."""
    listed_by_category = {}
    for category, tools in get_tools_by_category().items():
        listed = [tool for tool in tools if is_indexable_tool(tool)]
        if listed:
            listed_by_category[category] = listed
    return listed_by_category


def get_all_listed_tools() -> list:
    """Get flat list of tools that should appear in public listings."""
    all_tools = []
    for tools in get_listed_tools_by_category().values():
        all_tools.extend(tools)
    return all_tools


def get_tool_slug(tool: dict) -> str:
    """Get canonical tool slug from stored data with a safe fallback."""
    slug = tool.get("slug")
    if slug:
        return slug
    return generate_tool_slug(tool.get("name", ""))


# Legacy duplicate slugs (same-name, same-product records) collapsed onto a
# single canonical slug. Each maps legacy -> canonical so inbound links keep
# working; the duplicate records themselves are hidden in the catalog.
LEGACY_DUPLICATE_SLUG_REDIRECTS = {
    "aider-2": "aider",
    "boltdiy-2": "boltdiy",
    "boltdiy-3": "boltdiy",
    "github-spark-2": "github-spark",
    "github-spark-3": "github-spark",
    "github-spark-4": "github-spark",
    "github-spark-5": "github-spark",
    "github-spark-6": "github-spark",
    "gpt4all-2": "gpt4all",
    "gpt4all-web-search-beta-release-2": "gpt4all-web-search-beta-release",
    "kiln-2": "kiln",
    "openhands-3": "openhands",
    "smolagents-2": "smolagents",
    "yolov8-2": "yolov8",
}


def find_tool_by_slug(slug: str) -> dict:
    """Find tool by its generated slug"""
    all_tools = get_all_tools()
    for tool in all_tools:
        if get_tool_slug(tool) == slug:
            return tool
    return None


def get_tools_for_category(category_slug: str) -> list:
    """Get tools for a specific category by slug"""
    tools_by_category = get_listed_tools_by_category()
    for category, tools in tools_by_category.items():
        if generate_category_slug(category) == category_slug:
            return tools, category
    return [], None


def find_comparison_by_slug(slug: str) -> tuple[dict, str, str]:
    """Find comparison by its generated slug (tool1-vs-tool2)"""
    all_tools = get_all_tools()

    # Parse slug to extract tool names
    if "-vs-" not in slug:
        return None, None, None

    parts = slug.split("-vs-")
    if len(parts) != 2:
        return None, None, None

    tool1_slug, tool2_slug = parts

    # Convert slugs to the format used in DB keys (replace hyphens with underscores)
    tool1_key = tool1_slug.replace("-", "_")
    tool2_key = tool2_slug.replace("-", "_")

    # Search for comparisons in all tools
    for tool in all_tools:
        comparisons = tool.get("comparisons", {})
        for comp_key, comparison in comparisons.items():
            # Check if this comparison matches the slug (both directions)
            if comp_key == f"{tool1_key}_vs_{tool2_key}" or comp_key == f"{tool2_key}_vs_{tool1_key}":
                # Extract tool names from the comparison (fallback to parsing from key if opportunity is empty)
                opportunity = comparison.get("opportunity", {})
                tool1_name = opportunity.get("tool1", "")
                tool2_name = opportunity.get("tool2", "")

                # If opportunity is empty, try to extract from comparison title or generate from key
                if not tool1_name or not tool2_name:
                    title = comparison.get("title", "")
                    if " vs " in title:
                        parts = title.split(" vs ")
                        if len(parts) >= 2:
                            tool1_name = parts[0]
                            tool2_name = parts[1].split(":")[0]  # Remove subtitle after colon

                # Final fallback: generate from slug
                if not tool1_name or not tool2_name:
                    tool1_name = tool1_slug.replace("-", " ").title()
                    tool2_name = tool2_slug.replace("-", " ").title()

                return comparison, tool1_name, tool2_name

    return None, None, None


def get_all_comparisons() -> list:
    """Get all available comparisons across all tools"""
    all_tools = get_all_listed_tools()
    comparisons = []
    seen_keys = set()

    for tool in all_tools:
        tool_comparisons = tool.get("comparisons", {})
        for comp_key, comparison in tool_comparisons.items():
            if comp_key not in seen_keys:
                seen_keys.add(comp_key)

                # Extract metadata - try opportunity first, then fallback to title parsing
                opportunity = comparison.get("opportunity", {})
                tool1_name = opportunity.get("tool1", "")
                tool2_name = opportunity.get("tool2", "")

                # If opportunity is empty, try to extract from title
                if not tool1_name or not tool2_name:
                    title = comparison.get("title", "")
                    if " vs " in title:
                        parts = title.split(" vs ")
                        if len(parts) >= 2:
                            tool1_name = parts[0]
                            tool2_name = parts[1].split(":")[0]  # Remove subtitle after colon

                # Final fallback: extract from comparison key
                if not tool1_name or not tool2_name:
                    if "_vs_" in comp_key:
                        key_parts = comp_key.split("_vs_")
                        if len(key_parts) == 2:
                            tool1_name = key_parts[0].replace("_", " ").title()
                            tool2_name = key_parts[1].replace("_", " ").title()

                if tool1_name and tool2_name:
                    # Generate slug for the comparison
                    comp_slug = f"{generate_tool_slug(tool1_name)}-vs-{generate_tool_slug(tool2_name)}"

                    comparisons.append(
                        {
                            "slug": comp_slug,
                            "tool1_name": tool1_name,
                            "tool2_name": tool2_name,
                            "title": comparison.get("title", f"{tool1_name} vs {tool2_name}"),
                            "meta_description": comparison.get("meta_description", ""),
                            "last_updated": comparison.get("last_updated", ""),
                        }
                    )

    return comparisons


def get_base_url() -> str:
    """Get base URL for the site"""
    # For subdirectory deployment, construct from domain + base path
    return os.getenv("SERVICE_URL_WEB", f"https://drose.io{BASE_PATH}")


def get_canonical_url(path: str = "") -> str:
    """Generate canonical URL for a page path.

    Args:
        path: The page path without base path (e.g., "tools/chatgpt" or "category/development")

    Returns:
        Full canonical URL (e.g., "https://drose.io/aitools/tools/chatgpt")
    """
    base = get_base_url().rstrip("/")
    if not path or path == "/":
        return base
    # Ensure path doesn't have leading slash (we add it)
    path = path.lstrip("/")
    return f"{base}/{path}"


def render_editorial_summary(tool: dict) -> list:
    """Render the editorial decision layer when structured guidance exists."""
    editorial = tool.get("editorial")
    if not isinstance(editorial, dict):
        return []

    why = editorial.get("why")
    ideal_user = editorial.get("ideal_user")
    not_for = editorial.get("not_for")
    decision_value = [item for item in editorial.get("decision_value") or [] if item]
    page_angle = editorial.get("page_angle")
    comparison_candidates = [item for item in editorial.get("comparison_candidates") or [] if item]

    if not any([why, ideal_user, not_for, decision_value, page_angle, comparison_candidates]):
        return []

    blocks = [H2("Quick Take")]
    if page_angle:
        blocks.append(P(*linkify_text(page_angle)))
    if why and why != page_angle:
        blocks.append(P(*linkify_text(why)))

    summary_items = []
    if ideal_user:
        summary_items.append(Li(Strong("Best for: "), ideal_user))
    if not_for:
        summary_items.append(Li(Strong("Skip if: "), not_for))
    if summary_items:
        blocks.append(Ul(*summary_items))

    if decision_value:
        blocks.append(H3("Why Choose It"))
        blocks.append(Ul(*[Li(item) for item in decision_value]))

    if comparison_candidates:
        blocks.append(H3("Consider Instead"))
        blocks.append(Ul(*[Li(candidate) for candidate in comparison_candidates]))

    return blocks


def render_tool_sections(tool: dict) -> list:
    """Create enhanced content blocks for a tool detail page.

    Uses V2 content if available, otherwise falls back to V1.
    """
    # Check for V2 content first
    if tool.get("enhanced_content_v2"):
        return render_tool_sections_v2(tool)

    # Fall back to V1 content
    enhanced = tool.get("enhanced_content") or {}
    blocks = []

    overview = enhanced.get("overview")
    if overview and overview.get("body"):
        blocks.append(H2(overview.get("heading", "Overview")))
        blocks.append(P(*linkify_text(overview["body"])))
    else:
        blocks.append(H2("Overview"))
        blocks.append(P(*linkify_text(tool.get("description", ""))))

    features = enhanced.get("key_features") or {}
    feature_items = features.get("items") or []
    if feature_items:
        blocks.append(H3(features.get("heading", "Key Features")))
        blocks.append(Ul(*[Li(item) for item in feature_items]))

    use_cases = enhanced.get("use_cases") or {}
    use_case_items = use_cases.get("items") or []
    if use_case_items:
        blocks.append(H3(use_cases.get("heading", "Ideal Use Cases")))
        blocks.append(Ul(*[Li(item) for item in use_case_items]))

    getting_started = enhanced.get("getting_started") or {}
    steps = getting_started.get("steps") or []
    if steps:
        blocks.append(H3(getting_started.get("heading", "Getting Started")))
        blocks.append(Ul(*[Li(step) for step in steps]))

    pricing = enhanced.get("pricing") or {}
    if pricing.get("details"):
        blocks.append(H3(pricing.get("heading", "Pricing")))
        blocks.append(P(*linkify_text(pricing["details"])))

    limitations = enhanced.get("limitations") or {}
    limitation_items = limitations.get("items") or []
    if limitation_items:
        blocks.append(H3(limitations.get("heading", "Limitations")))
        blocks.append(Ul(*[Li(item) for item in limitation_items]))

    return blocks


def linkify_text(text: str) -> list:
    """Convert URLs in text to clickable A tags for FastHTML.

    Returns a list of strings and A components.
    """
    if not text or not isinstance(text, str):
        return [text]

    # Match greedily until whitespace or common closing delimiters
    url_pattern = re.compile(r'https?://[^\s<>"]+')

    parts = []
    last_idx = 0
    for match in url_pattern.finditer(text):
        # Add text before match
        if match.start() > last_idx:
            parts.append(text[last_idx : match.start()])

        raw_url = match.group(0)

        # Heuristic: strip trailing punctuation that's likely part of the sentence
        clean_url = raw_url
        stripped_suffix = ""

        while clean_url:
            last_char = clean_url[-1]
            if last_char in ".,!?;:)":
                # Special case: closing parenthesis is kept if it matches an opening one in the URL
                if last_char == ")" and clean_url.count("(") > clean_url.count(")") - 1:
                    break
                stripped_suffix = last_char + stripped_suffix
                clean_url = clean_url[:-1]
            else:
                break

        # Add A tag
        parts.append(A(clean_url, href=clean_url, target="_blank", rel="noopener noreferrer"))
        if stripped_suffix:
            parts.append(stripped_suffix)

        last_idx = match.end()

    # Add remaining text
    if last_idx < len(text):
        parts.append(text[last_idx:])

    return parts


def render_tool_sections_v2(tool: dict) -> list:
    """Create variable content blocks based on enhanced_content_v2 structure.

    V2 content has:
    - Variable sections based on tool type
    - Real metrics from external APIs (GitHub, HuggingFace, etc.)
    - Sections only rendered when data is available
    """
    enhanced = tool.get("enhanced_content_v2") or {}
    blocks = []

    # Add noindex meta hint if tier is noindex (handled in page wrapper)
    # This is informational - actual meta tag added in tool_detail_page

    # === Overview Section (always present) ===
    overview = enhanced.get("overview", {})
    if isinstance(overview, dict) and overview.get("body"):
        blocks.append(H2("Overview"))
        blocks.append(P(*linkify_text(overview["body"])))
    elif isinstance(overview, str) and overview:
        blocks.append(H2("Overview"))
        blocks.append(P(*linkify_text(overview)))
    else:
        # Fallback to tool description
        desc = tool.get("description", "")
        if desc:
            blocks.append(H2("Overview"))
            blocks.append(P(*linkify_text(desc)))

    # === GitHub Stats Section (for open source tools) ===
    github_stats = enhanced.get("github_stats")
    if github_stats and github_stats.get("stars"):
        blocks.append(H3("GitHub Statistics"))
        stats_items = []
        if github_stats.get("stars"):
            stats_items.append(Li(Strong("Stars: "), f"{github_stats['stars']:,}"))
        if github_stats.get("forks"):
            stats_items.append(Li(Strong("Forks: "), f"{github_stats['forks']:,}"))
        if github_stats.get("contributors"):
            stats_items.append(Li(Strong("Contributors: "), str(github_stats["contributors"])))
        if github_stats.get("license"):
            stats_items.append(Li(Strong("License: "), github_stats["license"]))
        if github_stats.get("language"):
            stats_items.append(Li(Strong("Primary Language: "), github_stats["language"]))
        if github_stats.get("last_commit"):
            stats_items.append(Li(Strong("Last Updated: "), github_stats["last_commit"]))
        if github_stats.get("latest_release"):
            stats_items.append(Li(Strong("Latest Release: "), github_stats["latest_release"]))
        if stats_items:
            blocks.append(Ul(*stats_items))

        # GitHub analysis text if available
        github_analysis = enhanced.get("github_analysis", {})
        if isinstance(github_analysis, dict) and github_analysis.get("body"):
            blocks.append(P(*linkify_text(github_analysis["body"])))

    # === HuggingFace Stats Section (for ML models) ===
    hf_stats = enhanced.get("huggingface_stats")
    if hf_stats and (hf_stats.get("downloads") or hf_stats.get("likes")):
        blocks.append(H3("Model Statistics"))
        stats_items = []
        if hf_stats.get("downloads"):
            stats_items.append(Li(Strong("Downloads: "), f"{hf_stats['downloads']:,}"))
        if hf_stats.get("likes"):
            stats_items.append(Li(Strong("Likes: "), str(hf_stats["likes"])))
        if hf_stats.get("pipeline_tag"):
            stats_items.append(Li(Strong("Pipeline: "), hf_stats["pipeline_tag"]))
        if hf_stats.get("parameters"):
            stats_items.append(Li(Strong("Parameters: "), hf_stats["parameters"]))
        if stats_items:
            blocks.append(Ul(*stats_items))

        # Model card details
        model_card = hf_stats.get("model_card", {})
        if model_card:
            if model_card.get("license"):
                blocks.append(P(Strong("License: "), model_card["license"]))

    # === Model Details Section (for ML models) ===
    model_details = enhanced.get("model_details", {})
    if isinstance(model_details, dict) and model_details.get("body"):
        blocks.append(H3("Model Details"))
        blocks.append(P(*linkify_text(model_details["body"])))

    # === Installation Section ===
    installation = enhanced.get("installation", {})
    if installation and installation.get("commands"):
        blocks.append(H3("Installation"))
        pkg_manager = installation.get("package_manager", "")
        if pkg_manager:
            blocks.append(P(f"Install via {pkg_manager}:"))
        for cmd in installation["commands"]:
            blocks.append(Pre(Code(cmd)))

    # === Key Features Section ===
    features = enhanced.get("key_features", {})
    if isinstance(features, dict):
        feature_items = features.get("items") or []
    elif isinstance(features, list):
        feature_items = features
    else:
        feature_items = []
    if feature_items:
        blocks.append(H3("Key Features"))
        blocks.append(Ul(*[Li(item) for item in feature_items]))

    # === Use Cases Section ===
    use_cases = enhanced.get("use_cases", {})
    if isinstance(use_cases, dict):
        use_case_items = use_cases.get("items") or []
    elif isinstance(use_cases, list):
        use_case_items = use_cases
    else:
        use_case_items = []
    if use_case_items:
        blocks.append(H3("Use Cases"))
        blocks.append(Ul(*[Li(item) for item in use_case_items]))

    # === Code Examples Section ===
    code_example = enhanced.get("code_example", {})
    if code_example and code_example.get("code"):
        blocks.append(H3("Example Usage"))
        lang = code_example.get("language", "python")
        blocks.append(P(f"Example ({lang}):"))
        blocks.append(Pre(Code(code_example["code"])))

    code_examples = enhanced.get("code_examples", {})
    if code_examples:
        blocks.append(H3("Code Examples"))
        for lang, code in code_examples.items():
            if code:
                blocks.append(H4(lang.capitalize()))
                blocks.append(Pre(Code(code)))

    # === API Overview Section ===
    api_overview = enhanced.get("api_overview", {})
    if api_overview:
        blocks.append(H3("API Overview"))
        api_items = []
        if api_overview.get("auth_method"):
            api_items.append(Li(Strong("Authentication: "), api_overview["auth_method"]))
        if api_overview.get("base_url"):
            api_items.append(Li(Strong("Base URL: "), Code(api_overview["base_url"])))
        if api_overview.get("rate_limits"):
            api_items.append(Li(Strong("Rate Limits: "), api_overview["rate_limits"]))
        if api_items:
            blocks.append(Ul(*api_items))

    # === Pricing Section ===
    pricing = enhanced.get("pricing", {})
    if pricing:
        # Check if it's detailed tier pricing or summary
        if pricing.get("tiers"):
            blocks.append(H3("Pricing"))
            for tier_info in pricing["tiers"]:
                tier_name = tier_info.get("name", "Plan")
                price = tier_info.get("price", "")
                blocks.append(H4(f"{tier_name}: {price}"))
                tier_features = tier_info.get("features", [])
                if tier_features:
                    blocks.append(Ul(*[Li(f) for f in tier_features]))
            if pricing.get("notes"):
                blocks.append(P(*linkify_text(pricing["notes"])))
        elif pricing.get("summary"):
            blocks.append(H3("Pricing"))
            blocks.append(P(*linkify_text(pricing["summary"])))

    # === Benchmarks Section ===
    benchmarks = enhanced.get("benchmarks", {})
    if benchmarks and benchmarks.get("metrics"):
        blocks.append(H3("Benchmarks"))
        for metric in benchmarks["metrics"]:
            metric_name = metric.get("name", "")
            metric_value = metric.get("value", "")
            metric_source = metric.get("source", "")
            if metric_name and metric_value:
                text = f"{metric_name}: {metric_value}"
                if metric_source:
                    text += f" (Source: {metric_source})"
                blocks.append(P(*linkify_text(text)))

    # === Alternatives Section ===
    alternatives = enhanced.get("alternatives", {})
    if alternatives and alternatives.get("tools"):
        blocks.append(H3("Alternatives"))
        blocks.append(Ul(*[Li(alt) for alt in alternatives["tools"]]))
        if alternatives.get("comparison_notes"):
            blocks.append(P(alternatives["comparison_notes"]))

    # === Community Section ===
    community = enhanced.get("community", {})
    if isinstance(community, dict) and community.get("summary"):
        blocks.append(H3("Community"))
        blocks.append(P(*linkify_text(community["summary"])))

    # === PyPI Stats (if available) ===
    pypi_stats = enhanced.get("pypi_stats")
    if pypi_stats and pypi_stats.get("version"):
        blocks.append(H3("Package Information"))
        stats_items = []
        if pypi_stats.get("version"):
            stats_items.append(Li(Strong("Latest Version: "), pypi_stats["version"]))
        if pypi_stats.get("requires_python"):
            stats_items.append(Li(Strong("Python: "), pypi_stats["requires_python"]))
        downloads = pypi_stats.get("downloads", {})
        if downloads and downloads.get("last_month"):
            stats_items.append(Li(Strong("Monthly Downloads: "), f"{downloads['last_month']:,}"))
        if stats_items:
            blocks.append(Ul(*stats_items))

    # === Data freshness & Evidence section ===
    generated_at = enhanced.get("generated_at")
    data_sources = enhanced.get("data_sources", [])

    evidence_links = []

    # GitHub link
    gh_stats = enhanced.get("github_stats") or {}
    if gh_stats.get("url"):
        evidence_links.append(Li(A("GitHub", href=gh_stats["url"], target="_blank", rel="noopener noreferrer")))

    # HuggingFace link
    hf_stats = enhanced.get("huggingface_stats") or {}
    if hf_stats.get("url"):
        evidence_links.append(Li(A("HuggingFace", href=hf_stats["url"], target="_blank", rel="noopener noreferrer")))

    # PyPI link
    pypi_stats = enhanced.get("pypi_stats") or {}
    if pypi_stats.get("package_url"):
        evidence_links.append(Li(A("PyPI", href=pypi_stats["package_url"], target="_blank", rel="noopener noreferrer")))

    # npm link
    npm_stats = enhanced.get("npm_stats") or {}
    if npm_stats.get("package_url"):
        evidence_links.append(Li(A("npm", href=npm_stats["package_url"], target="_blank", rel="noopener noreferrer")))

    if generated_at or evidence_links:
        timestamp_text = "Content pending verification"
        if generated_at:
            try:
                dt = datetime.fromisoformat(generated_at.replace("Z", "+00:00"))
                timestamp_text = f"Last Refreshed: {dt.strftime('%Y-%m-%d')}"
            except ValueError:
                pass

        # Combine into the freshness bar
        blocks.append(
            Div(
                Span(timestamp_text),
                Ul(*evidence_links, cls="evidence-links")
                if evidence_links
                else Span(f"Sources: {', '.join(data_sources)}" if data_sources else ""),
                cls="data-freshness",
            )
        )

    return blocks


def get_screenshot_url(tool: dict) -> str | None:
    """Get public URL for a tool's screenshot, if one exists."""
    screenshot = tool.get("screenshot")
    if not screenshot:
        return None
    key = screenshot.get("key")
    if not key:
        return None
    # Construct public URL from MinIO endpoint
    return f"{MINIO_PUBLIC_URL}/{MINIO_BUCKET_NAME}/{key}"


def render_comparison_sections(comparison: dict, tool1_name: str, tool2_name: str) -> list:
    """Create content blocks for a comparison page."""
    blocks = []

    # Overview section
    overview = comparison.get("overview", "")
    if overview:
        blocks.append(H2("Overview"))
        blocks.append(P(*linkify_text(overview)))

    # Detailed comparison sections
    detailed = comparison.get("detailed_comparison", {})

    # Pricing section
    pricing = detailed.get("pricing", "")
    if pricing:
        blocks.append(H2("Pricing Comparison"))
        blocks.append(P(*linkify_text(pricing)))

    # Features section
    features = detailed.get("features", "")
    if features:
        blocks.append(H2("Feature Comparison"))
        blocks.append(P(*linkify_text(features)))

    # Performance section
    performance = detailed.get("performance", "")
    if performance:
        blocks.append(H2("Performance & Reliability"))
        blocks.append(P(*linkify_text(performance)))

    # Ease of use section
    ease_of_use = detailed.get("ease_of_use", "")
    if ease_of_use:
        blocks.append(H2("Ease of Use"))
        blocks.append(P(*linkify_text(ease_of_use)))

    # Use cases section
    use_cases = detailed.get("use_cases", "")
    if use_cases:
        blocks.append(H2("Use Cases & Recommendations"))
        blocks.append(P(*linkify_text(use_cases)))

    # Pros and cons section
    pros_cons = comparison.get("pros_cons", {})
    if pros_cons:
        blocks.append(H2("Pros & Cons"))

        tool1_pros = pros_cons.get("tool1_pros", [])
        tool1_cons = pros_cons.get("tool1_cons", [])
        tool2_pros = pros_cons.get("tool2_pros", [])
        tool2_cons = pros_cons.get("tool2_cons", [])

        if tool1_pros or tool1_cons:
            blocks.append(H3(f"{tool1_name}"))
            if tool1_pros:
                blocks.append(H5("Pros:"))
                blocks.append(Ul(*[Li(pro) for pro in tool1_pros]))
            if tool1_cons:
                blocks.append(H5("Cons:"))
                blocks.append(Ul(*[Li(con) for con in tool1_cons]))

        if tool2_pros or tool2_cons:
            blocks.append(H3(f"{tool2_name}"))
            if tool2_pros:
                blocks.append(H5("Pros:"))
                blocks.append(Ul(*[Li(pro) for pro in tool2_pros]))
            if tool2_cons:
                blocks.append(H5("Cons:"))
                blocks.append(Ul(*[Li(con) for con in tool2_cons]))

    # Community section
    community = detailed.get("community", "")
    if community:
        blocks.append(H2("Community & Support"))
        blocks.append(P(*linkify_text(community)))

    # Verdict section
    verdict = comparison.get("verdict", "")
    if verdict:
        blocks.append(H2("Final Verdict"))
        blocks.append(P(*linkify_text(verdict)))

    return blocks


def _build_enhanced_pipeline_data() -> List[Dict]:
    """Build enhanced pipeline data with analytics and visual elements (cached for 60s)."""
    global _pipeline_status_cache
    global _pipeline_status_cache_at

    monotonic_now = time.monotonic()
    with _pipeline_status_cache_lock:
        if (
            _pipeline_status_cache is not None
            and _pipeline_status_cache_at is not None
            and (monotonic_now - _pipeline_status_cache_at) < PIPELINE_STATUS_CACHE_TTL_SECONDS
        ):
            return copy.deepcopy(_pipeline_status_cache)

    from datetime import datetime
    from datetime import timedelta
    from datetime import timezone

    # Get latest pipeline runs from database
    latest_runs = get_latest_pipeline_status()
    db_pipelines = {run["pipeline"]: run for run in latest_runs}

    # Get cron schedules for next run calculations
    cron_schedules = get_cron_schedules()
    now = datetime.now(timezone.utc)

    enhanced_pipelines = []

    for pipeline in ["discovery", "maintenance", "enhancement"]:
        run = db_pipelines.get(pipeline)

        # Calculate health metrics and insights
        health = calculate_health_score(pipeline, days=7)
        insights = generate_insights(pipeline, health)
        contextual_summary = get_contextual_summary(pipeline, days=1)

        # Handle maintenance special case
        if pipeline == "maintenance":
            discovery_run = db_pipelines.get("discovery")
            if discovery_run and discovery_run.get("status") == "success":
                # Show as successful with discovery timing
                enhanced_pipelines.append(
                    {
                        "pipeline": "maintenance",
                        "status": "success",
                        "started_at": discovery_run.get("started_at"),
                        "finished_at": discovery_run.get("finished_at"),
                        "duration_seconds": discovery_run.get("duration_seconds"),
                        "schedule_display": "Auto after discovery",
                        "next_run_display": "Follows discovery",
                        "health_score": health["score"],
                        "health_status": health["status"],
                        "contextual_summary": contextual_summary,
                        "insights": insights,
                        "sparkline": render_sparkline(health.get("durations", [])),
                        "progress_bar": render_progress_bar(health["score"]),
                        "filtered_metrics": {"Triggered automatically": "After discovery completes"},
                    }
                )
            else:
                enhanced_pipelines.append(
                    {
                        "pipeline": "maintenance",
                        "status": "pending",
                        "schedule_display": "Auto after discovery",
                        "next_run_display": "Follows discovery",
                        "health_score": health["score"],
                        "health_status": health["status"],
                        "contextual_summary": contextual_summary,
                        "insights": insights or ["Waiting for discovery"],
                        "filtered_metrics": {},
                    }
                )
            continue

        if run:
            # Pipeline has execution history
            # Check if stale (older than 6 hours)
            finished_at = run.get("finished_at")
            stale = False
            if finished_at:
                try:
                    finished_dt = datetime.fromisoformat(finished_at)
                    if now - finished_dt > timedelta(hours=6):
                        stale = True
                except ValueError:
                    pass

            # Calculate next run info
            cron_expr = cron_schedules.get(pipeline)
            next_run_info = calculate_next_run(cron_expr) if cron_expr else {}

            # Filter metrics to remove config pollution
            filtered_metrics = filter_outcome_metrics(pipeline, run.get("metrics", {}))

            enhanced_pipelines.append(
                {
                    "pipeline": run["pipeline"],
                    "status": run["status"],
                    "started_at": run.get("started_at"),
                    "finished_at": run.get("finished_at"),
                    "duration_seconds": run.get("duration_seconds"),
                    "stale": stale,
                    "schedule_display": cron_expr or "Unknown",
                    "next_run_display": next_run_info.get("next_run_in", "—"),
                    "health_score": health["score"],
                    "health_status": health["status"],
                    "contextual_summary": contextual_summary,
                    "insights": insights,
                    "sparkline": render_sparkline(health.get("durations", [])),
                    "progress_bar": render_progress_bar(health["score"]),
                    "filtered_metrics": filtered_metrics,
                    "error_type": run.get("error_type"),
                    "error_note": run.get("error_note"),
                }
            )
        else:
            # Pipeline has never run
            cron_expr = cron_schedules.get(pipeline)
            next_run_info = calculate_next_run(cron_expr) if cron_expr else {}

            enhanced_pipelines.append(
                {
                    "pipeline": pipeline,
                    "status": "missing",
                    "schedule_display": cron_expr or "Unknown",
                    "next_run_display": next_run_info.get("next_run_in", "—"),
                    "health_score": 0,
                    "health_status": "unknown",
                    "contextual_summary": "Never executed",
                    "insights": ["No execution history"],
                    "filtered_metrics": {},
                }
            )

    with _pipeline_status_cache_lock:
        _pipeline_status_cache = copy.deepcopy(enhanced_pipelines)
        _pipeline_status_cache_at = time.monotonic()

    return enhanced_pipelines


def _format_timestamp(value: str | None) -> str:
    if not value:
        return "—"
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return value
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _format_public_date(value: str | None) -> str:
    if not value:
        return "Unknown"
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value
    return dt.astimezone(timezone.utc).strftime("%B %d, %Y")


def _tool_metric_lines(tool: dict) -> list[str]:
    metrics = tool.get("metrics") if isinstance(tool.get("metrics"), dict) else {}
    labels = {
        "github_stars": "GitHub stars",
        "hf_downloads": "Hugging Face downloads",
        "npm_downloads_30d": "npm downloads (30d)",
        "pypi_downloads_30d": "PyPI downloads (30d)",
    }
    lines: list[str] = []
    for key in ("github_stars", "hf_downloads", "npm_downloads_30d", "pypi_downloads_30d"):
        value = metrics.get(key)
        if isinstance(value, int) and value > 0:
            lines.append(f"{labels[key]}: {value:,}")
    return lines


def _tool_fact_items(tool: dict) -> list:
    items = [Li(Strong("Category: "), tool.get("category", "Other AI Tools"))]
    source_type = tool.get("source_type")
    if source_type:
        items.append(Li(Strong("Source: "), str(source_type).replace("-", " ").title()))
    tags = tool.get("tags") if isinstance(tool.get("tags"), list) else []
    if tags:
        items.append(Li(Strong("Tags: "), ", ".join(tags)))
    items.append(Li(Strong("Last updated: "), _format_public_date(tool.get("updated_at"))))
    return items


def _tool_links(tool: dict) -> list:
    links = []
    canonical_url = _safe_external_href(tool.get("canonical_url") or tool.get("url"))
    if canonical_url:
        links.append(
            A(
                "Visit official website",
                href=canonical_url,
                target="_blank",
                rel="noopener noreferrer",
                _class="cta-button",
            )
        )
    source_url = _safe_external_href(tool.get("source_url"))
    if source_url and source_url != canonical_url:
        links.append(
            A(
                "View source",
                href=source_url,
                target="_blank",
                rel="noopener noreferrer",
                _class="secondary-link",
            )
        )
    return links


# Components
def tool_card(tool):
    """Tool card component that links to internal tool page"""
    tool_slug = get_tool_slug(tool)
    summary = get_tool_summary(tool)
    metric_lines = _tool_metric_lines(tool)
    return A(
        {"href": url(f"/tools/{tool_slug}"), "_class": "tool-card"},
        H5(tool["name"]),
        P(summary),
        P(metric_lines[0], _class="tool-card-meta") if metric_lines else None,
        **{"data-search": f"{tool['name'].lower()} {summary.lower()}"},
    )


def tool_card_external(tool):
    """Tool card component that links to external URL (for homepage)"""
    summary = get_tool_summary(tool)
    safe_url = _safe_external_href(tool.get("url")) or "#"
    attrs = {"href": safe_url, "_class": "tool-card"}
    if safe_url != "#":
        attrs["target"] = "_blank"
        attrs["rel"] = "noopener noreferrer"
    return A(
        attrs,
        H5(tool["name"]),
        P(summary),
        **{"data-search": f"{tool['name'].lower()} {summary.lower()}"},
    )


def category_section(name, tools, use_internal_links=False):
    """Category section with configurable linking"""
    cards = []
    for t in tools:
        if use_internal_links:
            cards.append(tool_card(t))
        else:
            cards.append(tool_card_external(t))

    category_slug = generate_category_slug(name)
    category_link = A(name, href=url(f"/category/{category_slug}"))

    return Section(
        H2(category_link if use_internal_links else name),
        Span(f"{len(tools)} tools", _class="count"),
        Div(*cards, _class="tools-grid"),
        _class="category",
        _id=f"category-{category_slug}",
    )


# App setup
app, rt = fast_app(
    static_path=str(Path(__file__).parent / "static"),
    middleware=[Middleware(TrailingSlashMiddleware)],
)


status_styles = Style(
    """
    /* Pipeline Dashboard - Consistent with Main Page Styling */

    /* Pipeline grid layout */
    .pipeline-grid {
        display: grid;
        gap: var(--spacing-md);
        grid-template-columns: repeat(3, 1fr);
        margin-top: var(--spacing-lg);
    }

    /* Pipeline cards as Windows 98 dialog boxes */
    .pipeline-card {
        background: var(--win98-face);
        border: var(--border-raised);
        border-color: var(--border-raised-color);
        padding: 0;
        position: relative;
        min-height: 200px;
        box-shadow: 2px 2px 4px rgba(0, 0, 0, 0.2);
    }

    /* Title bars with health status colors */
    .pipeline-title-bar {
        background: linear-gradient(90deg, var(--win98-active-title) 0%, var(--win98-accent) 100%);
        color: var(--win98-text-light);
        padding: var(--spacing-sm) var(--spacing-md);
        font-weight: bold;
        border: 1px solid var(--win98-border);
        margin: 0;
        display: flex;
        align-items: center;
        justify-content: space-between;
        font-size: 11px;
    }

    /* Health status title bar colors */
    .health-excellent .pipeline-title-bar {
        background: linear-gradient(90deg, #006400 0%, #008000 100%);
    }
    .health-healthy .pipeline-title-bar {
        background: linear-gradient(90deg, #006400 0%, #008000 100%);
    }
    .health-degraded .pipeline-title-bar {
        background: linear-gradient(90deg, #B8860B 0%, #DAA520 100%);
    }
    .health-critical .pipeline-title-bar {
        background: linear-gradient(90deg, #8B0000 0%, #DC143C 100%);
    }
    .health-unknown .pipeline-title-bar {
        background: linear-gradient(90deg, var(--win98-inactive-title) 0%, var(--win98-shadow) 100%);
    }

    .pipeline-title-bar h2 {
        margin: 0;
        font-size: 11px;
        font-weight: bold;
    }

    .health-status-row {
        display: flex;
        align-items: center;
        gap: var(--spacing-xs);
    }

    .health-indicator {
        font-size: 11px;
    }

    .progress-visual {
        font-family: monospace;
        font-size: 10px;
    }

    /* Content area */
    .pipeline-content {
        padding: var(--spacing-md);
    }

    /* Info sections styled like Windows controls */
    .pipeline-info-panel {
        background: var(--win98-button-face);
        border: var(--border-sunken);
        border-color: var(--border-sunken-color);
        padding: var(--spacing-sm);
        margin-bottom: var(--spacing-sm);
        font-size: 11px;
    }

    .schedule-info {
        margin: 0;
        font-weight: bold;
        color: var(--win98-text);
    }

    .next-run-info {
        margin: var(--spacing-xs) 0 0 0;
        color: var(--win98-accent);
    }

    .trend-info {
        margin: var(--spacing-xs) 0 0 0;
        font-family: monospace;
    }

    .context-summary {
        margin: var(--spacing-xs) 0 0 0;
        font-weight: bold;
    }

    /* Status messages styled as Windows message boxes */
    .pipeline-insight {
        margin: var(--spacing-sm) 0;
        padding: var(--spacing-sm);
        font-size: 11px;
        border: var(--border-raised);
        border-color: var(--border-raised-color);
        background: var(--win98-face);
    }

    .insight-normal {
        color: var(--win98-text);
    }

    .insight-warning {
        background: var(--win98-button-face);
        color: var(--win98-text);
    }

    .insight-critical {
        background: var(--win98-button-face);
        color: var(--win98-text);
        border-color: var(--border-button-pressed);
    }

    /* Metrics in Windows list style */
    .metrics-section-title {
        margin: var(--spacing-sm) 0 var(--spacing-xs) 0;
        font-size: 11px;
        font-weight: bold;
        color: var(--win98-text);
    }

    .pipeline-metrics-list {
        margin: 0;
        padding: 0;
        list-style: none;
        font-size: 11px;
        background: var(--win98-text-light);
        border: var(--border-sunken);
        border-color: var(--border-sunken-color);
        padding: var(--spacing-xs);
    }

    .pipeline-metrics-list li {
        display: flex;
        justify-content: space-between;
        margin: 1px 0;
        padding: 1px var(--spacing-xs);
    }

    .pipeline-metric-value {
        font-weight: bold;
        color: var(--win98-accent);
    }

    /* Navigation */
    .pipeline-back-link {
        color: var(--win98-accent);
        text-decoration: none;
        font-size: 11px;
        margin-bottom: var(--spacing-md);
        display: inline-block;
    }

    .pipeline-back-link:hover {
        text-decoration: underline;
    }

    .pipeline-timestamp {
        font-size: 11px;
        color: var(--win98-shadow);
        margin-top: var(--spacing-lg);
        text-align: center;
        padding: var(--spacing-sm);
        background: var(--win98-button-face);
        border: var(--border-sunken);
        border-color: var(--border-sunken-color);
    }

    /* Responsive - stack on mobile */
    @media (max-width: 768px) {
        .pipeline-grid {
            grid-template-columns: 1fr;
        }
    }
    """
)


@rt("/pipeline-status")
async def pipeline_status():
    """Modern pipeline dashboard with operational intelligence."""

    # Get enhanced pipeline data with analytics
    enhanced_pipelines = _build_enhanced_pipeline_data()
    now = datetime.now(timezone.utc)

    cards = []
    if not enhanced_pipelines:
        cards.append(Div(P("No pipeline data available."), _class="pipeline-card status-missing"))
    else:
        for pipeline in enhanced_pipelines:
            pipeline_name = pipeline["pipeline"].replace("_", " ").title()
            status = pipeline["status"]
            health_status = pipeline.get("health_status", "unknown")

            # Health status emoji
            health_emoji = {"excellent": "✅", "healthy": "✅", "degraded": "⚠️", "critical": "❌", "unknown": "❓"}.get(
                health_status, "❓"
            )

            # Build card classes
            card_classes = ["pipeline-card", f"status-{status}", f"health-{health_status}"]
            if pipeline.get("stale"):
                card_classes.append("status-stale")

            # Title bar with health indicator (Windows 98 style)
            title_bar = Div(
                H2(f"{pipeline_name} Pipeline"),
                Div(
                    Span(f"{health_emoji} {health_status.title()}", _class="health-indicator"),
                    Span(pipeline.get("progress_bar", ""), _class="progress-visual"),
                    _class="health-status-row",
                ),
                _class="pipeline-title-bar",
            )

            # Performance summary with sparkline (Windows control style)
            sparkline = pipeline.get("sparkline", "")
            summary_components = [
                P(f"{pipeline.get('schedule_display', 'Unknown schedule')}", _class="schedule-info"),
                P(f"Next: {pipeline.get('next_run_display', '—')}", _class="next-run-info"),
            ]

            if sparkline and sparkline != "─" * 12:
                summary_components.append(P(f"Trend: {sparkline} (last 10 runs)", _class="trend-info"))

            # Contextual summary
            context_summary = pipeline.get("contextual_summary", "")
            if context_summary and context_summary != "Never executed":
                summary_components.append(P(context_summary, _class="context-summary"))

            info_panel = Div(*summary_components, _class="pipeline-info-panel")

            # Insights as Windows message boxes
            insights = pipeline.get("insights", [])
            insight_components = []
            for insight in insights[:2]:  # Limit to 2 most important
                if insight:
                    # Classify insight type by content
                    if insight.startswith(("✅", "⚡ Performance improving")):
                        css_class = "pipeline-insight insight-normal"
                    elif insight.startswith(("⚠️", "⏱️")):
                        css_class = "pipeline-insight insight-warning"
                    elif insight.startswith(("🚨", "🔥", "❌")):
                        css_class = "pipeline-insight insight-critical"
                    else:
                        css_class = "pipeline-insight insight-normal"

                    insight_components.append(Div(insight, _class=css_class))

            # Filtered metrics as Windows list box
            metrics = pipeline.get("filtered_metrics", {})
            metric_components = []
            if metrics and len(metrics) > 0:
                metric_items = []
                for key, value in sorted(metrics.items()):
                    if str(value).isdigit() or isinstance(value, (int, float)):
                        metric_items.append(
                            Li(
                                Span(key),
                                Span(str(value), _class="pipeline-metric-value"),
                            )
                        )
                if metric_items:
                    metric_components = [
                        H3("Key Metrics", _class="metrics-section-title"),
                        Ul(*metric_items, _class="pipeline-metrics-list"),
                    ]

            # Combine content in proper Windows dialog structure
            card_content = [
                title_bar,
                Div(
                    info_panel,
                    *insight_components,
                    *metric_components,
                    _class="pipeline-content",
                ),
            ]

            cards.append(Div(*card_content, _class=" ".join(card_classes)))

    # Main window layout matching homepage structure
    content = Div(
        A("← Back", href=url("/"), _class="pipeline-back-link"),
        H1("Pipeline Monitor", _class="window-title"),
        P("Automated job status with performance metrics and diagnostics.", _class="intro"),
        Div(*cards, _class="pipeline-grid"),
        Div(f"Last Updated: {_format_timestamp(now.isoformat())}", _class="pipeline-timestamp"),
        _class="main-window",
    )

    return Html(
        Head(
            Title("Pipeline Status - AI Tools Collection"),
            Meta({"charset": "utf-8"}),
            Meta({"name": "viewport", "content": "width=device-width, initial-scale=1"}),
            Meta(
                {
                    "name": "description",
                    "content": "Real-time pipeline monitoring dashboard with performance metrics.",
                }
            ),
            Meta(name="robots", content="noindex,follow"),
            Link(rel="canonical", href=get_canonical_url("pipeline-status")),
            StyleX(str(Path(__file__).parent / "static/styles.css")),
            status_styles,
        ),
        Body(content),
    )


@rt("/")
async def get():
    tools_by_category = get_listed_tools_by_category()
    ordered_categories = sorted(tools_by_category.items(), key=lambda item: category_sort_key(item[0]))
    sections = [category_section(cat, tools, use_internal_links=True) for cat, tools in ordered_categories]
    category_links = []
    for index, (category, _tools) in enumerate(ordered_categories):
        if index:
            category_links.append(" • ")
        category_links.append(A(category, href=url(f"/category/{generate_category_slug(category)}")))

    # Trigger background refresh
    asyncio.create_task(refresh_tools_background())

    # Dynamic counts for meta tags
    tool_count = sum(len(tools) for tools in tools_by_category.values())
    category_count = len(tools_by_category)

    meta_title = f"{tool_count}+ AI and LLM Tools Directory"
    meta_desc = (
        f"Browse {tool_count}+ AI and LLM products across {category_count} fixed categories. "
        "Clean directory pages for models, coding tools, agents, workflows, and developer tooling."
    )

    return Html(
        Head(
            Title(meta_title),
            Meta({"charset": "utf-8"}),
            Meta({"name": "viewport", "content": "width=device-width, initial-scale=1"}),
            Meta({"name": "description", "content": meta_desc}),
            Meta(
                {
                    "name": "keywords",
                    "content": ("AI tools, LLM tools, AI directory, language models, code assistants, agent tools"),
                }
            ),
            Meta({"name": "robots", "content": "index, follow"}),
            Link(rel="canonical", href=get_canonical_url()),
            Meta({"property": "og:title", "content": meta_title}),
            Meta({"property": "og:description", "content": meta_desc}),
            Meta({"property": "og:type", "content": "website"}),
            Meta({"name": "twitter:card", "content": "summary_large_image"}),
            Meta({"name": "twitter:title", "content": meta_title}),
            Meta({"name": "twitter:description", "content": meta_desc}),
            Script(
                _safe_json_ld(
                    {
                        "@context": "https://schema.org",
                        "@type": "WebSite",
                        "@id": "https://drose.io/aitools/#website",
                        "name": "AI Tools Directory",
                        "url": "https://drose.io/aitools",
                        "description": meta_desc,
                        "creator": creator_schema(),
                    }
                ),
                type="application/ld+json",
            ),
            StyleX(str(Path(__file__).parent / "static/styles.css")),
            *umami_scripts(),
        ),
        Body(
            Div(
                H1("AI Tools Directory", _class="window-title"),
                P(
                    "Simple directory of AI and LLM products. Browse by category or search for a specific tool.",
                    _class="intro",
                ),
                P(f"{tool_count} tools across {category_count} fixed categories.", _class="count"),
                Div(*category_links, _class="breadcrumbs"),
                Input({"type": "search", "id": "search", "placeholder": "Search tools...", "_id": "search"}),
                *sections,
                site_footer(),
                _class="main-window",
            ),
            Script(src=url("/search.js")),
        ),
    )


@rt("/tools/{slug}")
async def get_tool_page(slug: str):
    """Individual tool page with SEO optimization"""
    tool = find_tool_by_slug(slug)
    if not tool:
        canonical = LEGACY_DUPLICATE_SLUG_REDIRECTS.get(slug)
        if canonical:
            return RedirectResponse(status_code=301, url=url(f"/tools/{canonical}"))
        return html_response(
            Html(Head(Title("Tool Not Found")), Body(H1("Tool Not Found"), P(f"No tool found with slug: {slug}"))),
            status_code=404,
        )

    base_url = get_base_url()
    category = tool.get("category", "Other AI Tools")
    summary = get_tool_summary(tool)
    canonical_url = tool.get("canonical_url") or tool.get("url")
    meta_title = generate_meta_title(tool["name"], category)
    meta_desc = generate_meta_description(tool["name"], summary)
    robots_content = "noindex,follow" if get_tool_noindex_status(tool) else "index,follow"

    # Generate breadcrumbs
    breadcrumbs = generate_breadcrumb_list(
        [
            {"name": "Home", "url": ""},
            {
                "name": category,
                "url": f"category/{generate_category_slug(category)}",
            },
            {"name": tool["name"], "url": f"tools/{slug}"},
        ],
        base_url,
    )

    # Generate structured data
    product_schema = generate_product_schema(tool, base_url)

    # Find related tools (same category)
    tools_by_category = get_listed_tools_by_category()
    related_tools = [t for t in tools_by_category.get(category, []) if get_tool_slug(t) != slug][:6]
    metric_lines = _tool_metric_lines(tool)
    link_buttons = _tool_links(tool)

    return Html(
        Head(
            Title(meta_title),
            Meta({"charset": "utf-8"}),
            Meta({"name": "viewport", "content": "width=device-width, initial-scale=1"}),
            Meta({"name": "description", "content": meta_desc}),
            Meta({"name": "robots", "content": robots_content}),
            Link(rel="canonical", href=get_canonical_url(f"tools/{slug}")),
            Meta({"property": "og:title", "content": meta_title}),
            Meta({"property": "og:description", "content": meta_desc}),
            Meta({"property": "og:type", "content": "website"}),
            Meta({"property": "og:url", "content": f"{base_url}/tools/{slug}"}),
            Script(_safe_json_ld(breadcrumbs), type="application/ld+json"),
            Script(_safe_json_ld(product_schema), type="application/ld+json"),
            StyleX(str(Path(__file__).parent / "static/styles.css")),
            *umami_scripts(),
        ),
        Body(
            Div(
                # Breadcrumb navigation
                Div(
                    A("Home", href=url("/")),
                    " › ",
                    A(category, href=url(f"/category/{generate_category_slug(category)}")),
                    " › ",
                    Span(tool["name"]),
                    _class="breadcrumbs",
                ),
                # Main content
                H1(tool["name"], _class="tool-title"),
                P(summary, _class="intro"),
                Div(
                    Div(
                        H2("Key Information"),
                        Ul(*_tool_fact_items(tool)),
                        H2("Structured Metrics"),
                        Ul(*[Li(line) for line in metric_lines])
                        if metric_lines
                        else P("No structured metrics captured yet."),
                        H2("Links"),
                        Div(*link_buttons, _class="cta-section") if link_buttons else P("No source link available."),
                        P(f"Canonical source: {canonical_url}") if canonical_url else None,
                        _class="tool-content",
                    ),
                    # Sidebar with related tools
                    Div(
                        H3("Related Tools"),
                        Div(*[tool_card(t) for t in related_tools], _class="related-tools"),
                        _class="sidebar",
                    )
                    if related_tools
                    else None,
                    _class="tool-layout",
                ),
                site_footer(),
                _class="main-window",
            )
        ),
    )


@rt("/comparisons")
async def get_comparisons_hub():
    """Retired comparison hub."""
    return html_response(
        Html(
            Head(
                Title("Comparisons Retired"),
                Meta({"name": "robots", "content": "noindex, follow"}),
                StyleX(str(Path(__file__).parent / "static/styles.css")),
            ),
            Body(
                Div(
                    H1("Comparisons Retired", _class="window-title"),
                    P("The slim directory reset no longer publishes comparison pages.", _class="intro"),
                    P(A("Browse the directory", href=url("/"))),
                    _class="main-window",
                )
            ),
        ),
        status_code=410,
    )


@rt("/compare/{slug}")
async def get_comparison_page(slug: str):
    """Retired comparison page."""
    return html_response(
        Html(
            Head(
                Title("Comparison Retired"),
                Meta({"name": "robots", "content": "noindex, follow"}),
                StyleX(str(Path(__file__).parent / "static/styles.css")),
            ),
            Body(
                Div(
                    H1("Comparison Retired", _class="window-title"),
                    P("The slim directory reset removed generated comparison pages.", _class="intro"),
                    P(A("Browse the directory", href=url("/"))),
                    _class="main-window",
                )
            ),
        ),
        status_code=410,
    )


@rt("/category/{category_slug}")
async def get_category_page(category_slug: str):
    """Category hub page with SEO optimization"""
    tools, category_name = get_tools_for_category(category_slug)
    if not tools:
        return html_response(
            Html(
                Head(Title("Category Not Found")),
                Body(H1("Category Not Found"), P(f"No category found: {category_slug}")),
            ),
            status_code=404,
        )

    base_url = get_base_url()
    meta_title = f"{category_name} | AI Tools Directory"
    meta_desc = (
        f"Browse AI and LLM products in {category_name}. "
        "Simple directory pages with summaries, source links, and structured metrics when available."
    )

    # Generate breadcrumbs
    breadcrumbs = generate_breadcrumb_list(
        [{"name": "Home", "url": ""}, {"name": category_name, "url": f"category/{category_slug}"}],
        base_url,
    )

    return Html(
        Head(
            Title(meta_title),
            Meta({"charset": "utf-8"}),
            Meta({"name": "viewport", "content": "width=device-width, initial-scale=1"}),
            Meta({"name": "description", "content": meta_desc}),
            Meta({"name": "robots", "content": "index, follow"}),
            Link(rel="canonical", href=get_canonical_url(f"category/{category_slug}")),
            Meta({"property": "og:title", "content": meta_title}),
            Meta({"property": "og:description", "content": meta_desc}),
            Meta({"property": "og:type", "content": "website"}),
            Meta({"property": "og:url", "content": f"{base_url}/category/{category_slug}"}),
            Script(_safe_json_ld(breadcrumbs), type="application/ld+json"),
            StyleX(str(Path(__file__).parent / "static/styles.css")),
            *umami_scripts(),
        ),
        Body(
            Div(
                Div(A("Home", href=url("/")), " › ", Span(category_name), _class="breadcrumbs"),
                # Main content
                H1(category_name, _class="category-title"),
                P(
                    f"{len(tools)} tools in this fixed category.",
                    _class="category-intro",
                ),
                # Tools grid
                category_section(category_name, tools, use_internal_links=True),
                site_footer(),
                _class="main-window",
            )
        ),
    )


def _fetch_local_sitemap(filename: str) -> str | None:
    """Load sitemap from MinIO storage or rebuild on demand."""
    content = fetch_sitemap(filename)
    if content is not None:
        return content

    logger.warning("Sitemap %s missing from storage, rebuilding on the fly", filename)
    tools = load_tools()
    sitemap_blobs = build_sitemaps(tools, get_base_url())
    blob = sitemap_blobs.get(filename)
    if blob is None:
        return None
    return blob.decode("utf-8")


@rt("/sitemap.xml")
async def get_sitemap():
    """Serve the sitemap index"""
    content = _fetch_local_sitemap("sitemap-index.xml")
    if content is None:
        return Response("Sitemap unavailable", status_code=503)
    return Response(content, media_type="application/xml", headers={"Cache-Control": "public, max-age=3600"})


@rt("/sitemaps/{filename}")
async def get_sitemap_file(filename: str):
    """Serve individual sitemap documents."""
    sanitized = filename.strip("/")
    if sanitized not in ALLOWED_SITEMAP_FILES:
        return html_response(Html(Body(H1("Not Found"), P("Sitemap not available."))), status_code=404)

    content = _fetch_local_sitemap(sanitized)
    if content is None:
        return html_response(Html(Body(H1("Not Found"), P("Sitemap not available."))), status_code=404)

    return Response(content, media_type="application/xml", headers={"Cache-Control": "public, max-age=3600"})


@rt("/health")
def health():
    return {"status": "ok"}


# FastHTML registers its static-file catch-all first, and newer releases match
# *.xml there, which would shadow the sitemap routes. Explicit routes must win.
_static_routes = [r for r in app.router.routes if getattr(r, "path", "").endswith(".{ext:static}")]
app.router.routes[:] = [r for r in app.router.routes if r not in _static_routes] + _static_routes


# For direct script execution
if __name__ == "__main__":
    import uvicorn

    port = int(os.getenv("WEB_PORT", "8000"))
    print(f"Starting server on port {port}")
    uvicorn.run("ai_tools_website.v1.web:app", host="0.0.0.0", port=port, reload=True)
