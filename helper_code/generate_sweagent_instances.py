#!/usr/bin/env python3
"""Generate file-based SWE-agent instances from ScaleAI/SWE-bench_Pro."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

import yaml
from datasets import load_dataset

_CORE_FIELDS = {
    "instance_id",
    "problem_statement",
    "requirements",
    "interface",
    "dockerhub_tag",
    "base_commit",
}

def _normalize_text(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if text.startswith('"') and text.endswith('"'):
        try:
            decoded = json.loads(text)
        except json.JSONDecodeError:
            return text
        if isinstance(decoded, str):
            return decoded.strip()
    return text


def _build_problem_statement(row: dict[str, Any]) -> tuple[str, str, str]:
    base = _normalize_text(row.get("problem_statement", ""))
    requirements = _normalize_text(row.get("requirements", ""))
    interface = _normalize_text(row.get("interface", ""))

    parts = [base]
    if requirements:
        parts.append("Requirements:\n" + requirements)
    if interface:
        parts.append("New interfaces introduced:\n" + interface)
    return "\n\n".join([p for p in parts if p]).strip(), requirements, interface


def _build_extra_fields(row: dict[str, Any], *, requirements: str, interface: str, dockerhub_tag: str) -> dict[str, Any]:
    dataset_fields: dict[str, Any] = {}
    for key, value in row.items():
        if key in _CORE_FIELDS:
            continue
        if value in (None, "", [], {}):
            continue
        dataset_fields[key] = value

    extra_fields: dict[str, Any] = {}
    if requirements:
        extra_fields["requirements"] = requirements
    if interface:
        extra_fields["interface"] = interface
    extra_fields["dockerhub_tag"] = dockerhub_tag
    if dataset_fields:
        # Keep the remaining dataset metadata without polluting the template namespace.
        extra_fields["dataset_fields"] = dataset_fields
    return extra_fields


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", default="ScaleAI/SWE-bench_Pro", help="HuggingFace dataset name")
    parser.add_argument("--split", default="test", help="Dataset split")
    parser.add_argument("--image-repo", default="jefzda/sweap-images", help="Docker image repository")
    parser.add_argument("--repo-name", default="app", help="Repository directory name inside the Docker image")
    parser.add_argument("--filter", default=".*", help="Regex to filter instance_id")
    parser.add_argument("--max-instances", type=int, default=0, help="Limit instances (0 means no limit)")
    parser.add_argument("--output-path", default="data/swebench_pro_instances.yaml", help="Output YAML/JSON path")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    filter_re = re.compile(args.filter)
    dataset = load_dataset(args.dataset, split=args.split)

    instances: list[dict[str, Any]] = []
    for row in dataset:
        instance_id = row["instance_id"]
        if not filter_re.search(instance_id):
            continue

        dockerhub_tag = str(row.get("dockerhub_tag", "")).strip()
        if not dockerhub_tag:
            raise ValueError(f"Row {instance_id} is missing `dockerhub_tag`.")

        problem_statement, requirements, interface = _build_problem_statement(row)
        if not problem_statement:
            raise ValueError(f"Row {instance_id} has an empty problem statement after formatting.")

        instances.append(
            {
                "image_name": f"{args.image_repo}:{dockerhub_tag}",
                "problem_statement": problem_statement,
                "instance_id": instance_id,
                "repo_name": args.repo_name,
                "base_commit": row["base_commit"],
                "extra_fields": _build_extra_fields(
                    row,
                    requirements=requirements,
                    interface=interface,
                    dockerhub_tag=dockerhub_tag,
                ),
            }
        )

        if args.max_instances > 0 and len(instances) >= args.max_instances:
            break

    output_path = Path(args.output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    suffix = output_path.suffix.lower()
    if suffix in {".yaml", ".yml"}:
        output_path.write_text(yaml.safe_dump(instances, sort_keys=False, allow_unicode=True))
    elif suffix == ".json":
        output_path.write_text(json.dumps(instances, indent=2, ensure_ascii=False))
    else:
        raise SystemExit(f"Unsupported output format for {output_path}. Use .yaml/.yml or .json")

    print(f"Wrote {len(instances)} instances to {output_path}")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        raise SystemExit(f"Error: {e}") from e
