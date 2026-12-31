"""Data management functionality for AI tools."""

import hashlib
import json
import logging
from datetime import datetime
from datetime import timezone
from typing import Any
from typing import Dict
from typing import Optional
from typing import Tuple

from ai_tools_website.v1.storage import data_path
from ai_tools_website.v1.storage import exclusive_lock
from ai_tools_website.v1.storage import read_json
from ai_tools_website.v1.storage import write_json

logger = logging.getLogger(__name__)

TOOLS_FILENAME = "tools.json"
EMPTY_TOOLS: Dict[str, Any] = {"tools": [], "last_updated": ""}


def _normalized_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Return a deep-copied payload without transient save metadata."""
    normalized = json.loads(json.dumps(payload))
    normalized.pop("_meta", None)
    return normalized


def _payload_digest(payload: Dict[str, Any]) -> str:
    """Fingerprint persisted content while ignoring save timestamps."""
    normalized = _normalized_payload(payload)
    normalized.pop("last_updated", None)
    encoded = json.dumps(normalized, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _content_changed(existing: Dict[str, Any] | None, candidate: Dict[str, Any]) -> bool:
    """Compare persisted content while ignoring dataset save timestamps."""
    if existing is None:
        return True

    existing_content = _normalized_payload(existing)
    candidate_content = _normalized_payload(candidate)
    existing_content.pop("last_updated", None)
    candidate_content.pop("last_updated", None)
    return existing_content != candidate_content


def _attach_meta(payload: Dict[str, Any], *, digest: Optional[str]) -> None:
    """Attach metadata used for three-way merge checks."""
    base_tools = json.loads(json.dumps(payload.get("tools", [])))
    payload["_meta"] = {
        "last_updated": payload.get("last_updated"),
        "base_tools": base_tools,
        "base_digest": digest,
    }


def _tool_key(tool: Dict[str, Any]) -> Optional[str]:
    tool_id = tool.get("id")
    if tool_id:
        return f"id:{tool_id}"
    slug = tool.get("slug")
    if slug:
        return f"slug:{slug}"
    return None


def _map_tools(tools: list[Dict[str, Any]]) -> Tuple[Dict[str, Dict[str, Any]], list[str]]:
    mapping: Dict[str, Dict[str, Any]] = {}
    order: list[str] = []
    for tool in tools:
        key = _tool_key(tool)
        if not key:
            continue
        if key not in mapping:
            order.append(key)
        mapping[key] = tool
    return mapping, order


def _merge_tool(base: Dict[str, Any], ours: Dict[str, Any], latest: Dict[str, Any]) -> Dict[str, Any]:
    """Three-way merge: apply our changes onto latest, preserving others."""
    merged = dict(latest)
    keys = set(base.keys()) | set(ours.keys()) | set(latest.keys())
    for key in keys:
        base_val = base.get(key)
        ours_val = ours.get(key)
        latest_val = latest.get(key)
        if ours_val != base_val:
            merged[key] = ours_val
        else:
            merged[key] = latest_val
    return merged


def _merge_tools_on_conflict(
    *,
    base_tools: list[Dict[str, Any]],
    ours_tools: list[Dict[str, Any]],
    latest_tools: list[Dict[str, Any]],
) -> list[Dict[str, Any]]:
    """Merge tool lists with a three-way strategy on conflicts."""
    base_map, _ = _map_tools(base_tools)
    ours_map, _ = _map_tools(ours_tools)
    latest_map, latest_order = _map_tools(latest_tools)

    # Apply updates and additions
    for key, ours in ours_map.items():
        base = base_map.get(key)
        latest = latest_map.get(key)

        if latest is None:
            # New tool or tool deleted in latest: add ours
            latest_map[key] = ours
            latest_order.append(key)
            continue

        if base is None:
            # Tool added after base load; prefer our fields where provided
            merged = dict(latest)
            merged.update(ours)
            latest_map[key] = merged
            continue

        # Three-way merge
        latest_map[key] = _merge_tool(base, ours, latest)

    # Apply removals conservatively: only remove if latest unchanged from base
    for key, base in base_map.items():
        if key in ours_map:
            continue
        latest = latest_map.get(key)
        if latest is None:
            continue
        if latest == base:
            latest_map.pop(key, None)
            if key in latest_order:
                latest_order.remove(key)

    return [latest_map[key] for key in latest_order if key in latest_map]


def load_tools() -> Dict:
    """Load tools data from DATA_DIR without writing on a missing file."""
    path = data_path(TOOLS_FILENAME)
    if not path.exists():
        data = json.loads(json.dumps(EMPTY_TOOLS))
        _attach_meta(data, digest=None)
        logger.info("No tools.json found, returning empty list")
        return data

    data = read_json(TOOLS_FILENAME, EMPTY_TOOLS)
    data.setdefault("tools", [])
    _attach_meta(data, digest=_payload_digest(data))
    logger.info("Loaded %d tools from %s", len(data.get("tools", [])), path)
    return data


def save_tools(tools_data: Dict) -> None:
    """Save tools data under the DATA_DIR lock, merging concurrent edits."""
    meta = tools_data.get("_meta")
    base_tools = meta.get("base_tools") if isinstance(meta, dict) else None
    base_digest = meta.get("base_digest") if isinstance(meta, dict) else None
    payload = dict(tools_data)
    payload.pop("_meta", None)

    with exclusive_lock():
        path = data_path(TOOLS_FILENAME)
        latest: Dict[str, Any] | None = None
        if path.exists():
            latest = read_json(TOOLS_FILENAME, EMPTY_TOOLS)
        latest_digest = _payload_digest(latest) if latest is not None else None

        if latest is not None and latest_digest != base_digest:
            if base_tools is None:
                if base_digest is not None:
                    raise RuntimeError("tools.json changed since load and has no base snapshot")
            else:
                merged_tools = _merge_tools_on_conflict(
                    base_tools=base_tools,
                    ours_tools=payload.get("tools", []),
                    latest_tools=latest.get("tools", []),
                )
                payload = dict(latest)
                payload["tools"] = merged_tools

        payload.setdefault("tools", [])
        if not _content_changed(latest, payload):
            if latest is not None:
                payload["last_updated"] = latest.get("last_updated", payload.get("last_updated", ""))
            logger.info("No changes detected in tools.json; skipping save")
            return
        payload["last_updated"] = datetime.now(timezone.utc).isoformat()
        write_json(TOOLS_FILENAME, payload)
        logger.info("Saved %d tools to %s", len(payload["tools"]), path)
