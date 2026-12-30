#!/usr/bin/env bash
# Isolated synthetic first run from either a Git checkout or a source archive.
set -euo pipefail
umask 077
src=$(cd "$(dirname "$0")/.." && pwd -P)
extra=()
unset PYTHONPATH PYTHONHOME VIRTUAL_ENV OMNIOCR_DSN OMNIOCR_DELETION_LEDGER OMNIOCR_PRIVATE_TMP \
  OMNIOCR_CUSTOM_ENGINES OMNIOCR_MINERU4_DIR OMNIOCR_MINERU4_PYTHON OMNIOCR_PADDLE_DIR OMNIOCR_VAR
if [[ $# == 2 && $1 == --paddle && -d $2 ]]; then
  OMNIOCR_PADDLE_DIR=$(cd "$2" && pwd -P)
  export OMNIOCR_PADDLE_DIR
  extra=(--extra paddle)
elif [[ $# != 0 ]]; then
  echo 'Usage: bash tools/first_run.sh [--paddle EXISTING_MODEL_DIRECTORY]' >&2
  exit 2
fi
command -v uv >/dev/null || { echo 'Install uv first: https://docs.astral.sh/uv/' >&2; exit 2; }
mkdir -p "$src/var/firstrun"
root=$(mktemp -d "$src/var/firstrun/run.XXXXXXXX")
echo "Run directory: $root"
if [[ -e "$src/.git" ]]; then
  git clone -q --depth 1 --no-local "$src" "$root/repo"
  src="$root/repo"
  echo "Clean clone: ${SECONDS}s"
fi
export UV_PROJECT_ENVIRONMENT="$root/env"
cd "$src"
uv sync --frozen --no-dev -q ${extra[@]+"${extra[@]}"}
echo "Environment ready: ${SECONDS}s elapsed"
cd "$root"
exec "$root/env/bin/python" -I "$src/tools/first_run.py"
