#!/bin/sh
# Vigie's checks before a restart or a commit: the unit tests and, beside them, the tests inside a real Home
# Assistant; ruff; pyright (against the Home Assistant version from PyPI, the same as HA OS runs once updated);
# then each script's syntax (node; the unit tests check the panel's as the one script they are served as).
# Each must pass with nothing reported.
# Run from anywhere: ./tools/vigie_check.sh
set -e
cd "$(dirname "$0")/.."

# The tests that need a real Home Assistant (test_config_store.py, test_ha_safety.py, test_ha_drill.py,
# test_ha_images.py, test_ha_hazards.py, test_ha_offline.py, test_ha_upkeep.py, test_ha_duress.py), in the background, by 4 workers: they mostly wait.
# HA's dependencies are listed by hand; habluetooth is pinned to the version this Home Assistant expects.
ha_out=$(mktemp)
uv run --no-project --python 3.14 --with pytest-homeassistant-custom-component --with home-assistant-frontend \
  --with pyyaml --with habluetooth==7.2.1 --with icmplib --with mutagen --with ha-ffmpeg --with pymicro-vad \
  --with pyspeex-noise --with numpy --with pytest-xdist \
  pytest -p no:cacheprovider -p pytest_homeassistant_custom_component -o asyncio_mode=auto -q -n 4 \
  tests/vigie/test_config_store.py tests/vigie/test_ha_safety.py tests/vigie/test_ha_drill.py tests/vigie/test_ha_images.py tests/vigie/test_ha_hazards.py tests/vigie/test_ha_offline.py tests/vigie/test_ha_upkeep.py tests/vigie/test_ha_duress.py >"$ha_out" 2>&1 &
ha_pid=$!
trap 'kill "$ha_pid" 2>/dev/null || true; rm -f "$ha_out"' EXIT

echo "== pytest"
uv run --no-project --python 3.14 --with pytest --with pyyaml pytest -p no:cacheprovider tests/vigie -q \
  --ignore tests/vigie/test_config_store.py --ignore tests/vigie/test_ha_safety.py --ignore tests/vigie/test_ha_drill.py --ignore tests/vigie/test_ha_images.py \
  --ignore tests/vigie/test_ha_hazards.py --ignore tests/vigie/test_ha_offline.py --ignore tests/vigie/test_ha_upkeep.py --ignore tests/vigie/test_ha_duress.py
echo "== ruff"
uv run --no-project --python 3.14 --with ruff ruff check custom_components/vigie_alarm --select F,E9
echo "== pyright"
uv run --no-project --python 3.14 --with homeassistant --with icmplib --with pyright pyright
echo "== scripts (syntax)"
if command -v node >/dev/null; then
  for f in custom_components/vigie_alarm/www/js/*.js custom_components/vigie_alarm/cards/*.js; do node --check "$f"; done
else
  echo "node not installed: skipped"
fi
echo "== pytest, in Home Assistant"
ha_rc=0
wait "$ha_pid" || ha_rc=$?
cat "$ha_out"
if [ "$ha_rc" -ne 0 ]; then exit "$ha_rc"; fi
if grep -q "skipped" "$ha_out"; then echo "tests were skipped: Home Assistant's test package didn't load"; exit 1; fi
