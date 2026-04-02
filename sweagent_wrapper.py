#!/usr/bin/env python3
"""Portable wrapper for running SWE-agent on SWE-bench Pro."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

_SAFE_EXTRA_FIELDS = {"requirements", "interface", "dockerhub_tag", "dataset_fields"}


@dataclass
class WrapperConfig:
    name: str
    output_dir: str
    sweagent_command: str
    swebench_command: str = ""
    environment: dict[str, str] = field(default_factory=dict)
    num_samples: int = 1
    start_sample: int = 0
    instances_path: str = "data/swebench_pro_instances.yaml"
    instances_slice: str = ""
    num_workers: int = 1
    prefix: str = "sweagent"
    auto_merge_predictions: bool = True
    auto_convert_predictions: bool = True
    preds_filename: str = "preds.json"
    patches_filename: str = "swebench_pro_patches.json"
    evaluation_results_glob: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "WrapperConfig":
        return cls(**data)


def _scaffold_root() -> Path:
    return Path(__file__).resolve().parent


def _resolve_swe_agent_root(value: Path | None) -> Path:
    configured = value or (Path(os.environ["SWE_AGENT_ROOT"]) if os.environ.get("SWE_AGENT_ROOT") else None)
    if configured is not None:
        return configured.expanduser().resolve()
    return Path.cwd().resolve()


def _resolve_path(template: str, *, base_dir: Path, **context: str) -> Path:
    rendered = _format_path_template(template, **context)
    path = Path(rendered).expanduser()
    if not path.is_absolute():
        path = base_dir / path
    return path.resolve()


def _run_shell(command: str, *, cwd: Path, env: dict[str, str], dry_run: bool) -> subprocess.CompletedProcess[str] | None:
    print(f"$ {command}")
    if dry_run:
        return None
    return subprocess.run(
        command,
        shell=True,
        cwd=cwd,
        env=env,
        text=True,
        executable="/bin/bash",
        check=True,
    )


def _load_config(path: Path) -> WrapperConfig:
    data = yaml.safe_load(path.read_text())
    if not isinstance(data, dict):
        raise TypeError(f"Expected a mapping in {path}, got {type(data)}")
    return WrapperConfig.from_dict(data)


def _python_for_swe_agent_root(swe_agent_root: Path) -> Path:
    candidate = swe_agent_root / ".venv" / "bin" / "python"
    return candidate if candidate.exists() else Path(sys.executable)


def _merge_predictions(
    sample_output_dir: Path,
    *,
    swe_agent_root: Path,
    repo_root: Path,
    preds_path: Path,
    env: dict[str, str],
    dry_run: bool,
) -> None:
    command = (
        f"{shlex.quote(str(_python_for_swe_agent_root(swe_agent_root)))} -m sweagent.run.merge_predictions "
        f"{sample_output_dir} --output {preds_path}"
    )
    _run_shell(command, cwd=repo_root, env=env, dry_run=dry_run)


def _convert_predictions(
    *,
    scaffold_root: Path,
    swe_agent_root: Path,
    preds_path: Path,
    patches_path: Path,
    prefix: str,
    env: dict[str, str],
    dry_run: bool,
) -> None:
    command = (
        f"{shlex.quote(sys.executable)} {shlex.quote(str(scaffold_root / 'helper_code' / 'convert_preds_to_swebench_pro.py'))} "
        f"--preds-path {preds_path} "
        f"--prefix {prefix} "
        f"--output-path {patches_path}"
    )
    _run_shell(command, cwd=swe_agent_root, env=env, dry_run=dry_run)


def _load_instance_ids(instances_path: Path) -> list[str]:
    if not instances_path.exists():
        return []
    suffix = instances_path.suffix.lower()
    if suffix in {".yaml", ".yml"}:
        payload = yaml.safe_load(instances_path.read_text())
    else:
        payload = json.loads(instances_path.read_text())
    if not isinstance(payload, list):
        return []
    instance_ids: list[str] = []
    for item in payload:
        if isinstance(item, dict) and "instance_id" in item:
            instance_ids.append(str(item["instance_id"]))
    return instance_ids


def _load_instances(instances_path: Path) -> list[dict[str, Any]]:
    if not instances_path.exists():
        return []
    suffix = instances_path.suffix.lower()
    if suffix in {".yaml", ".yml"}:
        payload = yaml.safe_load(instances_path.read_text())
    else:
        payload = json.loads(instances_path.read_text())
    if not isinstance(payload, list):
        return []
    return [item for item in payload if isinstance(item, dict)]


def _sanitize_extra_fields(extra_fields: Any) -> dict[str, Any]:
    if not isinstance(extra_fields, dict):
        return {}

    sanitized: dict[str, Any] = {}
    dataset_fields = extra_fields.get("dataset_fields")
    if isinstance(dataset_fields, dict) and dataset_fields:
        sanitized["dataset_fields"] = dataset_fields

    migrated_dataset_fields: dict[str, Any] = {}
    for key, value in extra_fields.items():
        if key == "dataset_fields":
            continue
        if key in _SAFE_EXTRA_FIELDS:
            sanitized[key] = value
            continue
        migrated_dataset_fields[key] = value

    if migrated_dataset_fields:
        existing = sanitized.get("dataset_fields")
        if isinstance(existing, dict):
            merged_dataset_fields = dict(existing)
            merged_dataset_fields.update(migrated_dataset_fields)
            sanitized["dataset_fields"] = merged_dataset_fields
        else:
            sanitized["dataset_fields"] = migrated_dataset_fields

    return sanitized


def _prepare_instances_path(source_path: Path, *, sample_output_dir: Path, dry_run: bool) -> Path:
    if not source_path.exists():
        return source_path

    instances = _load_instances(source_path)
    if not instances:
        return source_path

    sanitized_instances: list[dict[str, Any]] = []
    changed = False
    for item in instances:
        sanitized_item = dict(item)
        extra_fields = sanitized_item.get("extra_fields")
        sanitized_extra_fields = _sanitize_extra_fields(extra_fields)
        if sanitized_extra_fields != extra_fields:
            changed = True
        sanitized_item["extra_fields"] = sanitized_extra_fields
        sanitized_instances.append(sanitized_item)

    if not changed or dry_run:
        return source_path

    sanitized_path = sample_output_dir / f"{source_path.stem}.sanitized{source_path.suffix}"
    if source_path.suffix.lower() in {".yaml", ".yml"}:
        sanitized_path.write_text(yaml.safe_dump(sanitized_instances, sort_keys=False, allow_unicode=True))
    else:
        sanitized_path.write_text(json.dumps(sanitized_instances, indent=2, ensure_ascii=False))
    return sanitized_path


def _extract_resolved_ids(summary_path: Path) -> set[str] | None:
    try:
        data = json.loads(summary_path.read_text())
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    if data and all(isinstance(value, bool) for value in data.values()):
        return {str(instance_id) for instance_id, resolved in data.items() if resolved}
    for key in ("resolved_ids", "resolved_instances", "resolved_instance_ids", "resolved"):
        value = data.get(key)
        if isinstance(value, list):
            return {str(x) for x in value}
    return None


def _find_eval_summary(sample_output_dir: Path, pattern: str) -> Path | None:
    matches = sorted(sample_output_dir.glob(pattern))
    return matches[0] if matches else None


def _build_context(
    config: WrapperConfig,
    *,
    scaffold_root: Path,
    swe_agent_root: Path,
    sample_idx: int,
    sample_output_dir: Path,
) -> dict[str, str]:
    preds_path = sample_output_dir / config.preds_filename
    patches_path = sample_output_dir / config.patches_filename
    evaluation_output_dir = sample_output_dir / "evaluation"
    return {
        "repo_root": str(swe_agent_root),
        "scaffold_root": str(scaffold_root),
        "swe_agent_root": str(swe_agent_root),
        "sample_idx": str(sample_idx),
        "sample_name": sample_output_dir.name,
        "sample_output_dir": str(sample_output_dir),
        "instances_path": config.instances_path,
        "instances_slice": config.instances_slice,
        "num_workers": str(config.num_workers),
        "preds_path": str(preds_path),
        "patches_path": str(patches_path),
        "prefix": config.prefix,
        "evaluation_output_dir": str(evaluation_output_dir),
    }


def _build_run_id() -> str:
    configured_run_id = os.environ.get("SCALEAPI_RUN_ID") or os.environ.get("SWEBENCH_RUN_ID")
    if configured_run_id:
        return configured_run_id
    return datetime.now().strftime("run_%Y%m%d_%H%M%S")


def _format_path_template(template: str, **context: str) -> str:
    try:
        return template.format(**context)
    except KeyError as e:
        missing_key = e.args[0]
        raise KeyError(f"Unknown template key '{missing_key}' in path template: {template}") from e


def run_wrapper(config: WrapperConfig, *, swe_agent_root: Path, dry_run: bool = False) -> None:
    scaffold_root = _scaffold_root()
    run_id = _build_run_id()
    root_context = {
        "run_id": run_id,
        "scaffold_root": str(scaffold_root),
        "swe_agent_root": str(swe_agent_root),
    }
    output_root = _resolve_path(config.output_dir, base_dir=swe_agent_root, **root_context)
    output_root.mkdir(parents=True, exist_ok=True)

    base_env = os.environ.copy()
    base_env.update(config.environment)
    base_env.setdefault("SWE_AGENT_ROOT", str(swe_agent_root))
    base_env.setdefault("SWE_BENCH_MODAL_SCAFFOLD_ROOT", str(scaffold_root))

    source_instances_path = _resolve_path(config.instances_path, base_dir=swe_agent_root, **root_context)
    wrapper_metadata = {
        "name": config.name,
        "run_id": run_id,
        "scaffold_root": str(scaffold_root),
        "swe_agent_root": str(swe_agent_root),
        "output_dir": str(output_root),
        "instances_path": str(source_instances_path),
        "num_samples": config.num_samples,
        "start_sample": config.start_sample,
        "num_workers": config.num_workers,
    }
    (output_root / "wrapper_run_metadata.json").write_text(json.dumps(wrapper_metadata, indent=2))
    all_instance_ids = _load_instance_ids(source_instances_path)
    resolved_per_sample: list[set[str]] = []
    sample_reports: list[dict[str, Any]] = []

    for sample_idx in range(config.start_sample, config.start_sample + config.num_samples):
        sample_output_dir = output_root / f"sample_{sample_idx:03d}"
        sample_output_dir.mkdir(parents=True, exist_ok=True)
        instances_path_for_sample = _prepare_instances_path(
            source_instances_path,
            sample_output_dir=sample_output_dir,
            dry_run=dry_run,
        )
        context = _build_context(
            config,
            scaffold_root=scaffold_root,
            swe_agent_root=swe_agent_root,
            sample_idx=sample_idx,
            sample_output_dir=sample_output_dir,
        )
        context["run_id"] = run_id
        context["instances_path"] = str(instances_path_for_sample)
        preds_path = Path(context["preds_path"])
        patches_path = Path(context["patches_path"])
        evaluation_output_dir = Path(context["evaluation_output_dir"])
        evaluation_output_dir.mkdir(parents=True, exist_ok=True)
        sample_metadata = {
            "name": config.name,
            "run_id": run_id,
            "sample_idx": sample_idx,
            "sample_output_dir": str(sample_output_dir),
            "original_instances_path": str(source_instances_path),
            "instances_path": str(instances_path_for_sample),
        }
        (sample_output_dir / "sample_metadata.json").write_text(json.dumps(sample_metadata, indent=2))

        sweagent_command = config.sweagent_command.format(**context)
        _run_shell(sweagent_command, cwd=swe_agent_root, env=base_env, dry_run=dry_run)

        if config.auto_merge_predictions:
            _merge_predictions(
                sample_output_dir,
                swe_agent_root=swe_agent_root,
                repo_root=swe_agent_root,
                preds_path=preds_path,
                env=base_env,
                dry_run=dry_run,
            )

        if config.auto_convert_predictions and preds_path.exists():
            _convert_predictions(
                scaffold_root=scaffold_root,
                swe_agent_root=swe_agent_root,
                preds_path=preds_path,
                patches_path=patches_path,
                prefix=config.prefix,
                env=base_env,
                dry_run=dry_run,
            )

        eval_summary_path = None
        resolved_ids: set[str] | None = None
        if config.swebench_command and (dry_run or patches_path.exists()):
            swebench_command = config.swebench_command.format(**context)
            _run_shell(swebench_command, cwd=swe_agent_root, env=base_env, dry_run=dry_run)
            if config.evaluation_results_glob:
                eval_summary_path = _find_eval_summary(sample_output_dir, config.evaluation_results_glob)
                if eval_summary_path is not None:
                    resolved_ids = _extract_resolved_ids(eval_summary_path)
        elif config.swebench_command:
            print(f"Skipping evaluator for sample_{sample_idx:03d}: patch file not found at {patches_path}")

        resolved_per_sample.append(resolved_ids or set())
        sample_reports.append(
            {
                "sample_idx": sample_idx,
                "sample_output_dir": str(sample_output_dir),
                "preds_path": str(preds_path) if preds_path.exists() or dry_run else "",
                "patches_path": str(patches_path) if patches_path.exists() or dry_run else "",
                "evaluation_summary_path": str(eval_summary_path) if eval_summary_path else "",
                "resolved_count": len(resolved_ids or set()),
            }
        )

    observed_pass_at_k: dict[str, float] = {}
    if all_instance_ids and resolved_per_sample:
        for k in range(1, len(resolved_per_sample) + 1):
            resolved_union: set[str] = set()
            for resolved_ids in resolved_per_sample[:k]:
                resolved_union.update(resolved_ids)
            observed_pass_at_k[f"pass@{k}"] = len(resolved_union) / len(all_instance_ids)

    report = {
        "name": config.name,
        "run_id": run_id,
        "output_dir": str(output_root),
        "num_samples": config.num_samples,
        "instances_path": config.instances_path,
        "original_instances_path": str(source_instances_path),
        "instance_count": len(all_instance_ids),
        "samples": sample_reports,
        "observed_pass_at_k": observed_pass_at_k,
    }
    (output_root / "consolidated_report.json").write_text(json.dumps(report, indent=2))
    print(f"Wrote consolidated report to {output_root / 'consolidated_report.json'}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path, help="Wrapper config YAML")
    parser.add_argument(
        "--swe-agent-root",
        type=Path,
        default=None,
        help="Path to the SWE-agent checkout where run-batch should execute. Defaults to $SWE_AGENT_ROOT or cwd.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print commands without executing them")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    config = _load_config(args.config)
    run_wrapper(config, swe_agent_root=_resolve_swe_agent_root(args.swe_agent_root), dry_run=args.dry_run)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as e:
        raise SystemExit(e.returncode) from e
    except Exception as e:
        raise SystemExit(f"Error: {e}") from e
