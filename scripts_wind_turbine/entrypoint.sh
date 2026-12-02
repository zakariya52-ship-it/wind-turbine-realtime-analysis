#!/bin/sh
set -eu

GENERATOR_RESTART_INTERVAL_SECONDS="${GENERATOR_RESTART_INTERVAL_SECONDS:-5}"

python Turibne_101_Data_Generator.py &
pid1=$!
python Turibne_102_Data_Generator.py &
pid2=$!
python Turibne_103_Data_Generator.py &
pid3=$!

trap 'kill "$pid1" "$pid2" "$pid3" 2>/dev/null || true' TERM INT

while true; do
  if ! kill -0 "$pid1" 2>/dev/null; then
    python Turibne_101_Data_Generator.py &
    pid1=$!
  fi
  if ! kill -0 "$pid2" 2>/dev/null; then
    python Turibne_102_Data_Generator.py &
    pid2=$!
  fi
  if ! kill -0 "$pid3" 2>/dev/null; then
    python Turibne_103_Data_Generator.py &
    pid3=$!
  fi
  sleep "$GENERATOR_RESTART_INTERVAL_SECONDS"
done
