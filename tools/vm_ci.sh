#!/usr/bin/env bash
# Build turbohtml and run its test suite inside the VM a CI job boots for illumos or a BSD. The argument is the name of
# that system's Python.
set -euo pipefail

# /tmp is backed by memory and swap on illumos, and the suite's scratch files fill it
work=/var/tmp/turbohtml
mkdir -p "$work/tmp"
export TMPDIR="$work/tmp"
if [ "$(uname -s)" = SunOS ]; then
  # OmniOS builds its Python with a gcc release other than the default one, and setuptools asks for that compiler by
  # path
  export CC=gcc
  export PATH="/opt/ooce/bin:/usr/gnu/bin:$PATH"
fi

git config --global --add safe.directory "$PWD"
git config --global --add safe.directory "$PWD/tests/html5lib-tests"
bash tools/ci_test_data.sh

"$1" -m venv "$work/venv"
# shellcheck disable=SC1091
. "$work/venv/bin/activate"
python -m pip install --quiet --upgrade pip
# PyPI has no wheel of ninja for these systems and its source build fails on illumos; the build finds the system one
# psutil, which pyperf depends on and can run without, refuses to build on DragonFly BSD
python - > "$work/requirements.txt" << 'PY'
import sys
import tomllib

with open("pyproject.toml", "rb") as file:
    groups = tomllib.load(file)["dependency-groups"]
skipped = ("ninja", "pyperf") if sys.platform.startswith("dragonfly") else ("ninja",)
print("\n".join(line for line in groups["test"] + groups["test-native"] if not line.startswith(skipped)))
PY
python -m pip install --quiet --requirement "$work/requirements.txt" "lxml>=6.1.3"
if [ "$(uname -s)" = DragonFly ]; then
  python -m pip install --quiet --no-deps pyperf
fi
python -m pip install --quiet --no-deps .
PYTHONHASHSEED=0 python -m pytest -n logical --dist worksteal --durations 10 -p no:cacheprovider \
  --ignore=tests/conformance --ignore=tests/_html/fuzz/test_self_test.py tests
