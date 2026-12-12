#!/bin/bash
# End-to-end acceptance for the recording-window delivery.
#
# Runs the public unit tests, then fixtures -> select -> verify -> negative
# evidence -> footprint. Every path is explicit; nothing is executed from a
# directory containing untrusted data.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

echo "============================================================"
echo "[1/6] unit tests (pysubs2.sampler + toolkit)"
echo "============================================================"
python3 -m pytest tests/test_sampler.py windowkit/tests -q

echo
echo "============================================================"
echo "[2/6] regenerate the deterministic fixture"
echo "============================================================"
rm -rf windowkit/fixtures
python3 -I windowkit/make_fixtures.py windowkit/fixtures

echo
echo "============================================================"
echo "[3/6] select windows and extract clips"
echo "============================================================"
rm -rf artifacts/delivery
python3 -I windowkit/run_select.py select \
    --config windowkit/fixtures/session.json \
    --out artifacts/delivery

echo
echo "============================================================"
echo "[4/6] terminal acceptance: theory, playable clips, real window count"
echo "============================================================"
python3 -I windowkit/run_select.py verify \
    --manifest artifacts/delivery/manifest.json \
    --out artifacts/delivery/verify.json

echo
echo "============================================================"
echo "[5/6] negative controls and seam evidence"
echo "============================================================"
python3 -I windowkit/demo_naive_failure.py windowkit/fixtures artifacts/delivery

echo
echo "============================================================"
echo "[6/6] footprint: selection memory and streamed extraction"
echo "============================================================"
python3 -I windowkit/measure_footprint.py artifacts/footprint

echo
echo "ACCEPTANCE OK"
