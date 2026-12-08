#!/usr/bin/env python3
"""Analytical roofline model of the SHAKTIMAAN baseline for ResNet-50 and GCN-Cora (no simulation needed).

Usage: software/roofline_model.py [--freq-mhz 400] [--dram-gbps 10] [--out docs/roofline] [--no-plots]

Two traffic estimates per layer:
  ideal     every input, weight and output byte crosses DRAM once (INT8 everywhere): the algorithmic minimum.
  baseline  what the baseline ISA / buffer limits force (tiling, halo re-fetch, 16-wide padding, INT32 outputs).
The baseline estimate uses the same byte-counting rules as software/gen_code_mem.py and is checked against the
counters of the 35 regression runs (validation.csv); layers are then tiled with the same rules.
"""
import argparse
import csv
import math
import os
import re
import sys
from dataclasses import dataclass

# ---- baseline hardware limits (src/commons/systolic.defines, isa.bsv) ----
ROWS = COLS = 16
PES = ROWS * COLS
BEAT = 16                 # bytes per AXI beat; one pixel of one 16-channel tile = one beat
IBUF_ENTRIES = 256        # pixel rows (per bank) in IBUF
WBUF_ROWS = 255           # weight rows that fit one WBUF load
MAX_OUT_PIX = 128         # pixels per GEMM when accumulating (OBUF index MSB selects the buffer)
MAX_IN_PITCH = 15         # input width x stride (4-bit stride_h)
OUT_BYTES = 4             # INT32 results written to DRAM (no on-chip requantisation)
INSTR_BYTES = 16


@dataclass
class Layer:
    name: str
    h: int
    w: int
    cin: int
    cout: int
    k: int = 1
    s: int = 1
    resid: bool = False       # shortcut added into the output
    pooled: bool = False      # 2x2-reduced output stored (max-pool fused into the ALU pass)
    useful_macs: float = None  # non-zero MACs when the dense GEMM wastes work (GCN)
    group: str = ""

    @property
    def ho(self):
        return (self.h + 2 * (self.k // 2) - self.k) // self.s + 1

    @property
    def wo(self):
        return (self.w + 2 * (self.k // 2) - self.k) // self.s + 1

    @property
    def macs(self):
        return self.ho * self.wo * self.cout * self.cin * self.k * self.k


# ------------------------------------------------------------------------------------------------
def resnet50():
    L = [Layer("conv1", 224, 224, 3, 64, 7, 2, pooled=True, group="conv1")]   # 3x3/s2 max-pool fused (assumption)
    h = 56
    cin = 64
    for si, (mid, out, blocks, stride) in enumerate([(64, 256, 3, 1), (128, 512, 4, 2), (256, 1024, 6, 2), (512, 2048, 3, 2)], 2):
        for b in range(blocks):
            s = stride if b == 0 else 1
            p = "conv%d_%d" % (si, b + 1)
            L.append(Layer(p + "a", h, h, cin, mid, 1, 1, group="conv%d_x" % si))
            L.append(Layer(p + "b", h, h, mid, mid, 3, s, group="conv%d_x" % si))
            ho = (h - 1) // s + 1
            if b == 0:
                L.append(Layer(p + "_down", h, h, cin, out, 1, s, group="conv%d_x" % si))
            L.append(Layer(p + "c", ho, ho, mid, out, 1, 1, resid=True, group="conv%d_x" % si))
            h, cin = ho, out
    L.append(Layer("fc", 1, 1, 2048, 1000, 1, 1, group="fc"))
    return L


def gcn_cora(n=2708, f=1433, hid=16, cls=7, nnz_adj=10556 + 2708, nnz_x=49216):
    return [
        Layer("gcn1_XW", n, 1, f, hid, useful_macs=nnz_x * hid, group="GCN"),
        Layer("gcn1_AH", n, 1, n, hid, useful_macs=nnz_adj * hid, group="GCN"),
        Layer("gcn2_HW", n, 1, hid, cls, group="GCN"),
        Layer("gcn2_AH", n, 1, n, cls, useful_macs=nnz_adj * cls, group="GCN"),
    ]


# ------------------------------------------------------------------------------------------------
def ideal_bytes(l):
    inp = l.h * l.w * l.cin
    wgt = l.k * l.k * l.cin * l.cout
    n_out = (l.ho // 2) * (l.wo // 2) if l.pooled else l.ho * l.wo
    out = n_out * l.cout
    res = l.ho * l.wo * l.cout if l.resid else 0
    return {"in": inp, "wgt": wgt, "out": out, "res": res, "total": inp + wgt + out + res}


def tile_traffic(hi, wi, ho, wo, k, cin, cout, pool=False, resid=False):
    """Bytes and instructions of one spatial tile (hi x wi loaded input pixels, ho x wo outputs), all channel tiles.

    Rules copied from software/gen_code_mem.py:test_conv and verified against the 35 measured runs."""
    nct = math.ceil(cin / ROWS)
    n_o = math.ceil(cout / COLS)
    resident = hi * wi * nct <= IBUF_ENTRIES          # all input-channel tiles fit in IBUF at once
    in_instr = 1 if resident else n_o * nct
    in_bytes = hi * wi * BEAT * nct * (1 if resident else n_o)
    w_rows = k * k * cin * n_o
    w_instr = 1 if w_rows <= WBUF_ROWS else n_o * nct
    w_bytes = w_rows * BEAT
    res_bytes = ho * wo * cout * OUT_BYTES if resid else 0
    res_instr = n_o if resid else 0
    st_pix = ho * wo / 4.0 if pool else ho * wo
    store = st_pix * cout * OUT_BYTES
    instr = in_instr + w_instr + n_o * nct * k * k + n_o * (2 if pool else 1) + n_o + res_instr
    return {"in": in_bytes, "wgt": w_bytes, "res": res_bytes, "out": store, "fetch": instr * INSTR_BYTES, "instr": instr}


def blocks(n_out, n_in, k, s, fits):
    """Greedy split of one output axis into blocks; fits(count, loaded_extent) tells whether a block is legal."""
    p = k // 2
    res, o = [], 0
    while o < n_out:
        best = None
        for cnt in range(1, n_out - o + 1):
            lo = max(0, s * o - p)
            hi = min(n_in - 1, s * (o + cnt - 1) - p + k - 1)
            ext = hi - lo + 1
            if not fits(cnt, ext):
                break
            best = (cnt, ext)
        if best is None:
            raise ValueError("no legal block: k=%d s=%d" % (k, s))
        res.append(best)
        o += best[0]
    return res


def baseline_bytes(l):
    wmax = MAX_IN_PITCH // l.s
    tot = {"in": 0, "wgt": 0, "res": 0, "out": 0, "fetch": 0, "instr": 0, "tiles": 0}
    for wo, wi in blocks(l.wo, l.w, l.k, l.s, lambda c, e: e <= wmax):
        for ho, hi in blocks(l.ho, l.h, l.k, l.s, lambda c, e: c * wo <= MAX_OUT_PIX and e * wi <= IBUF_ENTRIES):
            t = tile_traffic(hi, wi, ho, wo, l.k, l.cin, l.cout, l.pooled, l.resid)
            for key in ("in", "wgt", "res", "out", "fetch", "instr"):
                tot[key] += t[key]
            tot["tiles"] += 1
    tot["total"] = tot["in"] + tot["wgt"] + tot["res"] + tot["out"] + tot["fetch"]
    return tot


def mapping_util(l):
    nct, n_o = math.ceil(l.cin / ROWS), math.ceil(l.cout / COLS)
    return (l.cin / (nct * ROWS)) * (l.cout / (n_o * COLS))


# ------------------------------------------------------------------------------------------------
def analyse(layers, f_ghz, bw):
    peak = 2 * PES * f_ghz
    rows = []
    for l in layers:
        ib, bb = ideal_bytes(l), baseline_bytes(l)
        ops = 2 * l.macs
        util = mapping_util(l)
        roof = peak * util
        oi_i, oi_b = ops / ib["total"], ops / bb["total"]
        att_i, att_b = min(roof, oi_i * bw), min(roof, oi_b * bw)
        rows.append({
            "layer": l.name, "group": l.group, "h": l.h, "w": l.w, "cin": l.cin, "cout": l.cout, "k": l.k, "s": l.s,
            "macs": l.macs, "useful_macs": l.useful_macs if l.useful_macs is not None else l.macs,
            "ideal_bytes": ib["total"], "base_bytes": round(bb["total"]), "base_in": bb["in"], "base_wgt": bb["wgt"],
            "base_res": bb["res"], "base_out": round(bb["out"]), "base_fetch": bb["fetch"], "tiles": bb["tiles"],
            "traffic_inflation": round(bb["total"] / ib["total"], 2),
            "oi_ideal": round(oi_i, 2), "oi_base": round(oi_b, 2), "mapping_util_pct": round(100 * util, 1),
            "roof_after_mapping_gops": round(roof, 1),
            "attainable_ideal_gops": round(att_i, 2), "attainable_base_gops": round(att_b, 2),
            "bound_base": "memory" if oi_b * bw < roof else "compute",
            "time_base_us": ops / att_b / 1e3, "time_ideal_us": ops / att_i / 1e3,
        })
    return rows


def summarise(name, rows, f_ghz, bw):
    peak = 2 * PES * f_ghz
    ops = sum(2 * r["macs"] for r in rows)
    useful = sum(2 * r["useful_macs"] for r in rows)
    bi, bb = sum(r["ideal_bytes"] for r in rows), sum(r["base_bytes"] for r in rows)
    ti, tb = sum(r["time_ideal_us"] for r in rows), sum(r["time_base_us"] for r in rows)
    return {
        "workload": name, "dram_gbps": bw, "layers": len(rows), "gmacs": round(ops / 2e9, 3),
        "useful_gmacs": round(useful / 2e9, 4),
        "ideal_mb": round(bi / 1e6, 2), "baseline_mb": round(bb / 1e6, 2), "traffic_inflation": round(bb / bi, 2),
        "oi_ideal": round(ops / bi, 1), "oi_baseline": round(ops / bb, 1),
        "mem_bound_layers_base": sum(r["bound_base"] == "memory" for r in rows),
        "bound_time_ms_ideal": round(ti / 1e3, 3), "bound_time_ms_baseline": round(tb / 1e3, 3),
        "eff_gops_ideal": round(ops / ti / 1e3, 1), "eff_gops_baseline": round(ops / tb / 1e3, 1),
        "pct_of_peak_baseline": round(100 * ops / tb / 1e3 / peak, 1),
    }


# ------------------------------------------------------------------------------------------------
def predict_test(label):
    """Predicted load/store/fetch bytes of one regression run, from its generator arguments."""
    import argparse as ap_
    ap = ap_.ArgumentParser()
    ap.add_argument("--test", default="gemm1x1")
    ap.add_argument("--pixels", type=int, default=2)
    ap.add_argument("--preload", type=int, default=0)
    ap.add_argument("--size", type=int, default=None)
    ap.add_argument("--relu", type=int, default=1)
    ap.add_argument("--k", type=int, default=3)
    ap.add_argument("--stride", type=int, default=1)
    ap.add_argument("--cin", type=int, default=16)
    ap.add_argument("--cout", type=int, default=16)
    ap.add_argument("--cin-tiles", type=int, default=1)
    ap.add_argument("--cout-tiles", type=int, default=1)
    ap.add_argument("--pool", default="none")
    ap.add_argument("--alu", default="max")
    ap.add_argument("--imm", type=int, default=0)
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args(label.split())
    if a.test in ("gemm1x1", "relu", "alu"):
        n = a.pixels
        t = tile_traffic(n, 1, n, 1, 1, 16, 16, resid=bool(a.preload))
    else:
        presets = {"conv3x3": {}, "conv3x3_s2": dict(stride=2), "conv_cout32": dict(cout_tiles=2),
                   "conv_cin32": dict(cin_tiles=2), "pool": dict(pool="max")}
        for key, val in presets.get(a.test, {}).items():
            setattr(a, key.replace("-", "_"), val)
        size = a.size if a.size is not None else (7 if a.stride == 2 else 8)
        cin = a.cin if a.cin_tiles == 1 else 16 * a.cin_tiles
        cout = a.cout * a.cout_tiles
        ho = (size + 2 * (a.k // 2) - a.k) // a.stride + 1
        t = tile_traffic(size, size, ho, ho, a.k, cin, cout, pool=a.pool != "none")
        t["out"] = (ho // 2) ** 2 * cout * OUT_BYTES if a.pool != "none" else t["out"]
    return {"load": t["in"] + t["wgt"] + t["res"], "store": round(t["out"]), "fetch": t["fetch"]}


def validate(csv_path, out_path):
    rows, bad = [], 0
    with open(csv_path) as f:
        for r in csv.DictReader(f):
            p = predict_test(r["label"])
            m = {"load": int(r["load_bytes"]), "store": int(r["store_bytes"]), "fetch": int(r["fetch_bytes"])}
            ok = all(p[k] == m[k] for k in m)
            bad += not ok
            rows.append({"test": r["label"], **{"pred_" + k: p[k] for k in p}, **{"meas_" + k: m[k] for k in m}, "match": ok})
    with open(out_path, "w", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=list(rows[0]))
        wr.writeheader()
        wr.writerows(rows)
    return len(rows), bad


# ------------------------------------------------------------------------------------------------
def write_csv(path, rows):
    with open(path, "w", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=list(rows[0]))
        wr.writeheader()
        wr.writerows(rows)


def plots(out, rn, gc, f_ghz, bw, measured):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np

    peak = 2 * PES * f_ghz
    ridge = peak / bw
    x = np.logspace(-1, 4, 200)
    fig, ax = plt.subplots(figsize=(8.5, 6))
    ax.loglog(x, np.minimum(peak, x * bw), "k-", lw=2, label="roof: %.1f GOPS, %.0f GB/s (ridge %.1f ops/B)" % (peak, bw, ridge))
    ax.loglog(x, np.minimum(peak, x * 6.4), "k:", lw=1, label="one AXI master, 6.4 GB/s")
    for rows, col, nm in ((rn, "tab:blue", "ResNet-50"), (gc, "tab:orange", "GCN-Cora")):
        ax.scatter([r["oi_ideal"] for r in rows], [r["attainable_ideal_gops"] for r in rows], s=28, facecolors="none",
                   edgecolors=col, label=nm + " layers, ideal traffic")
        ax.scatter([r["oi_base"] for r in rows], [r["attainable_base_gops"] for r in rows], s=22, marker="x", color=col,
                   label=nm + " layers, baseline-mapped traffic")
    if measured:
        ax.scatter([m[0] for m in measured], [m[1] for m in measured], s=45, marker="s", color="k",
                   label="measured (Bluesim, test kernels)")
    ax.set_xlabel("operational intensity (ops / DRAM byte)")
    ax.set_ylabel("GOPS (roofline bound, or measured)")
    ax.set_title("SHAKTIMAAN baseline roofline (assumed %d MHz, %.0f GB/s)" % (round(f_ghz * 1000), bw))
    ax.set_ylim(0.5, 400)
    ax.grid(True, which="both", alpha=0.3)
    ax.legend(fontsize=7.5, loc="lower right")
    fig.tight_layout()
    fig.savefig(os.path.join(out, "roofline.png"), dpi=140)
    plt.close(fig)

    fig, axs = plt.subplots(1, 2, figsize=(12, 4.2), gridspec_kw={"width_ratios": [4, 1]})
    for axx, rows, ttl in ((axs[0], rn, "ResNet-50"), (axs[1], gc, "GCN-Cora")):
        idx = np.arange(len(rows))
        axx.bar(idx, [r["traffic_inflation"] for r in rows], color="tab:red")
        axx.axhline(1, color="k", lw=0.8)
        axx.set_yscale("log")
        axx.set_title("%s: baseline / ideal traffic" % ttl, fontsize=10)
        axx.set_xticks(idx)
        axx.set_xticklabels([r["layer"] for r in rows], rotation=90, fontsize=5 if len(rows) > 10 else 8)
        axx.grid(True, axis="y", alpha=0.3)
    fig.tight_layout()
    fig.savefig(os.path.join(out, "traffic_inflation.png"), dpi=140)
    plt.close(fig)


def load_measured(data_dir, peak_ok=True):
    pts = []
    for fn in ("measured_regression.csv", "measured_memsweep.csv"):
        p = os.path.join(data_dir, fn)
        if os.path.exists(p):
            for r in csv.DictReader(open(p)):
                if float(r["op_intensity_ops_per_byte"]) > 0 and float(r["gops"]) > 0:
                    pts.append((float(r["op_intensity_ops_per_byte"]), float(r["gops"])))
    return pts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--freq-mhz", type=float, default=400.0)
    ap.add_argument("--dram-gbps", type=float, default=10.0)
    ap.add_argument("--out", default="docs/roofline")
    ap.add_argument("--no-plots", action="store_true")
    a = ap.parse_args()
    f_ghz = a.freq_mhz / 1000.0
    os.makedirs(a.out, exist_ok=True)
    data = os.path.join(a.out, "data")

    rn = analyse(resnet50(), f_ghz, a.dram_gbps)
    gc = analyse(gcn_cora(), f_ghz, a.dram_gbps)
    write_csv(os.path.join(a.out, "resnet50_layers.csv"), rn)
    write_csv(os.path.join(a.out, "gcn_cora_layers.csv"), gc)

    summ = []
    for bw in sorted({6.4, a.dram_gbps, 12.8}):
        summ.append(summarise("ResNet-50", analyse(resnet50(), f_ghz, bw), f_ghz, bw))
        summ.append(summarise("GCN-Cora (dense A)", analyse(gcn_cora(), f_ghz, bw), f_ghz, bw))
    write_csv(os.path.join(a.out, "summary.csv"), summ)
    for s in summ:
        print(s)

    vp = os.path.join(data, "measured_regression.csv")
    if os.path.exists(vp):
        n, bad = validate(vp, os.path.join(a.out, "validation.csv"))
        print("validation: %d runs, %d mismatches (load/store/fetch bytes)" % (n, bad))
    if not a.no_plots:
        plots(a.out, rn, gc, f_ghz, a.dram_gbps, load_measured(data))
    return 0


if __name__ == "__main__":
    sys.exit(main())
