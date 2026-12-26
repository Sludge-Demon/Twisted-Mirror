#!/usr/bin/env bash
set -euo pipefail

project_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
runtime_venv="${project_root}/.venv"

if [[ ! -x "${runtime_venv}/bin/python" ]]; then
    python3 -m venv "${runtime_venv}"
    "${runtime_venv}/bin/python" -m pip install --upgrade pip
    "${runtime_venv}/bin/python" -m pip install -r "${project_root}/requirements.txt"
fi

exec "${runtime_venv}/bin/python" "${project_root}/run_twisted_mirror.py" "$@"
