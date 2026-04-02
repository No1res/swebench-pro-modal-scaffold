#!/usr/bin/env python3
"""Convert SWE-agent preds.json to SWE-bench Pro evaluator patch format."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def _load_preds(preds_path: Path) -> list[dict[str, Any]]:
    raw = json.loads(preds_path.read_text())
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, dict)]
    if isinstance(raw, dict):
        converted: list[dict[str, Any]] = []
        for instance_id, payload in raw.items():
            if isinstance(payload, dict):
                item = dict(payload)
                item.setdefault("instance_id", instance_id)
                converted.append(item)
        return converted
    raise TypeError(f"Unsupported prediction format in {preds_path}: {type(raw)}")


def _pick_patch(pred: dict[str, Any]) -> str:
    for key in ("model_patch", "patch", "submission"):
        value = pred.get(key)
        if value is not None:
            return str(value)
    return ""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preds-path", required=True, help="Path to SWE-agent preds.json")
    parser.add_argument("--prefix", required=True, help="Run/model prefix for the evaluator")
    parser.add_argument("--drop-empty", action="store_true", help="Skip empty patches")
    parser.add_argument("--output-path", required=True, help="Output JSON path")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    preds = _load_preds(Path(args.preds_path))

    formatted: list[dict[str, str]] = []
    for pred in preds:
        instance_id = pred.get("instance_id")
        if not instance_id:
            continue
        patch = _pick_patch(pred)
        if args.drop_empty and not patch.strip():
            continue
        formatted.append({"instance_id": str(instance_id), "patch": patch, "prefix": args.prefix})

    formatted.sort(key=lambda x: x["instance_id"])
    output_path = Path(args.output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(formatted, indent=2, ensure_ascii=False))
    print(f"Wrote {len(formatted)} patches to {output_path}")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        raise SystemExit(f"Error: {e}") from e
