#!/usr/bin/env python3
"""Figures for the dissertation reports (docs/report/figures/*.png).

Usage: software/report_figures.py [--out docs/report/figures] [--only arch,walk,roofline]
Architecture drawings are schematic (sizes from src/commons/systolic.defines). Walk-through figures use the traces in
docs/report/data (made with the instrumentation patch there). Roofline figures use software/roofline_model.py.
"""
import argparse
import csv
import os
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch, Rectangle

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import roofline_model as rm  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "docs", "report", "data")

C_FRONT, C_UNIT, C_BUF, C_ARR, C_SOC, C_ALU = "#dbe9f6", "#fde9c9", "#e3f1d8", "#f6d5d5", "#e6e6e6", "#eadcf4"


def box(ax, x, y, w, h, text, fc="white", fs=8, ec="k", lw=1.0, weight="normal", ls="-"):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.2,rounding_size=0.8", fc=fc, ec=ec, lw=lw, ls=ls))
    ax.text(x + w / 2, y + h / 2, text, ha="center", va="center", fontsize=fs, weight=weight)


def arrow(ax, p, q, text="", style="-|>", color="k", lw=1.2, ls="-", fs=7, off=(0, 0.9), both=False):
    ax.add_patch(FancyArrowPatch(p, q, arrowstyle="<|-|>" if both else style, mutation_scale=9, color=color, lw=lw, ls=ls))
    if text:
        ax.text((p[0] + q[0]) / 2 + off[0], (p[1] + q[1]) / 2 + off[1], text, fontsize=fs, ha="center", va="center", color=color,
                bbox=dict(fc="white", ec="none", pad=0.4, alpha=0.85))


# ------------------------------------------------------------------------------------------------
def fig_architecture(out):
    fig, ax = plt.subplots(figsize=(17, 10.5))
    ax.set_xlim(0, 170)
    ax.set_ylim(0, 105)
    ax.axis("off")
    ax.text(85, 102, "SHAKTIMAAN baseline accelerator: 16 x 16 weight-stationary INT8 systolic array (as implemented in the RTL)",
            ha="center", fontsize=13, weight="bold")

    # SoC side
    box(ax, 2, 62, 24, 24, "CPU (testbench)\nwrites start PC and\ninstruction count to\n0x0090_0000, then polls\nthe last output beat", C_SOC, 8)
    box(ax, 2, 8, 24, 30, "Memory slave\n0x0080_0000 - 0x008F_FFFF\n1 MB, ideal BRAM or\nlatency / bandwidth model\nholds program, input,\nweights, output", C_SOC, 8)
    box(ax, 31, 8, 9, 78, "AXI4\ncrossbar\n\n128-bit\ndata\n\n32-bit\naddress\n\n4 masters\n2 slaves", C_SOC, 8)
    arrow(ax, (26, 74), (31, 74), "")
    arrow(ax, (26, 23), (31, 23), "", both=True)

    # accelerator frame
    ax.add_patch(FancyBboxPatch((44, 2), 124, 96, boxstyle="round,pad=0.2,rounding_size=1.2", fc="none", ec="k", lw=2))
    ax.text(46, 95.5, "mkshaktimaan (accelerator top)", fontsize=10, weight="bold", va="center")

    # frontend
    box(ax, 48, 82, 28, 10, "Fetch + decode\ncredit-based burst fetch\nopcode = inst[127:124]\nflags = inst[123:120]", C_FRONT, 7.5)
    box(ax, 82, 82, 42, 10, "Dependency resolver\n4 x instruction/flag queue (8) + 4 x params queue (8)\n6 token queues (depth 4): ld>gemm, gemm>ld,\ngemm>alu, alu>gemm, alu>st, st>alu", C_FRONT, 7.2)
    arrow(ax, (76, 87), (82, 87))
    arrow(ax, (40, 84), (48, 84), "fetch master\n(instr. reads)", style="<|-", off=(-4, 3.2), fs=6.5)
    arrow(ax, (40, 78), (48, 78), "config slave\n(0x0090_0000)", off=(-4, -3.4), fs=6.5, ls="--")

    # units
    box(ax, 48, 62, 26, 14, "LOAD unit\nDRAM -> SRAM, 3-D strided\n(x, y, z sizes and strides)\n1 burst per 16-byte row", C_UNIT, 7.5)
    box(ax, 78, 62, 30, 14, "GEMM control (compute_top)\ninput address / padding generator\nweight load, accumulate (preload)\nper-column output counters", C_UNIT, 7.5)
    box(ax, 112, 62, 24, 14, "Tensor ALU (16 lanes)\nmax, min, add, shift-left\nwindow reduce: ReLU, pool,\nimmediate operand", C_ALU, 7.5)
    box(ax, 140, 62, 25, 14, "STORE unit\nSRAM -> DRAM, 3-D strided\nINT32 words packed\n4 per 128-bit beat", C_UNIT, 7.5)
    for xs, xe in ((60, 61), (92, 93), (104, 123), (118, 152)):
        arrow(ax, (xs, 82), (xe, 76), "")
    arrow(ax, (40, 68), (48, 68), "load master", style="<|-", off=(-4, 2.4), fs=6.5)
    ax.plot([152, 152, 41], [62, 59.2, 59.2], color="k", lw=1.2)
    ax.annotate("", xy=(40, 59.2), xytext=(41.5, 59.2), arrowprops=dict(arrowstyle="-|>", lw=1.2))
    ax.text(120, 60.4, "store master (write bursts)", fontsize=6.5, ha="center")

    # buffers
    box(ax, 48, 36, 24, 18, "IBUF\n16 banks x 256 x 8 b\n= 4 KiB\nINT8 activations\n1 index = 1 pixel x 16 ch", C_BUF, 7.5)
    box(ax, 76, 36, 24, 18, "WBUF\n16 banks x 256 x 8 b\n= 4 KiB\nINT8 weights\nrow k = input channel", C_BUF, 7.5)
    box(ax, 105, 36, 28, 18, "OBUF1\n16 banks x 256 x 32 b\n= 16 KiB\nINT32 partial sums\nand results (index MSB = 0)", C_BUF, 7.5)
    box(ax, 137, 36, 28, 18, "OBUF2\n16 banks x 256 x 32 b\n= 16 KiB\n(index MSB = 1)", C_BUF, 7.5)
    arrow(ax, (56, 62), (56, 54), "write", off=(2.5, -1.8))
    arrow(ax, (88, 62), (88, 54), "write", off=(2.5, -1.8))
    arrow(ax, (112, 62), (112, 54), "", both=True)
    arrow(ax, (126, 62), (126, 54), "", both=True)
    ax.text(119, 57.2, "ALU read / write", fontsize=6.5, ha="center", bbox=dict(fc="white", ec="none", pad=0.3))
    arrow(ax, (150, 54), (150, 62), "STORE reads\nOBUF1 / OBUF2", off=(8, -2.5), style="-|>")

    # PE array
    ax.add_patch(Rectangle((50, 4), 56, 26, fc=C_ARR, ec="k", lw=1.2))
    n = 6
    for i in range(n):
        for j in range(n):
            ax.add_patch(Rectangle((60 + j * 6.5, 6 + (n - 1 - i) * 3.4), 5.2, 2.8, fc="white", ec="gray", lw=0.6))
    ax.text(78, 28.7, "16 x 16 PE array (6 x 6 drawn): weight stationary, 256 MAC/cycle", fontsize=8, ha="center", weight="bold")
    ax.text(79, 4.8, "partial sums flow down (1 cycle/row); results leave at the bottom of each column", fontsize=6.8, ha="center")
    ax.text(52.5, 17, "inputs\nflow east\n(2 cycles\n/ PE)", fontsize=6.5, ha="left", va="center")
    arrow(ax, (58, 36), (58, 30), "pixel row i -> IBUF bank i", off=(11, 3.0), fs=6.5, lw=1.5)
    arrow(ax, (84, 36), (84, 30), "", lw=1.5)
    ax.text(86, 33, "weights: 16 rows,\nonce per GEMM", fontsize=6.5, ha="left", va="center")
    # results up, old sums down, control
    ax.plot([106, 112], [19, 19], color="k", lw=1.2)
    arrow(ax, (112, 19), (112, 36), "")
    ax.text(114, 26, "results (INT32), one\nword per pixel and column", fontsize=6.5, ha="left", va="center")
    ax.plot([106, 119], [14, 14], color="k", lw=1.2, ls="--")
    ax.plot([119, 119], [14, 36], color="k", lw=1.2, ls="--")
    ax.annotate("", xy=(106, 14), xytext=(107.5, 14), arrowprops=dict(arrowstyle="-|>", lw=1.2))
    ax.text(121, 20, "old partial sums\n(preload_output)", fontsize=6.5, ha="left", va="center")
    ax.plot([102.5, 102.5], [62, 24], color="tab:orange", lw=1.2, ls=":")
    ax.annotate("", xy=(106, 24), xytext=(102.5, 24), arrowprops=dict(arrowstyle="-|>", lw=1.2, color="tab:orange"))
    ax.text(103.5, 46, "GEMM control:\naddresses,\npadding", fontsize=6, ha="left", color="tab:orange", rotation=90, va="center")

    ax.text(124, 8, "Legend: blue = front end, orange = data movers / compute control,\ngreen = on-chip SRAM, purple = ALU, red = PE array.\nperf_busy (4 bits) = performance monitor, one busy flag per unit.",
            fontsize=7, va="center", ha="left", bbox=dict(fc="white", ec="gray", pad=3))
    fig.savefig(os.path.join(out, "architecture.png"), dpi=130, bbox_inches="tight")
    plt.close(fig)


def fig_architecture_simple(out):
    from matplotlib.patches import Circle
    fig, ax = plt.subplots(figsize=(13, 7.2))
    ax.set_xlim(0, 100)
    ax.set_ylim(0, 60)
    ax.axis("off")

    def blk(x, y, w, h, text, fc, num=None, fs=13):
        box(ax, x, y, w, h, text, fc, fs, weight="bold", lw=1.4)
        if num:
            ax.add_patch(Circle((x + 0.2, y + h), 1.7, fc="#c0392b", ec="white", lw=1.5, zorder=5))
            ax.text(x + 0.2, y + h, str(num), color="white", ha="center", va="center", fontsize=12, weight="bold", zorder=6)

    blk(2, 40, 17, 10, "Host CPU", C_SOC, 1)
    blk(2, 8, 17, 14, "Memory\n(DRAM)", C_SOC)
    blk(22, 8, 6, 42, "AXI\nbus", C_SOC, fs=11)
    arrow(ax, (19, 45), (22, 45), "", lw=1.8)
    arrow(ax, (19, 15), (22, 15), "", lw=1.8, both=True)

    ax.add_patch(FancyBboxPatch((32, 1.5), 66, 56, boxstyle="round,pad=0.2,rounding_size=1.0", fc="none", ec="k", lw=2.2))
    ax.text(65, 58.3, "SHAKTIMAAN accelerator", ha="center", fontsize=13, weight="bold")
    arrow(ax, (28, 30), (32, 30), "", lw=2.2, both=True)

    blk(36, 46, 20, 8, "Fetch + Decode", C_FRONT, 2)
    blk(61, 46, 28, 8, "Dependency Resolver", C_FRONT, 3)
    arrow(ax, (56, 50), (61, 50), "", lw=1.8)

    blk(36, 31, 16, 9, "LOAD", C_UNIT, 4)
    blk(58, 31, 16, 9, "Tensor ALU", C_ALU, 8)
    blk(80, 31, 16, 9, "STORE", C_UNIT, 9)
    ax.plot([75, 75], [46, 43], color="k", lw=1.4, ls="--")
    ax.plot([44, 88], [43, 43], color="k", lw=1.4, ls="--")
    for x in (44, 66, 88):
        ax.annotate("", xy=(x, 40.3), xytext=(x, 43), arrowprops=dict(arrowstyle="-|>", lw=1.4, ls="--"))

    blk(36, 18, 16, 9, "IBUF / WBUF", C_BUF, 5)
    blk(58, 18, 16, 9, "OBUF", C_BUF, 7)
    arrow(ax, (44, 31), (44, 27.3), "", lw=1.8)

    blk(36, 3, 38, 10, "PE Array 16 x 16", C_ARR, 6)
    arrow(ax, (44, 18), (44, 13.3), "", lw=1.8)
    arrow(ax, (66, 13), (66, 17.7), "", lw=1.8)
    arrow(ax, (66, 27), (66, 30.7), "", lw=1.8, both=True)
    ax.plot([74, 88], [22.5, 22.5], color="k", lw=1.8)
    arrow(ax, (88, 22.5), (88, 30.7), "", lw=1.8)

    ax.text(91, 12, "numbers = order\nof the example", fontsize=10, ha="center", style="italic")
    fig.savefig(os.path.join(out, "architecture_simple.png"), dpi=150, bbox_inches="tight")
    plt.close(fig)


def fig_pe(out):
    fig, ax = plt.subplots(figsize=(11, 6.2))
    ax.set_xlim(0, 112)
    ax.set_ylim(-8, 62)
    ax.axis("off")
    ax.set_title("One processing element (src/compute_module/intMul_WS.bsv)", fontsize=12, weight="bold")
    ax.add_patch(Rectangle((28, 2), 56, 46, fc="#fff8e8", ec="k", lw=1.8))
    ax.text(56, 44.5, "PE (row r, column c)", ha="center", fontsize=9, weight="bold")
    # input path
    box(ax, 4, 20, 17, 9, "ff_west\n2-entry FIFO, 8 b", C_FRONT, 7.5)
    arrow(ax, (-2, 24.5), (4, 24.5), "pixel from west PE\n(or IBUF at column 0)", off=(2, 6.5), fs=7)
    arrow(ax, (21, 24.5), (36, 24.5))
    box(ax, 36, 16, 14, 17, "x\nmultiplier\n8 b x 8 b\n(signed)", "white", 8)
    arrow(ax, (50, 24.5), (58, 24.5))
    box(ax, 58, 16, 14, 17, "+\nadder\n32 b", "white", 8)
    # weight
    box(ax, 31, 36, 24, 6, "rg_north: stationary weight (8 b)\nstops here when rg_counter >= coordinate", C_BUF, 6.5)
    arrow(ax, (43, 36), (43, 33))
    # partial sum in (from the top)
    box(ax, 59, 36, 18, 6, "ff_input_acc\n2-entry FIFO, 32 b", C_FRONT, 6.8)
    arrow(ax, (68, 54), (68, 42), "", color="tab:red")
    ax.text(70, 52, "partial sum from PE above\n(0 or old OBUF value at row 0)", fontsize=7, color="tab:red", ha="left")
    arrow(ax, (68, 36), (65, 33), "", color="tab:red")
    # partial sum out (to the bottom)
    arrow(ax, (65, 16), (65, -4), "", color="tab:red")
    ax.text(67, -3.5, "acc_out = acc_in + w x in  ->  PE below (or OBUF at row 15)", fontsize=7, color="tab:red", ha="left")
    # east forward
    ax.plot([21, 24], [24.5, 24.5], color="k", lw=0)
    ax.plot([25, 25], [24.5, 12], color="tab:blue", lw=1.2, ls="--")
    ax.plot([25, 94], [12, 12], color="tab:blue", lw=1.2, ls="--")
    ax.plot([94, 94], [12, 20], color="tab:blue", lw=1.2, ls="--")
    box(ax, 86, 20, 20, 9, "ff_east\n2-entry FIFO\n(forwards the pixel)", C_FRONT, 7.5)
    ax.text(52, 9.2, "pixel copied into ff_east when the MAC fires", fontsize=6.5, color="tab:blue", ha="center")
    arrow(ax, (106, 24.5), (112, 24.5), "pixel to\neast PE", off=(-1, 5.5), fs=7)
    ax.text(56, 55.5, "fires when ff_west and ff_input_acc both hold data and ff_east and the next PE have room: back-pressure, nothing is dropped",
            fontsize=7, ha="center")
    fig.savefig(os.path.join(out, "pe_microarchitecture.png"), dpi=130, bbox_inches="tight")
    plt.close(fig)


def fig_isa(out):
    layouts = [
        ("LOAD / STORE (Mem_params)", [("dram_address", 32), ("sram_address", 26), ("x_size", 8), ("y_size", 8), ("z_size", 8),
                                        ("z_stride", 8), ("y_stride", 8), ("reset", 1), ("bitw", 1), ("pad", 20)]),
        ("GEMM (Compute_params)", [("input_addr", 15), ("output_addr", 15), ("weight_addr", 15), ("ofmap_h", 8), ("ofmap_w", 8),
                                   ("active_rows", 8), ("active_cols", 8), ("stride_h", 4), ("stride_w", 4), ("pad_l", 4), ("pad_r", 4),
                                   ("pad_t", 4), ("pad_b", 4), ("pre", 1), ("pad", 18)]),
        ("ALU (ALU_params)", [("op", 2), ("input_addr", 15), ("output_addr", 15), ("out_h", 8), ("out_w", 8), ("win_h", 4), ("win_w", 4),
                              ("s_OW", 8), ("s_R", 8), ("s_S", 8), ("active", 8), ("imm?", 1), ("imm", 8), ("pad", 23)]),
    ]
    fig, axs = plt.subplots(3, 1, figsize=(15, 5.8))
    cols = plt.get_cmap("Pastel1")
    for ax, (title, fields) in zip(axs, layouts):
        ax.set_xlim(0, 128)
        ax.set_ylim(0, 3)
        ax.axis("off")
        ax.text(0, 2.75, title, fontsize=10, weight="bold", va="center")
        x = 0
        for k, (nm, wd) in enumerate([("opcode", 4), ("flags", 4)] + fields):
            c = "#bbbbbb" if k < 2 else cols(k % 9)
            if nm == "pad":
                c = "#eeeeee"
            ax.add_patch(Rectangle((x, 0.6), wd, 1.4, fc=c, ec="k", lw=0.8))
            fs = 6.5 if wd >= 8 else 5.5
            lab = nm if wd >= 4 else nm
            ax.text(x + wd / 2, 1.3, "%s\n%d" % (lab, wd) if wd >= 4 else lab, ha="center", va="center", fontsize=fs)
            x += wd
        assert x == 128, (title, x)
        ax.text(0, 0.25, "bit 127", fontsize=6)
        ax.text(128, 0.25, "bit 0", fontsize=6, ha="right")
    fig.suptitle("128-bit instruction formats (fields from MSB to LSB); flags = pop_prev(8) push_prev(4) pop_next(2) push_next(1)", fontsize=10)
    fig.tight_layout()
    fig.savefig(os.path.join(out, "isa_formats.png"), dpi=130)
    plt.close(fig)


def fig_array_dataflow(out):
    fig, ax = plt.subplots(figsize=(10, 6.6))
    ax.set_xlim(-6, 40)
    ax.set_ylim(-9, 30)
    ax.axis("off")
    ax.set_title("Dataflow in the weight-stationary array (corner of the 16 x 16 array; all FIFOs are elastic)", fontsize=11, weight="bold")
    n = 4
    pos = lambda i, j: (4 + j * 8, 22 - i * 6)
    for i in range(n):
        for j in range(n):
            x, y = pos(i, j)
            ax.add_patch(Rectangle((x, y), 5.5, 4, fc="#fff8e8", ec="k"))
            ax.text(x + 2.75, y + 2, "PE\n%d,%d\nw[%d][%d]" % (i, j, i, j), ha="center", va="center", fontsize=6.5)
            if j < n - 1:
                arrow(ax, (x + 5.5, y + 2), (x + 8, y + 2), "", color="tab:blue")
            if i < n - 1:
                arrow(ax, (x + 2.75, y), (x + 2.75, y - 2), "", color="tab:red")
    for i in range(n):
        x, y = pos(i, 0)
        arrow(ax, (-3, y + 2), (x, y + 2), "", color="tab:blue")
        ax.text(-4.2, y + 2, "IBUF\nbank %d" % i, fontsize=6.5, ha="right", va="center")
    for j in range(n):
        x, y = pos(0, j)
        arrow(ax, (x + 2.75, 28.5), (x + 2.75, y + 4), "", color="tab:red", ls="--")
        ax.text(x + 2.75, 29.2, "0 or old\nOBUF", fontsize=6, ha="center")
    for j in range(n):
        x, y = pos(n - 1, j)
        arrow(ax, (x + 2.75, y), (x + 2.75, y - 4.5), "", color="tab:red")
        ax.text(x + 2.75, y - 6.2, "OBUF\ncol %d" % j, fontsize=6.5, ha="center")
    ax.text(26, -8.2, "blue = pixel stream (one pixel = 16 channels = 16 rows)      red = partial sums       w = stationary weight",
            fontsize=7.5, ha="center")
    ax.text(36, 13, "PE(i,j) computes\nacc_out = acc_in + w[i][j] x in_i\n\nWavefront measured in the RTL:\nPE(i,j) first fires at t0 + i + 2j\n(1 cycle down a column,\n2 cycles along a row)",
            fontsize=7.5, va="center", ha="left", bbox=dict(fc="white", ec="gray", pad=3))
    fig.savefig(os.path.join(out, "array_dataflow.png"), dpi=130, bbox_inches="tight")
    plt.close(fig)


# ------------------------------------------------------------------------------------------------
def read_events(name):
    ev = []
    for r in csv.DictReader(open(os.path.join(DATA, name + "_events.csv"))):
        ev.append((int(r["cycle"]), r["unit"], r["event"]))
    return ev


def intervals(ev):
    out, open_ = [], {}
    cnt = {}
    for c, u, e in ev:
        if e == "START":
            open_[u] = c
        else:
            k = cnt.get(u, 0) + 1
            cnt[u] = k
            out.append((u, open_[u], c, k))
    return out


def fig_timeline(out, names, titles, fname, labels=None):
    units = ["LOAD", "GEMM", "ALU", "STORE"]
    col = {"LOAD": "#f4b183", "GEMM": "#9dc3e6", "ALU": "#c5a3d9", "STORE": "#a9d18e"}
    fig, axs = plt.subplots(len(names), 1, figsize=(12, 2.6 * len(names)), squeeze=False)
    for ax, nm, ttl in zip(axs[:, 0], names, titles):
        iv = intervals(read_events(nm))
        for u, s, e, k in iv:
            y = units.index(u)
            ax.barh(y, e - s, left=s, color=col[u], ec="k", lw=0.6)
            lab = "%s%d" % (u[0], k)
            if e - s > 60:
                ax.text((s + e) / 2, y, lab, ha="center", va="center", fontsize=7)
        ax.set_yticks(range(4))
        ax.set_yticklabels(units)
        ax.invert_yaxis()
        ax.set_xlabel("cycle (0 = first LOAD dispatched)")
        ax.set_title(ttl, fontsize=10)
        ax.grid(True, axis="x", alpha=0.3)
        tot = max(e for _, _, e, _ in iv)
        ax.text(tot, -0.45, "total %d cycles" % tot, ha="right", fontsize=8)
    fig.tight_layout()
    fig.savefig(os.path.join(out, fname), dpi=130)
    plt.close(fig)


def fig_wavefront(out):
    pe = list(csv.DictReader(open(os.path.join(DATA, "cnn_pe_gemm1.csv"))))
    first = np.zeros((16, 16))
    fire = {}
    for r in pe:
        i, j, k, c = int(r["row"]), int(r["col"]), int(r["pixel"]), int(r["cycle"])
        fire[(i, j, k)] = c
        if k == 0:
            first[i, j] = c
    base = first[0, 0]
    fig, axs = plt.subplots(1, 5, figsize=(18, 3.9), gridspec_kw={"width_ratios": [1.15, 1, 1, 1, 1]})
    im = axs[0].imshow(first - base, cmap="viridis")
    axs[0].set_title("cycle of the first MAC of each PE\n(t = 0 at PE 0,0): t = row + 2 x col", fontsize=8)
    axs[0].set_xlabel("column")
    axs[0].set_ylabel("row")
    plt.colorbar(im, ax=axs[0], fraction=0.046)
    snaps = [10, 25, 40, 60]
    cm = plt.get_cmap("tab20")
    for ax, t in zip(axs[1:], snaps):
        g = np.full((16, 16), np.nan)
        for (i, j, k), c in fire.items():
            if c - base == t:
                g[i, j] = k
        ax.imshow(np.where(np.isnan(g), np.nan, g % 20), cmap="tab20", vmin=0, vmax=19)
        for i in range(16):
            for j in range(16):
                if not np.isnan(g[i, j]):
                    ax.text(j, i, int(g[i, j]), ha="center", va="center", fontsize=5.5)
        ax.set_title("PEs firing at cycle t = %d\n(number = pixel index processed)" % t, fontsize=8)
        ax.set_xticks(range(0, 16, 4))
        ax.set_yticks(range(0, 16, 4))
        ax.set_xticklabels([])
        ax.set_yticklabels([])
        ax.set_facecolor("#f0f0f0")
    fig.suptitle("Wavefront in the 16 x 16 array during the first GEMM of the 3 x 3 convolution example (16 pixels, measured in the RTL)", fontsize=10, y=1.03)
    fig.tight_layout()
    fig.savefig(os.path.join(out, "cnn_wavefront.png"), dpi=130)
    plt.close(fig)


def fig_pe_rate(out):
    pe = list(csv.DictReader(open(os.path.join(DATA, "cnn_pe_gemm1.csv"))))
    base = min(int(r["cycle"]) for r in pe)
    fig, ax = plt.subplots(figsize=(9, 3.6))
    for (i, j), c in (((0, 0), "tab:blue"), ((15, 0), "tab:orange"), ((15, 15), "tab:red")):
        cs = [int(r["cycle"]) - base for r in pe if int(r["row"]) == i and int(r["col"]) == j]
        ax.plot(cs, range(len(cs)), "o-", ms=3, color=c, label="PE(%d,%d)" % (i, j))
    ax.set_xlabel("cycle")
    ax.set_ylabel("pixels processed")
    ax.set_title("Pixels processed by three PEs in the first GEMM: bursts of 8, then a pause", fontsize=10)
    ax.grid(True, alpha=0.3)
    ax.legend()
    fig.tight_layout()
    fig.savefig(os.path.join(out, "gemm_pixel_rate.png"), dpi=130)
    plt.close(fig)


# ------------------------------------------------------------------------------------------------
def load_csv(path):
    return list(csv.DictReader(open(path)))


def fig_roofline_theory(out):
    peak, bw = 204.8, 10.0
    x = np.logspace(-1, 3.2, 200)
    fig, ax = plt.subplots(figsize=(8, 5))
    ax.loglog(x, np.minimum(peak, x * bw), "k-", lw=2.5)
    ax.fill_between(x[x <= peak / bw], 0.1, np.minimum(peak, x * bw)[x <= peak / bw], color="tab:red", alpha=0.08)
    ax.fill_between(x[x >= peak / bw], 0.1, peak, color="tab:blue", alpha=0.08)
    ax.axvline(peak / bw, color="gray", ls="--")
    ax.text(0.15, 60, "memory-bound\nGOPS = OI x bandwidth", color="tab:red", fontsize=10)
    ax.text(60, 70, "compute-bound\nGOPS = peak", color="tab:blue", fontsize=10)
    ax.text(peak / bw * 1.05, 0.5, "ridge point\n= peak / bandwidth\n= 20.5 ops/B", fontsize=9)
    ax.annotate("peak compute\n204.8 GOPS\n(256 PE x 2 ops x 0.4 GHz)", xy=(500, 204.8), xytext=(90, 18), fontsize=8,
                arrowprops=dict(arrowstyle="->"))
    ax.annotate("slope = DRAM bandwidth\n10 GB/s (assumed)", xy=(2, 20), xytext=(0.12, 4), fontsize=8, arrowprops=dict(arrowstyle="->"))
    ax.set_xlim(0.1, 1500)
    ax.set_ylim(0.3, 400)
    ax.set_xlabel("operational intensity OI = ops / DRAM byte")
    ax.set_ylabel("attainable performance (GOPS)")
    ax.set_title("Roofline model", fontsize=11, weight="bold")
    ax.grid(True, which="both", alpha=0.3)
    fig.savefig(os.path.join(out, "roofline_theory.png"), dpi=130, bbox_inches="tight")
    plt.close(fig)


def fig_stage_traffic(out):
    rn = load_csv(os.path.join(ROOT, "docs/roofline/resnet50_layers.csv"))
    groups = []
    for r in rn:
        if r["group"] not in groups:
            groups.append(r["group"])
    comp = ["base_in", "base_wgt", "base_res", "base_out", "base_fetch"]
    names = ["input (re-fetched)", "weights (re-loaded)", "residual (INT32)", "output (INT32)", "instruction fetch"]
    colors = ["#4c78a8", "#f58518", "#54a24b", "#e45756", "#b0b0b0"]
    fig, ax = plt.subplots(figsize=(10, 4.8))
    x = np.arange(len(groups))
    bottom = np.zeros(len(groups))
    for c, nm, col in zip(comp, names, colors):
        v = np.array([sum(float(r[c]) for r in rn if r["group"] == g) / 1e6 for g in groups])
        ax.bar(x + 0.2, v, 0.38, bottom=bottom, label=nm, color=col)
        bottom += v
    ideal = [sum(float(r["ideal_bytes"]) for r in rn if r["group"] == g) / 1e6 for g in groups]
    ax.bar(x - 0.2, ideal, 0.38, color="k", alpha=0.75, label="ideal total (INT8, each byte once)")
    ax.set_xticks(x)
    ax.set_xticklabels(groups)
    ax.set_ylabel("DRAM traffic per image (MB)")
    ax.set_title("ResNet-50 DRAM traffic per stage: ideal (left bar) vs baseline mapping (right bar)", fontsize=10)
    ax.legend(fontsize=8)
    ax.grid(True, axis="y", alpha=0.3)
    fig.tight_layout()
    fig.savefig(os.path.join(out, "traffic_by_stage.png"), dpi=130)
    plt.close(fig)


def fig_layer_oi(out):
    rn = load_csv(os.path.join(ROOT, "docs/roofline/resnet50_layers.csv"))
    idx = np.arange(len(rn))
    fig, ax = plt.subplots(figsize=(13, 4.6))
    ax.semilogy(idx, [float(r["oi_ideal"]) for r in rn], "o-", ms=4, label="ideal traffic", color="tab:blue")
    ax.semilogy(idx, [float(r["oi_base"]) for r in rn], "x-", ms=5, label="baseline-mapped traffic", color="tab:red")
    ax.axhline(20.48, color="k", ls="--")
    ax.text(len(rn) - 1, 22, "ridge 20.5 ops/B (10 GB/s)", ha="right", fontsize=8)
    ax.set_xticks(idx)
    ax.set_xticklabels([r["layer"] for r in rn], rotation=90, fontsize=6)
    ax.set_ylabel("operational intensity (ops/B)")
    ax.set_title("ResNet-50: operational intensity per layer (below the dashed line = memory-bound)", fontsize=10)
    ax.grid(True, which="both", alpha=0.3)
    ax.legend()
    fig.tight_layout()
    fig.savefig(os.path.join(out, "layer_intensity.png"), dpi=130)
    plt.close(fig)


def fig_bw_sensitivity(out):
    f = 0.4
    bws = [2.5, 3.2, 5, 6.4, 8, 10, 12.8, 16, 20, 25.6]
    fig, axs = plt.subplots(1, 2, figsize=(11, 4.2))
    for name, layers, col in (("ResNet-50", rm.resnet50(), "tab:blue"), ("GCN-Cora (dense A)", rm.gcn_cora(), "tab:orange")):
        ideal, base = [], []
        for bw in bws:
            s = rm.summarise(name, rm.analyse(layers, f, bw), f, bw)
            ideal.append(s["eff_gops_ideal"])
            base.append(s["eff_gops_baseline"])
        axs[0].plot(bws, ideal, "o--", color=col, label=name + " ideal")
        axs[0].plot(bws, base, "s-", color=col, label=name + " baseline-mapped")
    axs[0].axhline(204.8, color="k", ls=":")
    axs[0].set_xlabel("DRAM bandwidth (GB/s)")
    axs[0].set_ylabel("network-level roofline bound (GOPS)")
    axs[0].set_title("Sensitivity to DRAM bandwidth", fontsize=10)
    axs[0].grid(True, alpha=0.3)
    axs[0].legend(fontsize=7)
    fs = [200, 300, 400, 500, 600, 800]
    for name, layers, col in (("ResNet-50", rm.resnet50(), "tab:blue"),):
        t_i = [sum(r["time_ideal_us"] for r in rm.analyse(layers, mhz / 1000, 10.0)) / 1e3 for mhz in fs]
        t_b = [sum(r["time_base_us"] for r in rm.analyse(layers, mhz / 1000, 10.0)) / 1e3 for mhz in fs]
        axs[1].plot(fs, t_i, "o--", color=col, label="ideal traffic")
        axs[1].plot(fs, t_b, "s-", color=col, label="baseline-mapped traffic")
    axs[1].set_xlabel("clock (MHz), DRAM 10 GB/s")
    axs[1].set_ylabel("ResNet-50 bound latency (ms)")
    axs[1].set_title("Sensitivity to clock frequency", fontsize=10)
    axs[1].grid(True, alpha=0.3)
    axs[1].legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(os.path.join(out, "sensitivity.png"), dpi=130)
    plt.close(fig)


def fig_measured_vs_bound(out):
    rows = load_csv(os.path.join(ROOT, "docs/roofline/data/measured_memsweep.csv"))
    sel = [r for r in rows if int(r["mem_bw_bytes_per_cycle"]) in (0, 25)]
    lab = ["ideal" if int(r["mem_lat"]) == 0 else "lat %s" % r["mem_lat"] for r in sel]
    meas = [float(r["gops"]) for r in sel]
    fig, ax = plt.subplots(figsize=(7.5, 4.2))
    ax.bar(lab, [204.8] * len(sel), color="#dddddd", label="roofline bound (OI 39.7 ops/B: compute-bound)")
    ax.bar(lab, meas, color="tab:blue", label="measured (Bluesim)")
    for i, m in enumerate(meas):
        ax.text(i, m + 3, "%.1f\n(%.1f%%)" % (m, 100 * m / 204.8), ha="center", fontsize=8)
    ax.set_ylabel("GOPS")
    ax.set_title("3x3 conv 8x8x16->16: measured vs roofline bound", fontsize=10)
    ax.legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(os.path.join(out, "measured_vs_bound.png"), dpi=130)
    plt.close(fig)


def fig_gcn(out):
    g = load_csv(os.path.join(ROOT, "docs/roofline/gcn_cora_layers.csv"))
    fig, axs = plt.subplots(1, 2, figsize=(11, 3.8))
    labels = [r["layer"] for r in g]
    dense = [float(r["macs"]) / 1e6 for r in g]
    useful = [float(r["useful_macs"]) / 1e6 for r in g]
    x = np.arange(len(g))
    axs[0].bar(x - 0.2, dense, 0.4, label="MACs executed (dense)")
    axs[0].bar(x + 0.2, useful, 0.4, label="non-zero (useful) MACs")
    axs[0].set_yscale("log")
    axs[0].set_xticks(x)
    axs[0].set_xticklabels(labels, fontsize=8)
    axs[0].set_ylabel("million MACs")
    axs[0].set_title("GCN-Cora: dense execution wastes about 99.4 %% of the MACs", fontsize=9)
    axs[0].legend(fontsize=7)
    axs[1].bar(x - 0.2, [float(r["ideal_bytes"]) / 1e6 for r in g], 0.4, label="ideal")
    axs[1].bar(x + 0.2, [float(r["base_bytes"]) / 1e6 for r in g], 0.4, label="baseline-mapped")
    axs[1].set_xticks(x)
    axs[1].set_xticklabels(labels, fontsize=8)
    axs[1].set_ylabel("DRAM traffic (MB)")
    axs[1].set_title("GCN-Cora DRAM traffic", fontsize=9)
    axs[1].legend(fontsize=7)
    fig.tight_layout()
    fig.savefig(os.path.join(out, "gcn_work_traffic.png"), dpi=130)
    plt.close(fig)


def fig_eff_bw(out):
    rows = load_csv(os.path.join(ROOT, "docs/roofline/data/measured_memsweep.csv"))
    reg = load_csv(os.path.join(ROOT, "docs/roofline/data/measured_regression.csv"))
    f = 0.4

    def gbps(cyc_per_beat):
        return 16.0 / cyc_per_beat * f

    med = float(np.median([int(r["busy_load"]) / (int(r["load_bytes"]) / 16) for r in reg]))
    st = float(np.median([int(r["busy_store"]) / (int(r["store_bytes"]) / 16) for r in reg]))
    items = [("assumed DRAM\n(DDR3-1600, effective)", 10.0, "#bbbbbb"), ("AXI master peak\n(16 B/cycle)", 6.4, "#bbbbbb"),
             ("STORE measured\n(%.1f cycles/beat)" % st, gbps(st), "tab:green"), ("LOAD measured,\nideal memory\n(%.1f cycles/beat)" % med, gbps(med), "tab:blue")]
    for r in rows:
        if int(r["mem_bw_bytes_per_cycle"]) == 25 and int(r["mem_lat"]) > 0:
            c = int(r["busy_load"]) / (int(r["load_bytes"]) / 16)
            items.append(("LOAD measured,\n%s-cycle latency\n(%.0f cycles/beat)" % (r["mem_lat"], c), gbps(c), "tab:red"))
    fig, ax = plt.subplots(figsize=(10, 4.3))
    ax.bar(range(len(items)), [i[1] for i in items], color=[i[2] for i in items])
    for k, i in enumerate(items):
        ax.text(k, i[1] + 0.15, "%.2f" % i[1], ha="center", fontsize=8)
    ax.set_xticks(range(len(items)))
    ax.set_xticklabels([i[0] for i in items], fontsize=7)
    ax.set_ylabel("GB/s at 400 MHz")
    ax.set_title("Bandwidth the baseline actually draws vs the bandwidth assumed in the roofline", fontsize=10)
    ax.grid(True, axis="y", alpha=0.3)
    fig.tight_layout()
    fig.savefig(os.path.join(out, "effective_bandwidth.png"), dpi=130)
    plt.close(fig)


def fig_dataflows(out):
    fig, axs = plt.subplots(1, 4, figsize=(15, 4.2))
    BL, RD, OR, GR = "tab:blue", "tab:red", "tab:orange", "tab:green"

    def grid(ax, label, fc, n=3):
        ax.set_xlim(0, 10)
        ax.set_ylim(-1.6, 10)
        ax.axis("off")
        pos = {}
        for i in range(n):
            for j in range(n):
                x, y = 1.8 + 2.4 * j, 6.4 - 2.4 * i
                ax.add_patch(Rectangle((x, y), 1.4, 1.4, fc=fc, ec="k"))
                ax.text(x + 0.7, y + 0.7, label, ha="center", va="center", fontsize=10, weight="bold")
                pos[(i, j)] = (x, y)
        return pos

    def harrows(ax, pos, col, n=3):
        for i in range(n):
            for j in range(n - 1):
                x, y = pos[(i, j)]
                arrow(ax, (x + 1.4, y + 0.7), (x + 2.4, y + 0.7), "", color=col, lw=1.8)

    def varrows(ax, pos, col, n=3, up=False):
        for j in range(n):
            for i in range(n - 1):
                x, y = pos[(i, j)]
                a, b = (y, y - 1.0) if not up else (y - 1.0, y)
                arrow(ax, (x + 0.7, a), (x + 0.7, b), "", color=col, lw=1.8)

    ax = axs[0]
    pos = grid(ax, "W", "#fde9c9")
    harrows(ax, pos, BL)
    varrows(ax, pos, RD)
    ax.set_title("Weight stationary (WS)", fontsize=11, weight="bold")
    ax.text(5, -1.1, "W stays; inputs  >  ; partial sums  v", ha="center", fontsize=9)

    ax = axs[1]
    pos = grid(ax, "\u03a3", "#e3f1d8")
    harrows(ax, pos, BL)
    varrows(ax, pos, OR)
    ax.set_title("Output stationary (OS)", fontsize=11, weight="bold")
    ax.text(5, -1.1, "sum stays; inputs  >  ; weights  v", ha="center", fontsize=9)

    ax = axs[2]
    pos = grid(ax, "row", "#dbe9f6")
    harrows(ax, pos, OR)
    for i in range(1, 3):
        for j in range(2):
            x, y = pos[(i, j)]
            arrow(ax, (x + 1.4, y + 1.4), (x + 2.4, y + 2.4), "", color=BL, lw=1.6, ls="--")
    varrows(ax, pos, RD)
    ax.set_title("Row stationary (RS, Eyeriss)", fontsize=11, weight="bold")
    ax.text(5, -1.1, "filter row  > ; ifmap row  / ; partial sums  v", ha="center", fontsize=9)

    ax = axs[3]
    ax.set_xlim(0, 10)
    ax.set_ylim(-1.6, 10)
    ax.axis("off")
    for i in range(3):
        for j in range(3):
            ax.add_patch(Rectangle((0.6 + 1.5 * j, 6.4 - 1.5 * i), 1.1, 1.1, fc="#f6d5d5", ec="k"))
    ax.add_patch(Rectangle((0.3, 3.1), 4.9, 5.0, fc="none", ec="k", lw=1.6))
    ax.text(2.75, 8.4, "one PE array", ha="center", fontsize=9)
    for k, (txt, y) in enumerate((("WS / OS systolic", 7.4), ("SIMD (1 x C_S)", 5.4), ("Adder tree (RADT)", 3.4))):
        box(ax, 6.0, y, 3.9, 1.3, txt, "#eadcf4", 9, weight="bold")
        arrow(ax, (5.2, 5.6), (6.0, y + 0.65), "", lw=1.2)
    ax.set_title("Mode-switchable engine (TRINE)", fontsize=11, weight="bold")
    ax.text(5, -1.1, "same PEs, mode picked at run time", ha="center", fontsize=9)
    fig.suptitle("Dataflows: what stays in the PE (stationary) and what moves   [blue = inputs, orange = weights, red = partial sums]", fontsize=10)
    fig.tight_layout()
    fig.savefig(os.path.join(out, "dataflows.png"), dpi=130)
    plt.close(fig)


def fig_ws_reuse(out):
    rn = {r["layer"]: r for r in load_csv(os.path.join(ROOT, "docs/roofline/resnet50_layers.csv"))}
    gc = {r["layer"]: r for r in load_csv(os.path.join(ROOT, "docs/roofline/gcn_cora_layers.csv"))}
    items = [("conv1", rn), ("conv2_1b", rn), ("conv4_2b", rn), ("conv5_2b", rn), ("fc", rn), ("gcn1_XW", gc), ("gcn1_AH", gc)]
    labels, ppt, e3, e1 = [], [], [], []
    for n, d in items:
        r = d[n]
        h, w, k, st = int(r["h"]), int(r["w"]), int(r["k"]), int(r["s"])
        ho = (h + 2 * (k // 2) - k) // st + 1
        wo = (w + 2 * (k // 2) - k) // st + 1
        px = ho * wo / int(r["tiles"])
        labels.append(n)
        ppt.append(px)
        e3.append(100 * px / (66 + 3 * px))
        e1.append(100 * px / (66 + px))
    x = np.arange(len(labels))
    fig, ax = plt.subplots(figsize=(10, 4))
    ax.bar(x - 0.2, e3, 0.4, color="tab:red", label="baseline pipeline (66 + 3 x pixels)")
    ax.bar(x + 0.2, e1, 0.4, color="tab:green", label="ideal pipeline (66 + 1 x pixels)")
    for i, v in enumerate(ppt):
        ax.text(i, max(e1[i], e3[i]) + 2, "%.0f px" % v, ha="center", fontsize=8)
    ax.set_xticks(x)
    ax.set_xticklabels(labels, fontsize=9)
    ax.set_ylabel("GEMM efficiency (%)")
    ax.set_ylim(0, 85)
    ax.set_title("Weight-stationary cost: pixels per weight load decide how well the 66-cycle weight load is amortised", fontsize=9)
    ax.legend(fontsize=8)
    ax.grid(True, axis="y", alpha=0.3)
    fig.tight_layout()
    fig.savefig(os.path.join(out, "ws_reuse.png"), dpi=130)
    plt.close(fig)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(ROOT, "docs/report/figures"))
    ap.add_argument("--only", default="arch,walk,roofline,dataflow")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    only = set(a.only.split(","))
    if "arch" in only:
        fig_architecture(a.out)
        fig_architecture_simple(a.out)
        fig_pe(a.out)
        fig_isa(a.out)
        fig_array_dataflow(a.out)
    if "walk" in only:
        fig_timeline(a.out, ["cnn"], ["CNN example: 3x3 conv, 4x4x16 -> 4x4x16, ReLU (13 instructions)"], "cnn_timeline.png")
        fig_timeline(a.out, ["gcn1", "gcn2"], ["GCN example, run 1: T = X x W (5 instructions)",
                                              "GCN example, run 2: O = ReLU(A x T_q) (5 instructions)"], "gcn_timeline.png")
        fig_wavefront(a.out)
        fig_pe_rate(a.out)
    if "dataflow" in only:
        fig_dataflows(a.out)
        fig_ws_reuse(a.out)
    if "roofline" in only:
        fig_roofline_theory(a.out)
        fig_stage_traffic(a.out)
        fig_layer_oi(a.out)
        fig_bw_sensitivity(a.out)
        fig_measured_vs_bound(a.out)
        fig_gcn(a.out)
        fig_eff_bw(a.out)
    print("figures written to", a.out)


if __name__ == "__main__":
    main()
