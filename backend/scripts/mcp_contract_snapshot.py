"""Dev/CI contract snapshot checker for embedded /mcp exposed tools."""
from __future__ import annotations

import argparse
import difflib
import importlib
import json
import sys
from pathlib import Path
from typing import Any

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.framework.mcp_service import MAX_OUTPUT_BYTES_LIMIT, compile_exposed_tools, export_tool_contracts

DEFAULT_APP_SPEC = "app.business:application"
DEFAULT_SNAPSHOT_PATH = BACKEND_ROOT / "mcp-contract-snapshot.json"


def load_business_app(app_spec: str) -> Any:
    """Import a BusinessApp object from a 'module:attr' specification."""
    module_name, sep, attr_name = app_spec.partition(":")
    if not sep or not module_name.strip() or not attr_name.strip():
        raise ValueError(f"Invalid --app specification {app_spec!r}; expected 'module:attribute'")
    module = importlib.import_module(module_name.strip())
    if not hasattr(module, attr_name.strip()):
        raise AttributeError(f"Module {module_name!r} has no attribute {attr_name!r}")
    return getattr(module, attr_name.strip())


def build_contract_snapshot(business: Any) -> dict[str, Any]:
    """Compile exposed_mcp_tools and return a canonical JSON-serializable snapshot payload."""
    compiled = compile_exposed_tools(business, max_output_bytes=MAX_OUTPUT_BYTES_LIMIT)
    contracts = sorted(export_tool_contracts(compiled), key=lambda entry: entry["name"])
    return {"tools": contracts}


def render_canonical_json(payload: dict[str, Any]) -> str:
    """Serialize snapshot payload deterministically."""
    return json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def summarize_changes(expected: dict[str, Any], actual: dict[str, Any]) -> list[str]:
    """Return a concise human-readable list of added, removed, and changed tools."""
    expected_tools = {
        item["name"]: item
        for item in expected.get("tools", [])
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    }
    actual_tools = {
        item["name"]: item
        for item in actual.get("tools", [])
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    }
    added = sorted(actual_tools.keys() - expected_tools.keys())
    removed = sorted(expected_tools.keys() - actual_tools.keys())
    changed = sorted(
        name
        for name in (actual_tools.keys() & expected_tools.keys())
        if expected_tools[name] != actual_tools[name]
    )
    lines: list[str] = []
    if added:
        lines.append("Added tools: " + ", ".join(added))
    if removed:
        lines.append("Removed tools: " + ", ".join(removed))
    if changed:
        lines.append("Changed tools: " + ", ".join(changed))
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Export or compare canonical /mcp tools/list contract snapshot (dev/CI only)."
    )
    parser.add_argument(
        "--app",
        default=DEFAULT_APP_SPEC,
        help=f"BusinessApp target in 'module:attribute' form (default: {DEFAULT_APP_SPEC})",
    )
    parser.add_argument(
        "--snapshot",
        type=Path,
        default=DEFAULT_SNAPSHOT_PATH,
        help=f"Snapshot JSON file path (default: {DEFAULT_SNAPSHOT_PATH})",
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help="Write the live canonical contract snapshot to --snapshot.",
    )
    args = parser.parse_args(argv)

    try:
        business = load_business_app(args.app)
        live_payload = build_contract_snapshot(business)
    except Exception as exc:
        print(f"Failed to compile MCP tool contracts: {exc}", file=sys.stderr)
        return 1

    live_text = render_canonical_json(live_payload)

    if args.write:
        args.snapshot.parent.mkdir(parents=True, exist_ok=True)
        args.snapshot.write_text(live_text, encoding="utf-8")
        print(f"Wrote MCP contract snapshot ({len(live_payload['tools'])} tools) to {args.snapshot}")
        return 0

    if not args.snapshot.is_file():
        print(
            f"MCP contract snapshot not found: {args.snapshot}. Run with --write to generate it.",
            file=sys.stderr,
        )
        return 1

    try:
        stored_payload = json.loads(args.snapshot.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Invalid snapshot JSON in {args.snapshot}: {exc}", file=sys.stderr)
        return 1

    if not isinstance(stored_payload, dict):
        print(f"Invalid snapshot structure in {args.snapshot}: expected JSON object.", file=sys.stderr)
        return 1

    stored_text = render_canonical_json(stored_payload)
    if stored_text == live_text:
        print(f"MCP contract snapshot matches ({len(live_payload['tools'])} tools).")
        return 0

    summary = summarize_changes(stored_payload, live_payload)
    print(f"MCP contract snapshot mismatch against {args.snapshot}:", file=sys.stderr)
    for line in summary:
        print(f"  {line}", file=sys.stderr)
    diff = difflib.unified_diff(
        stored_text.splitlines(keepends=True),
        live_text.splitlines(keepends=True),
        fromfile=str(args.snapshot),
        tofile="live-contract",
    )
    sys.stderr.writelines(diff)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
