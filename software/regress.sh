#!/usr/bin/env bash
# Runs the SoC regression: every test is compiled/generated with `make soc_run` and checked against the Python golden model.
# Usage: software/regress.sh            (from the repo root, with BSC 2021.12.1 on PATH)
# Output: a table on stdout, build_soc/regression.csv (test, result, exec cycles) and build_soc/regression_perf.csv (full PERF metrics).
set -u
cd "$(dirname "$0")/.."
mkdir -p build_soc
csv=build_soc/regression.csv
echo "test,result,cycles" > "$csv"
rm -f build_soc/regression_perf.csv
pass=0; fail=0

tests=(
  "--test gemm1x1 --pixels 1"
  "--test gemm1x1 --pixels 2"
  "--test gemm1x1 --pixels 3"
  "--test gemm1x1 --pixels 64"
  "--test gemm1x1 --pixels 255 --seed 4"
  "--test gemm1x1 --pixels 4 --preload 1"
  "--test gemm1x1 --pixels 128 --preload 1 --seed 3"
  "--test relu --pixels 16"
  "--test relu --pixels 255 --seed 9"
  "--test alu --alu max --imm 20 --pixels 8"
  "--test alu --alu min --imm 100 --pixels 8"
  "--test alu --alu add --imm 50 --pixels 8"
  "--test conv3x3 --size 4 --seed 2"
  "--test conv3x3 --size 5 --seed 3"
  "--test conv3x3 --size 8"
  "--test conv3x3 --size 8 --relu 0"
  "--test conv3x3 --size 11 --seed 4"
  "--test conv3x3_s2 --size 5 --seed 5"
  "--test conv3x3_s2 --size 7"
  "--test conv --k 1 --size 8"
  "--test conv --k 1 --stride 2 --size 7"
  "--test conv --k 5 --cin 8 --size 4"
  "--test conv --k 5 --cin 8 --size 8 --seed 2"
  "--test conv --k 7 --stride 2 --cin 3 --cout 8 --size 7"
  "--test conv --cin 3 --cout 16 --size 8"
  "--test conv --cin 16 --cout 8 --size 8"
  "--test conv --k 1 --cout 12 --size 4"
  "--test pool --size 4 --seed 8"
  "--test pool --size 8"
  "--test pool --size 10 --seed 7"
  "--test conv --pool sum --size 8"
  "--test conv_cout32 --size 6 --seed 9"
  "--test conv_cout32 --size 8"
  "--test conv_cin32 --size 6 --seed 10"
  "--test conv_cin32 --size 8"
)

for args in "${tests[@]}"; do
  out=$(make soc_run SOC_ARGS="$args" 2>&1 | grep "RESULT\|TIMEOUT\|^Error\|Traceback" | head -1)
  if [[ "$out" == RESULT:\ PASS* ]]; then
    python3 software/perf_report.py --csv build_soc/regression_perf.csv --label "$args" --quiet
    cyc=$(python3 -c "import csv;print([r for r in csv.DictReader(open('build_soc/regression_perf.csv'))][-1]['exec_cycles'])")
    printf "PASS  %-58s %8s cycles\n" "$args" "$cyc"
    echo "\"$args\",PASS,$cyc" >> "$csv"; pass=$((pass+1))
  else
    printf "FAIL  %-58s %s\n" "$args" "${out:-no output}"
    echo "\"$args\",FAIL," >> "$csv"; fail=$((fail+1))
  fi
done
echo "----"; echo "passed: $pass   failed: $fail   (csv: $csv)"
[[ $fail -eq 0 ]]
