SWE_AGENT_ROOT ?= ../SWE-agent
PYTHON ?= python3
WRAPPER := $(PYTHON) sweagent_wrapper.py --swe-agent-root $(SWE_AGENT_ROOT)
PATCH := $(CURDIR)/patches/sweagent-modal-runtime.patch

.PHONY: apply-patch test-patch generate-instances generate-smoke-1 generate-smoke-3 smoke-1 smoke-3 formal rerun8

apply-patch:
	git -C $(SWE_AGENT_ROOT) apply $(PATCH)

test-patch:
	pytest $(SWE_AGENT_ROOT)/tests/test_swerex_compat.py

generate-instances:
	$(PYTHON) helper_code/generate_sweagent_instances.py \
		--output-path $(SWE_AGENT_ROOT)/data/swebench_pro_instances.yaml

generate-smoke-1:
	$(PYTHON) helper_code/generate_sweagent_instances.py \
		--max-instances 1 \
		--output-path $(SWE_AGENT_ROOT)/data/swebench_pro_modal_smoke_1.yaml

generate-smoke-3:
	$(PYTHON) helper_code/generate_sweagent_instances.py \
		--max-instances 3 \
		--output-path $(SWE_AGENT_ROOT)/data/swebench_pro_modal_smoke_3.yaml

smoke-1:
	$(WRAPPER) --config configs/qwen3_coder_plus_modal_smoke_1.yaml

smoke-3:
	$(WRAPPER) --config configs/qwen3_coder_plus_modal_smoke_3.yaml

formal:
	$(WRAPPER) --config configs/qwen3_coder_plus_modal_full.yaml

rerun8:
	$(WRAPPER) --config configs/qwen3_coder_plus_modal_rerun8.yaml
