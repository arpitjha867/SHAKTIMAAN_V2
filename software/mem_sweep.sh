#!/usr/bin/env bash
# Sweeps the DRAM-like memory model (read latency in cycles, shared bandwidth in bytes/cycle) for one test.
# Usage: software/mem_sweep.sh "<generator test args>" [out.csv]
#   e.g. software/mem_sweep.sh "--test conv3x3 --size 8" build_soc/mem_sweep.csv
# At 400 MHz: 1 byte/cycle = 0.4 GB/s (25 B/cycle = 10 GB/s), 30 cycles = 75 ns.
set -u
cd "$(dirname "$0")/.."
test_args=${1:---test conv3x3 --size 8}
csv=${2:-build_soc/mem_sweep.csv}
mkdir -p "$(dirname "$csv")"
rm -f "$csv"
# latency(cycles) bandwidth(bytes/cycle, 0 = unlimited)
points=("0 0" "15 25" "30 25" "60 25" "30 12" "30 6" "30 3" "0 3")
for p in "${points[@]}"; do
  set -- $p
  out=$(make soc_run SOC_ARGS="$test_args --mem-lat $1 --mem-bw $2" 2>&1 | grep "RESULT\|TIMEOUT\|^Error" | head -1)
  if [[ "$out" == RESULT:\ PASS* ]]; then
    python3 software/perf_report.py --quiet --csv "$csv" --label "$test_args lat=$1 bw=$2"
    echo "lat=$1 bw=$2: ok"
  else
    echo "lat=$1 bw=$2: FAILED ($out)"
  fi
done
echo "wrote $csv"
