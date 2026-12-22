#!/bin/sh
# The checks a change must pass before it is pushed -- the same ones CI runs.
#
#   scripts/check.sh          ruff lint + format, then the full Python suite
#   scripts/check.sh --fast   ruff only (what the pre-commit hook runs)
#   scripts/check.sh --cov    also measure branch coverage (what CI's test job reports)
#   scripts/check.sh --dash   also the shell-loop tests under dash, the image's /bin/sh, in a
#                             throwaway Debian container (needs docker and uv; CI's Ubuntu
#                             runner is already dash, a bash workstation is not)
#
# Uses uv when it is installed (no virtualenv to manage), else the current python3. Every tool
# version comes from pyproject's `test`/`lint` dependency groups through uv.lock: there is no
# second list of `==` pins here to drift out of step with CI or with the image.
set -eu
cd "$(dirname "$0")/.."

WORKERS=${CHECK_WORKERS:-4} # parallel test workers (pytest-xdist); 0 runs serially
PY=${CHECK_PYTHON:-3.13}
COV=0
[ "${1:-}" = "--cov" ] && COV=1

run_ruff() {
	if command -v uv >/dev/null 2>&1; then
		uv run -q --frozen --python "$PY" --group lint ruff check .
		uv run -q --frozen --python "$PY" --group lint ruff format --check .
	else
		python3 -m ruff check .
		python3 -m ruff format --check .
	fi
}

run_pytest() {
	# addopts="" so the summary line ("N passed") is printed: pyproject sets -q, and -q twice hides it.
	if command -v uv >/dev/null 2>&1; then
		if [ "$COV" = "1" ]; then
			uv run -q --frozen --python "$PY" --group test \
				pytest -o addopts="" -q -p no:cacheprovider -n "$WORKERS" --cov=dubtitlerr --cov-branch
		else
			uv run -q --frozen --python "$PY" --group test \
				pytest -o addopts="" -q -p no:cacheprovider -n "$WORKERS"
		fi
	else
		if [ "$COV" = "1" ]; then
			python3 -m pytest -o addopts="" -q -p no:cacheprovider --cov=dubtitlerr --cov-branch
		else
			python3 -m pytest -o addopts="" -q -p no:cacheprovider
		fi
	fi
}

echo "== ruff"
run_ruff
[ "${1:-}" = "--fast" ] && exit 0

echo "== pytest (python $PY)"
run_pytest

if [ "${1:-}" = "--dash" ]; then
	if ! command -v uv >/dev/null 2>&1; then
		echo "== shell loops under dash: skipped (needs uv to export the locked package set)"
		echo "== all checks passed"
		exit 0
	fi
	echo "== shell loops under dash"
	# The container installs the lock's own export, so the dash run uses the same pytest,
	# pysubs2 and jellyfish as the image rather than a hand-typed set that can go stale.
	REQ=$(mktemp)
	trap 'rm -f "$REQ"' EXIT INT TERM
	uv export -q --frozen --no-dev --group test --no-emit-project --format requirements-txt -o "$REQ" >/dev/null
	docker run --rm -v "$PWD":/src:ro -v "$REQ":/req.txt:ro python:3.13-slim sh -c '
		cp -r /src /w && cd /w &&
		pip install -q --root-user-action=ignore --require-hashes -r /req.txt >/dev/null 2>&1 &&
		python -m pytest -o addopts="" -q -p no:cacheprovider tests/test_merge_pass.py tests/test_merge_pass_app_dir.py \
			tests/test_soft_stop.py tests/test_gen_loop_requests.py tests/test_gen_loop_runtime_env.py \
			tests/test_heartbeat_shell.py tests/test_heartbeat_http.py'
fi
echo "== all checks passed"
