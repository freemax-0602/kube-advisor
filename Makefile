.DEFAULT_GOAL := help
PYTHON ?= python3
STAND_ACTIONS := up init check test logs down
.PHONY: $(addprefix integration-,$(STAND_ACTIONS))
$(addprefix integration-,$(STAND_ACTIONS)): integration-%:
	@$(PYTHON) deploy/integration/stand.py $*

.PHONY: help
help:
	@echo "Stand targets: $(addprefix integration-,$(STAND_ACTIONS))"
