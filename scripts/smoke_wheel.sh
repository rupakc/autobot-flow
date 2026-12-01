#!/usr/bin/env bash
# Install the built wheel in a clean environment, then simulate the example. No model is called.
set -euo pipefail
wheel="$(cd "$1" && pwd)/$(cd "$1" && ls autobot_flow-*.whl)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
cd "$work"
uv venv -q env
uv pip install -q --python env/bin/python "$wheel"
env/bin/autobot-flow --version
env/bin/autobot-flow doctor > /dev/null
env/bin/autobot-flow init demo --model claude-code:default
cd demo
../env/bin/autobot-flow simulate
../env/bin/autobot-flow show > /dev/null
../env/bin/autobot-flow serve --check
test ! -e brief.md
echo "smoke test passed"
