#!/usr/bin/env python3
"""Reduce a Bluesim log made with the trace instrumentation (docs/report/data/trace_instrumentation.patch) to small CSVs.

Usage: software/trace_extract.py LOG NAME [--out docs/report/data]
Writes NAME_events.csv (cycle relative to the first LOAD, unit, START/DONE) and, if the log has per-PE events,
NAME_pe_gemm1.csv (row, col, k-th firing, cycle) for the first GEMM.
"""
import argparse
import csv
import os
import re


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("log")
    ap.add_argument("name")
    ap.add_argument("--out", default="docs/report/data")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)

    events, pe = [], []
    for line in open(a.log, errors="replace"):
        m = re.match(r"\s*(\d+)\s+T (START|DONE) (\w+)", line)
        if m:
            events.append((int(m.group(1)) // 10, m.group(3), m.group(2)))
            continue
        m = re.match(r"\s*(\d+)\s+T PE (\d+) (\d+)", line)
        if m:
            pe.append((int(m.group(1)) // 10, int(m.group(2)), int(m.group(3))))
            continue
    t0 = events[0][0]
    with open(os.path.join(a.out, a.name + "_events.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["cycle", "unit", "event"])
        for c, u, e in events:
            w.writerow([c - t0, u, e])
    if not pe:
        return
    gs = [c for c, u, e in events if u == "GEMM" and e == "START"][0]
    ge = [c for c, u, e in events if u == "GEMM" and e == "DONE"][0]
    cnt = {}
    with open(os.path.join(a.out, a.name + "_pe_gemm1.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["row", "col", "pixel", "cycle"])
        for c, r, col in pe:
            if gs <= c <= ge:
                k = cnt.get((r, col), 0)
                cnt[(r, col)] = k + 1
                w.writerow([r, col, k, c - t0])


if __name__ == "__main__":
    main()
