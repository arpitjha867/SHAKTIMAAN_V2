#!/usr/bin/env python3
"""Disassemble the instructions at the start of a code.mem file (one 128-bit hex word per line, program first).

Usage: software/decode_program.py FILE [--count N]
N defaults to the NUM_INS value in soc_test.defines next to FILE.
"""
import argparse
import os
import re

OPS = {8: "LOAD", 9: "STORE", 10: "GEMM", 11: "ALU"}
ALU_OPS = {0: "max", 1: "min", 2: "add", 3: "shl"}


def fields(v, layout):
    out, shift = {}, 120
    for name, w in layout:
        shift -= w
        out[name] = (v >> shift) & ((1 << w) - 1)
    return out


MEM = [("dram", 32), ("sram", 26), ("x", 8), ("y", 8), ("z", 8), ("z_stride", 8), ("y_stride", 8), ("reset", 1), ("bitw", 1), ("pad", 20)]
GEMM = [("in", 15), ("out", 15), ("wgt", 15), ("h", 8), ("w", 8), ("rows", 8), ("cols", 8), ("str_h", 4), ("str_w", 4),
        ("pad_l", 4), ("pad_r", 4), ("pad_t", 4), ("pad_b", 4), ("preload", 1), ("pad", 18)]
ALUL = [("op", 2), ("in", 15), ("out", 15), ("oh", 8), ("ow", 8), ("wh", 4), ("ww", 4), ("s_ow", 8), ("s_r", 8), ("s_s", 8),
        ("active", 8), ("use_imm", 1), ("imm", 8), ("pad", 23)]


def flags_str(f):
    names = [(8, "pop_prev"), (4, "push_prev"), (2, "pop_next"), (1, "push_next")]
    return "|".join(n for b, n in names if f & b) or "-"


def decode(word):
    op = word >> 124
    fl = (word >> 120) & 0xF
    name = OPS.get(op, "?%d" % op)
    lay = {"LOAD": MEM, "STORE": MEM, "GEMM": GEMM, "ALU": ALUL}[name]
    f = fields(word & ((1 << 120) - 1), lay)
    f.pop("pad")
    if name == "ALU":
        f["op"] = ALU_OPS[f["op"]]
    return name, flags_str(fl), f


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--count", type=int, default=None)
    a = ap.parse_args()
    n = a.count
    if n is None:
        d = os.path.join(os.path.dirname(a.file) or ".", "soc_test.defines")
        n = int(re.search(r"NUM_INS (\d+)", open(d).read()).group(1))
    lines = open(a.file).read().split()
    for i in range(n):
        name, fl, f = decode(int(lines[i], 16))
        body = " ".join("%s=%s" % (k, ("0x%x" % v) if isinstance(v, int) and k in ("dram", "sram") else v) for k, v in f.items())
        print("%2d %-5s %-22s %s" % (i, name, fl, body))


if __name__ == "__main__":
    main()
