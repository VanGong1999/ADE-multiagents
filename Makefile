.PHONY: dependency-audit preview-package check fmt lint type test trace web-check pg-start pg-stop supply-chain coverage release-check

UV ?= uv

check: lint type test trace

fmt:
	$(UV) run ruff format src tests tools examples web/bundle.py

lint:
	$(UV) run ruff format --check src tests tools examples web/bundle.py
	$(UV) run ruff check src tests tools examples web/bundle.py

type:
	$(UV) run mypy

test:
	$(UV) run pytest -m "not live" -q

trace:
	$(UV) run python tools/check_traceability.py

web-check:
	npm --prefix web ci && npm --prefix web run test && npm --prefix web run build && npm --prefix web run e2e

supply-chain:
	$(MAKE) -k dependency-audit preview-package

dependency-audit:
	$(UV) lock --check
	npm --prefix web ci --dry-run >/dev/null
	$(UV) run --extra ppocr python tools/sbom.py --check
	$(UV) run python tools/secret_scan.py
	tools/vuln_scan.sh

coverage:
	@mkdir -p var
	@set -eu; run_dir=$$(mktemp -d "$$PWD/var/coverage.XXXXXX"); \
	  echo "Coverage evidence $$run_dir"; \
	  COVERAGE_FILE="$$run_dir/.coverage" $(UV) run pytest -m "not live" -q -p no:cacheprovider --cov=omniocr --cov-report=json:"$$run_dir/parent.json" --cov-report=term:skip-covered; \
	  $(UV) run python tools/measure_parser_coverage.py "$$run_dir/.coverage" "$$run_dir/parser"; \
	  cp "$$run_dir/parser/coverage.json" var/coverage.json; \
	  $(UV) run python tools/coverage_gate.py "$$run_dir/parser/coverage.json"

release-check: lint type trace coverage supply-chain web-check

pg-start:
	ops/pg/pg_ctl.sh start

pg-stop:
	ops/pg/pg_ctl.sh stop


preview-package:
	@test -x web/node_modules/.bin/vite || npm --prefix web ci
	npm --prefix web run build
	$(UV) run --locked python tools/check_preview_package.py --report var/phase7-preview/check.json
