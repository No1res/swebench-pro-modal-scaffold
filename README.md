# Motivation

In mainland China, running the SWE-bench family locally can be challenging because of uncontrollable network constraints, especially inside Docker containers. To avoid these issues, we use Modal to provide a more stable execution environment.

# SWE-bench Pro Modal Scaffold

This repo is a companion scaffold for running SWE-bench Pro on top of an
existing `SWE-agent` checkout with Modal sandboxes.

It packages the orchestration layer that proved stable in practice:

- a wrapper around `sweagent run-batch`
- helpers for instance generation, prediction conversion, and rerun finalization
- config templates for smoke, formal, and `8`-worker reruns
- a patch file for the required `SWE-agent` / `SWE-ReX` compatibility fixes

It is intentionally not a fork of `SWE-agent`. The expected workflow is:

1. keep a normal upstream-ish `SWE-agent` checkout
2. apply the patch from this repo
3. run this scaffold against that checkout via `--swe-agent-root`

## What The Patch Changes

`patches/sweagent-modal-runtime.patch` only changes harness / control-plane behavior:

- adds `sweagent.utils.swerex_compat`
- patches Docker and Modal bootstrap behavior for `SWE-ReX`
- adds proxy-aware remote runtime requests for `modal.host`
- bounds sandbox creation so runs fail fast instead of silently hanging
- fixes Modal cleanup so finished sandboxes do not linger
- switches `SWEEnv` to a reusable `asyncio.Runner` to avoid event-loop teardown issues

It does not modify:

- benchmark repositories
- benchmark tasks or statements
- evaluator logic
- test contents inside benchmark repos

## Layout

- `sweagent_wrapper.py`
- `helper_code/generate_sweagent_instances.py`
- `helper_code/convert_preds_to_swebench_pro.py`
- `helper_code/finalize_swebench_pro_run.py`
- `configs/qwen3_coder_plus_dashscope.yaml`
- `configs/qwen3_coder_plus_modal_smoke_1.yaml`
- `configs/qwen3_coder_plus_modal_smoke_3.yaml`
- `configs/qwen3_coder_plus_modal_full.yaml`
- `configs/qwen3_coder_plus_modal_rerun8.yaml`
- `patches/sweagent-modal-runtime.patch`

## Prerequisites

- a working `SWE-agent` checkout
- Modal CLI auth: `modal setup`
- Modal runtime support in the same Python environment as `SWE-agent`, for example:
  `pip install 'swe-rex[modal]'`
- a model API key, e.g. `DASHSCOPE_API_KEY` for the provided Qwen3 example

If you run behind a local proxy:

- export `HTTP_PROXY` / `HTTPS_PROXY`
- keep `NO_PROXY` limited to loopback, e.g. `127.0.0.1,localhost`
- do not add `.modal.host` / `modal.com` to `NO_PROXY` in this setup, because
  the `node -> proxy -> modal.host` control-plane path needs the proxy

## Quickstart

### 1. Point the scaffold at your `SWE-agent` checkout

```bash
export SWE_AGENT_ROOT=/absolute/path/to/SWE-agent
export DASHSCOPE_API_KEY=...
```

You can also store the same values in shell startup files. See
[`.env.example`](./.env.example).

### 2. Apply the compatibility patch

```bash
git -C "$SWE_AGENT_ROOT" apply "$PWD/patches/sweagent-modal-runtime.patch"
```

Then reinstall or refresh the environment if needed:

```bash
pip install -e "$SWE_AGENT_ROOT"
pytest "$SWE_AGENT_ROOT/tests/test_swerex_compat.py"
```

### 3. Generate instances

Full test split:

```bash
python helper_code/generate_sweagent_instances.py \
  --output-path "$SWE_AGENT_ROOT/data/swebench_pro_instances.yaml"
```

Small smoke sets:

```bash
python helper_code/generate_sweagent_instances.py \
  --max-instances 1 \
  --output-path "$SWE_AGENT_ROOT/data/swebench_pro_modal_smoke_1.yaml"

python helper_code/generate_sweagent_instances.py \
  --max-instances 3 \
  --output-path "$SWE_AGENT_ROOT/data/swebench_pro_modal_smoke_3.yaml"
```

### 4. Run smoke or formal jobs

Single-instance smoke:

```bash
python sweagent_wrapper.py \
  --swe-agent-root "$SWE_AGENT_ROOT" \
  --config configs/qwen3_coder_plus_modal_smoke_1.yaml
```

Three-instance smoke:

```bash
python sweagent_wrapper.py \
  --swe-agent-root "$SWE_AGENT_ROOT" \
  --config configs/qwen3_coder_plus_modal_smoke_3.yaml
```

Formal single-worker run:

```bash
python sweagent_wrapper.py \
  --swe-agent-root "$SWE_AGENT_ROOT" \
  --config configs/qwen3_coder_plus_modal_full.yaml
```

Outputs land under the target `SWE-agent` checkout, for example:

```text
$SWE_AGENT_ROOT/trajectories/swebench_pro_qwen3_coder_plus_modal_full/run_...
```

## Rerun / Finalize Flow

Use `helper_code/finalize_swebench_pro_run.py` to merge a baseline run with one
or more retry runs, derive a new `rerun_instances.yaml`, and optionally invoke
the official evaluator.

Example:

```bash
python helper_code/finalize_swebench_pro_run.py \
  --main-run-dir "$SWE_AGENT_ROOT/trajectories/.../run_20260402_021840" \
  --retry-run-dir "$SWE_AGENT_ROOT/trajectories/.../run_20260402_071717" \
  --retry-run-dir "$SWE_AGENT_ROOT/trajectories/.../run_20260402_093615" \
  --original-instances-path "$SWE_AGENT_ROOT/data/swebench_pro_instances.yaml" \
  --merged-run-id my_merged_run \
  --output-dir "$SWE_AGENT_ROOT/trajectories/my_finalize" \
  --skip-eval
```

The helper keeps these statuses as final:

- `submitted`
- `submitted (exit_cost)`
- `submitted (exit_format)`

It retries:

- `submitted (exit_error)`
- instances whose logs hit runtime/harness patterns such as
  `ClientConnectorError`, `ServerDisconnectedError`, `Failed to interrupt session`,
  `ConnectionTimeoutError`, or `Modal sandbox creation timeout`
- instances that never landed any status

To launch an `8`-worker retry after finalize:

```bash
cp "$SWE_AGENT_ROOT/trajectories/my_finalize/rerun_instances.yaml" \
   "$SWE_AGENT_ROOT/data/rerun_instances.yaml"

python sweagent_wrapper.py \
  --swe-agent-root "$SWE_AGENT_ROOT" \
  --config configs/qwen3_coder_plus_modal_rerun8.yaml
```

## Makefile Shortcuts

The provided `Makefile` wraps the common commands:

- `make apply-patch SWE_AGENT_ROOT=/path/to/SWE-agent`
- `make test-patch SWE_AGENT_ROOT=/path/to/SWE-agent`
- `make generate-instances SWE_AGENT_ROOT=/path/to/SWE-agent`
- `make generate-smoke-1 SWE_AGENT_ROOT=/path/to/SWE-agent`
- `make generate-smoke-3 SWE_AGENT_ROOT=/path/to/SWE-agent`
- `make smoke-1 SWE_AGENT_ROOT=/path/to/SWE-agent`
- `make smoke-3 SWE_AGENT_ROOT=/path/to/SWE-agent`
- `make formal SWE_AGENT_ROOT=/path/to/SWE-agent`
- `make rerun8 SWE_AGENT_ROOT=/path/to/SWE-agent`

## Notes

- The wrapper writes `wrapper_run_metadata.json` at the run root and
  `sample_metadata.json` under each sample directory.
- The wrapper reconstructs `preds.json` from run artifacts, converts them into
  SWE-bench Pro patch format, and can run the official evaluator if
  `swebench_command` is configured.
- The provided model config is only an example. If you use another
  OpenAI-compatible endpoint, duplicate
  [`configs/qwen3_coder_plus_dashscope.yaml`](./configs/qwen3_coder_plus_dashscope.yaml)
  and swap the model-specific fields.
