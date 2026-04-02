#!/usr/bin/env python3
"""Finalize a SWE-bench Pro run, derive retry instances, and merge rerun predictions."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

RUNTIME_RETRY_PATTERNS = (
    "Failed to interrupt session",
    "ClientConnectorError",
    "ServerDisconnectedError",
    "ConnectionTimeoutError",
    "Modal sandbox creation timeout",
)
KEEP_FINAL_STATUSES = {"submitted", "submitted (exit_cost)", "submitted (exit_format)"}
RUNTIME_RETRY_STATUSES = {"submitted (exit_error)"}


def _resolve_sample_dir(run_dir: Path) -> Path:
    sample_dir = run_dir / "sample_000"
    return sample_dir if sample_dir.is_dir() else run_dir


def _load_structured_file(path: Path) -> Any:
    suffix = path.suffix.lower()
    if suffix in {".yaml", ".yml"}:
        return yaml.safe_load(path.read_text())
    return json.loads(path.read_text())


def _load_instances(path: Path) -> list[dict[str, Any]]:
    payload = _load_structured_file(path)
    if not isinstance(payload, list):
        raise TypeError(f"Expected a list in {path}, got {type(payload)}")
    return [item for item in payload if isinstance(item, dict)]


def _flatten_statuses(path: Path) -> dict[str, str]:
    payload = _load_structured_file(path) or {}
    statuses = payload.get("instances_by_exit_status", {}) if isinstance(payload, dict) else {}
    flattened: dict[str, str] = {}
    for status, instance_ids in statuses.items():
        if not isinstance(instance_ids, list):
            continue
        for instance_id in instance_ids:
            flattened[str(instance_id)] = str(status)
    return flattened


def _instance_log_path(sample_dir: Path, instance_id: str) -> Path:
    instance_dir = sample_dir / instance_id
    return instance_dir / f"{instance_id}.info.log"


def _log_hits_runtime_retry(log_path: Path) -> bool:
    if not log_path.exists():
        return False
    content = log_path.read_text(errors="replace")
    return any(pattern in content for pattern in RUNTIME_RETRY_PATTERNS)


def _classify_runs(main_run_dir: Path, retry_run_dirs: list[Path], original_instances_path: Path) -> dict[str, Any]:
    sample_dir = _resolve_sample_dir(main_run_dir)
    statuses_path = sample_dir / "run_batch_exit_statuses.yaml"
    if not statuses_path.exists():
        raise FileNotFoundError(f"Could not find status file at {statuses_path}")

    run_dirs = [main_run_dir, *retry_run_dirs]
    original_instances = _load_instances(original_instances_path)
    original_order = [str(item["instance_id"]) for item in original_instances if "instance_id" in item]
    status_by_instance: dict[str, str] = {}
    sample_dir_by_instance: dict[str, Path] = {}
    for run_dir in run_dirs:
        run_sample_dir = _resolve_sample_dir(run_dir)
        run_statuses_path = run_sample_dir / "run_batch_exit_statuses.yaml"
        if not run_statuses_path.exists():
            continue
        for instance_id, status in _flatten_statuses(run_statuses_path).items():
            status_by_instance[instance_id] = status
            sample_dir_by_instance[instance_id] = run_sample_dir
    landed_ids = set(status_by_instance)

    runtime_retry: list[str] = []
    keep_as_final: list[str] = []
    for instance_id in original_order:
        status = status_by_instance.get(instance_id)
        if status is None:
            continue
        latest_sample_dir = sample_dir_by_instance.get(instance_id, sample_dir)
        log_retry = _log_hits_runtime_retry(_instance_log_path(latest_sample_dir, instance_id))
        if status in RUNTIME_RETRY_STATUSES or log_retry:
            runtime_retry.append(instance_id)
        elif status in KEEP_FINAL_STATUSES:
            keep_as_final.append(instance_id)

    unfinished = [instance_id for instance_id in original_order if instance_id not in landed_ids]
    rerun_set = [instance_id for instance_id in original_order if instance_id in set(runtime_retry) | set(unfinished)]

    return {
        "sample_dir": sample_dir,
        "status_by_instance": status_by_instance,
        "sample_dir_by_instance": {key: str(value) for key, value in sample_dir_by_instance.items()},
        "keep_as_final": keep_as_final,
        "runtime_retry": runtime_retry,
        "unfinished": unfinished,
        "rerun_set": rerun_set,
        "original_instances": original_instances,
    }


def _write_rerun_instances(
    instances: list[dict[str, Any]], rerun_ids: set[str], output_path: Path, *, dry_run: bool
) -> list[dict[str, Any]]:
    rerun_instances = [item for item in instances if str(item.get("instance_id")) in rerun_ids]
    if not dry_run:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(yaml.safe_dump(rerun_instances, sort_keys=False, allow_unicode=True))
    return rerun_instances


def _merge_prediction_dirs(directories: list[Path], output_path: Path, *, dry_run: bool) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for directory in directories:
        sample_dir = _resolve_sample_dir(directory)
        for pred_path in sorted(sample_dir.rglob("*.pred")):
            payload = json.loads(pred_path.read_text())
            instance_id = str(payload["instance_id"])
            if "model_patch" not in payload:
                continue
            payload["model_patch"] = str(payload["model_patch"]) if payload["model_patch"] is not None else ""
            merged[instance_id] = payload
    if not dry_run:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(merged, indent=2, ensure_ascii=False))
    return merged


def _convert_predictions_to_patches(
    merged_predictions: dict[str, Any],
    *,
    prefix: str,
    output_path: Path,
    dry_run: bool,
) -> list[dict[str, str]]:
    patches: list[dict[str, str]] = []
    for instance_id in sorted(merged_predictions):
        payload = merged_predictions[instance_id]
        patch = ""
        for key in ("model_patch", "patch", "submission"):
            value = payload.get(key)
            if value is not None:
                patch = str(value)
                break
        patches.append({"instance_id": instance_id, "patch": patch, "prefix": prefix})
    if not dry_run:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(patches, indent=2, ensure_ascii=False))
    return patches


def _required_arg(value: str | None, *, name: str) -> str:
    if value:
        return value
    raise SystemExit(f"Missing required value for {name}")


def _run_eval(args: argparse.Namespace, *, patches_path: Path, output_dir: Path, dry_run: bool) -> Path:
    swebench_repo_dir = Path(_required_arg(args.swebench_repo_dir, name="--swebench-repo-dir"))
    raw_sample_path = Path(_required_arg(args.raw_sample_path, name="--raw-sample-path"))
    scripts_dir = Path(_required_arg(args.scripts_dir, name="--scripts-dir"))
    dockerhub_username = _required_arg(args.dockerhub_username, name="--dockerhub-username")

    command = [
        sys.executable,
        str(swebench_repo_dir / "swe_bench_pro_eval.py"),
        f"--raw_sample_path={raw_sample_path}",
        f"--patch_path={patches_path}",
        f"--output_dir={output_dir}",
        f"--scripts_dir={scripts_dir}",
        f"--num_workers={args.eval_workers}",
        f"--dockerhub_username={dockerhub_username}",
        "--redo",
        "--use_local_docker",
    ]
    if dry_run:
        print("$", " ".join(command))
        return output_dir / "eval_results.json"
    env = os.environ.copy()
    subprocess.run(command, cwd=swebench_repo_dir, env=env, check=True)
    return output_dir / "eval_results.json"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--main-run-dir", required=True, type=Path)
    parser.add_argument("--original-instances-path", required=True, type=Path)
    parser.add_argument("--retry-run-dir", action="append", default=[], type=Path)
    parser.add_argument("--merged-run-id", required=True)
    parser.add_argument("--prefix", default="qwen3_coder_plus_modal")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--skip-eval", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--swebench-repo-dir", default=os.environ.get("SWEBENCH_PRO_EVAL_ROOT"))
    parser.add_argument("--raw-sample-path", default=os.environ.get("SWEBENCH_PRO_RAW_SAMPLE_PATH"))
    parser.add_argument("--scripts-dir", default=os.environ.get("SWEBENCH_PRO_SCRIPTS_DIR"))
    parser.add_argument("--dockerhub-username", default=os.environ.get("SWEBENCH_PRO_DOCKERHUB_USERNAME"))
    parser.add_argument("--eval-workers", default=os.environ.get("SWEBENCH_PRO_EVAL_WORKERS", "8"))
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    main_run_dir = args.main_run_dir.resolve()
    original_instances_path = args.original_instances_path.resolve()
    output_dir = args.output_dir.resolve() if args.output_dir else main_run_dir.parent / f"finalize_{args.merged_run_id}"
    output_dir.mkdir(parents=True, exist_ok=True)

    retry_run_dirs = [run_dir.resolve() for run_dir in args.retry_run_dir]
    classification = _classify_runs(main_run_dir, retry_run_dirs, original_instances_path)
    rerun_instances_path = output_dir / "rerun_instances.yaml"
    rerun_instances = _write_rerun_instances(
        classification["original_instances"],
        set(classification["rerun_set"]),
        rerun_instances_path,
        dry_run=args.dry_run,
    )

    prediction_roots = [main_run_dir.resolve(), *retry_run_dirs]
    merged_predictions_path = output_dir / "merged_preds.json"
    merged_predictions = _merge_prediction_dirs(prediction_roots, merged_predictions_path, dry_run=args.dry_run)

    merged_patches_path = output_dir / "merged_patches.json"
    _convert_predictions_to_patches(
        merged_predictions,
        prefix=args.prefix,
        output_path=merged_patches_path,
        dry_run=args.dry_run,
    )

    eval_results_path = ""
    if not args.skip_eval:
        eval_output_dir = output_dir / "evaluation"
        result_path = _run_eval(args, patches_path=merged_patches_path, output_dir=eval_output_dir, dry_run=args.dry_run)
        eval_results_path = str(result_path)

    report = {
        "main_run_dir": str(main_run_dir),
        "original_instances_path": str(original_instances_path),
        "retry_run_dirs": [str(path) for path in retry_run_dirs],
        "merged_run_id": args.merged_run_id,
        "keep_as_final": classification["keep_as_final"],
        "runtime_retry": classification["runtime_retry"],
        "unfinished": classification["unfinished"],
        "rerun_set": classification["rerun_set"],
        "rerun_instances_path": str(rerun_instances_path),
        "rerun_instance_count": len(rerun_instances),
        "merged_predictions_path": str(merged_predictions_path),
        "merged_patches_path": str(merged_patches_path),
        "eval_results_path": eval_results_path,
    }
    (output_dir / "finalize_report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False))
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        raise SystemExit(f"Error: {e}") from e
