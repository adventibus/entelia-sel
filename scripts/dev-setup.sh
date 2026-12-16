#!/usr/bin/env bash
# A development environment: .venv with the SDK from a sibling entelia checkout (../entelia, or
# $ENTELIA), the shared library and every package editable, and the engine binaries built there.
set -euo pipefail
cd "$(dirname "$0")/.."
ENTELIA="${ENTELIA:-../entelia}"
uv venv -q --python 3.12 .venv
VIRTUAL_ENV=.venv uv pip install -q -e "$ENTELIA/sdk/python[test]" -e std -e conformance -e tools/packages $(for p in packages/*/; do echo "-e $p"; done) anthropic
(cd "$ENTELIA" && cargo build -q -p entelia-server && cargo build -q --release -p entelia-test-oracle --bin oracle-check)
E="$(cd "$ENTELIA" && pwd)/target"
echo "export ENTELIA_SERVER_BIN=$E/debug/entelia-server ENTELIA_ORACLE_BIN=$E/release/oracle-check"
