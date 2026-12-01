#!/usr/bin/env python3
"""Turn the PERF lines of a Bluesim run (build_soc/run.log) into a table and a CSV row.

Usage: software/perf_report.py [--log build_soc/run.log] [--info build_soc/test_info.json]
                              [--csv FILE] [--label TEXT] [--freq-mhz 400] [--dram-gbps 10]

Cycle counts are RTL cycles; time and GOPS use --freq-mhz (an assumption until synthesis gives a real clock).
Traffic is counted at the memory per AXI master (fetch, load, store); CPU polling traffic is excluded.
"""
import argparse
import csv
import json
import os
import re
import sys

BEAT_BYTES = 16
PES = 256          # NUMROWS x NUMCOLS in src/commons/systolic.defines


def parse_log(path):
    perf, result = {}, None
    with open(path, errors="replace") as f:
        for line in f:
            m = re.search(r"PERF (\w+)=(\d+)", line)
            if m:
                perf[m.group(1)] = int(m.group(2))
            m = re.search(r"RESULT: (PASS|FAIL)", line)
            if m:
                result = m.group(1)
            if "TIMEOUT" in line:
                result = "TIMEOUT"
    return perf, result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--log", default="build_soc/run.log")
    ap.add_argument("--info", default="build_soc/test_info.json")
    ap.add_argument("--csv", default="")
    ap.add_argument("--label", default="")
    ap.add_argument("--quiet", action="store_true", help="do not print the table")
    ap.add_argument("--freq-mhz", type=float, default=400.0)
    ap.add_argument("--dram-gbps", type=float, default=10.0, help="effective DRAM bandwidth used for the roofline column")
    a = ap.parse_args()

    perf, result = parse_log(a.log)
    if result != "PASS" or "last_busy_cycle" not in perf:
        print("no valid PERF data (result: %s)" % result)
        return 1
    info = json.load(open(a.info)) if os.path.exists(a.info) else {}

    p = perf
    exec_cycles = p["last_busy_cycle"] - p["cfg_cycle"] + 1
    fetch_b = p["fetch_rd_beats"] * BEAT_BYTES
    load_b = p["load_rd_beats"] * BEAT_BYTES
    store_b = p["store_wr_beats"] * BEAT_BYTES
    data_b = load_b + store_b
    macs = info.get("macs", 0)
    ops = 2 * macs
    f_ghz = a.freq_mhz / 1000.0
    peak_gops = 2 * PES * f_ghz
    time_us = exec_cycles / a.freq_mhz
    gops = ops / exec_cycles * f_ghz if exec_cycles else 0.0
    oi = ops / data_b if data_b else 0.0
    bw = data_b / exec_cycles * a.freq_mhz / 1000.0 if exec_cycles else 0.0   # GB/s
    roof = min(peak_gops, oi * a.dram_gbps)
    row = {
        "label": a.label, "result": result,
        "exec_cycles": exec_cycles, "time_us": round(time_us, 3),
        "busy_load": p["busy_load"], "busy_gemm": p["busy_gemm"], "busy_alu": p["busy_alu"],
        "busy_store": p["busy_store"], "busy_any": p["busy_any"], "overlap_load_gemm": p["overlap_load_gemm"],
        "fetch_bytes": fetch_b, "load_bytes": load_b, "store_bytes": store_b,
        "macs": macs, "ops": ops,
        "pe_util_exec_pct": round(100.0 * macs / (PES * exec_cycles), 2) if exec_cycles else 0,
        "pe_util_gemm_pct": round(100.0 * macs / (PES * p["busy_gemm"]), 2) if p["busy_gemm"] else 0,
        "gops": round(gops, 3), "peak_gops": round(peak_gops, 1),
        "op_intensity_ops_per_byte": round(oi, 3), "achieved_gbps": round(bw, 3),
        "roofline_gops": round(roof, 3), "pct_of_roofline": round(100.0 * gops / roof, 1) if roof else 0,
        "mem_lat": info.get("mem_lat", 0), "mem_bw_bytes_per_cycle": info.get("mem_bw_bytes_per_cycle", 0),
        "freq_mhz": a.freq_mhz, "dram_gbps_assumed": a.dram_gbps,
    }
    if not a.quiet:
        w = max(len(k) for k in row)
        for k, v in row.items():
            print("%-*s  %s" % (w, k, v))
    if a.csv:
        new = not os.path.exists(a.csv)
        with open(a.csv, "a", newline="") as f:
            wr = csv.DictWriter(f, fieldnames=list(row))
            if new:
                wr.writeheader()
            wr.writerow(row)
    return 0


if __name__ == "__main__":
    sys.exit(main())
