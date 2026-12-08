#!/usr/bin/env python3
"""Generate build_soc/code.mem and build_soc/soc_test.defines for mkTbSoc.

Each test builds a program (instructions), places input/weights in memory, computes the expected
output with a Python golden model and stores it at EXP; the testbench compares OUT with EXP.

Tests (--test):
  gemm1x1      LOAD, LOAD, GEMM (1x1 conv), ALU add, STORE            [--pixels N] [--preload 0|1]
  conv3x3      3x3 conv, pad 1, stride 1, accumulate 9 kernel offsets, optional ReLU / 2x2 max-pool
  conv3x3_s2   3x3 conv, pad 1, stride 2
  conv_cout32  3x3 conv with 32 output channels: weights reloaded between output tiles (token protocol)
  conv_cin32   3x3 conv with 32 input channels: accumulation over channel tiles (weights reloaded)
  relu         GEMM + ALU ReLU only
  pool         GEMM + ReLU + 2x2 max-pool
  gcn          one GCN layer on a small graph in two runs: --stage 1 is T = X*W, --stage 2 is ReLU(A*T_q)
               (T_q = T saturated to int8 by the host, as the ALU cannot requantise)         [--nodes N<=16]
Memory map (must match src/Soc.bsv): base 0x00800000, 16 bytes per line.
"""
import argparse
import json
import os
import random

MEM_BASE = 0x00800000
IBUF_START = 0x01000000
WBUF_START = 0x02000000
OBUF1_START = 0x03000000

PROG = 0x00800000
INP = 0x00810000
WGT = 0x00820000
OUT = 0x00830000
EXP = 0x00840000
ZERO = 0x00850000

OP_LOAD, OP_STORE, OP_GEMM, OP_ALU = 8, 9, 10, 11
ALU_MAX, ALU_MIN, ALU_ADD, ALU_SHIFT = 0, 1, 2, 3
SENTINEL = int("DEADBEEF" * 4, 16)

# dependency flags: pop_prev, push_prev, pop_next, push_next
POP_PREV, PUSH_PREV, POP_NEXT, PUSH_NEXT = 8, 4, 2, 1

ROWS = COLS = 16


def pack(fields):
    """fields: list of (value, width), MSB first."""
    v = 0
    for val, w in fields:
        assert 0 <= val < (1 << w), (val, w)
        v = (v << w) | val
    return v


def instr(opcode, flags, params):
    return (opcode << 124) | (flags << 120) | params


def mem_params(dram, sram, x, y, z, zs, ys, bitwidth):
    return pack([(dram, 32), (sram, 26), (x, 8), (y, 8), (z, 8), (zs, 8), (ys, 8),
                 (0, 1), (bitwidth, 1), (0, 20)])


def gemm_params(inp, out, wgt, h, w, stride_h=1, stride_w=1, pad=(0, 0, 0, 0), preload=0,
                rows=ROWS, cols=COLS):
    pl, pr, pt, pb = pad
    return pack([(inp & 0x7FFF, 15), (out, 15), (wgt, 15), (h, 8), (w, 8), (rows, 8), (cols, 8),
                 (stride_h, 4), (stride_w, 4), (pl, 4), (pr, 4), (pt, 4), (pb, 4), (preload, 1), (0, 18)])


def alu_params(op, inp, out, oh, ow, wh, ww, s_ow, s_r, s_s, active=COLS, use_imm=0, imm=0):
    return pack([(op, 2), (inp, 15), (out, 15), (oh, 8), (ow, 8), (wh, 4), (ww, 4),
                 (s_ow, 8), (s_r, 8), (s_s, 8), (active, 8), (use_imm, 1), (imm, 8), (0, 23)])


def s8(v):
    return v & 0xFF


def s32(v):
    return v & 0xFFFFFFFF


class Test:
    def __init__(self):
        self.prog = []
        self.mem = {}          # line index -> 128-bit value
        self.out_words = []    # expected output int32 words, in store order
        self.macs = 0          # array MACs issued: pixels x active rows x active columns, summed over GEMMs
        self.counts = {"LOAD": 0, "STORE": 0, "GEMM": 0, "ALU": 0}

    def put(self, addr, val):
        assert (addr - MEM_BASE) % 16 == 0
        self.mem[(addr - MEM_BASE) // 16] = val

    def add(self, opcode, flags, params):
        self.prog.append(instr(opcode, flags, params))
        self.counts[{OP_LOAD: "LOAD", OP_STORE: "STORE", OP_GEMM: "GEMM", OP_ALU: "ALU"}[opcode]] += 1
        if opcode == OP_GEMM:
            # fields from the top of the 120 parameter bits: 3x15 addresses, height, width, rows, cols (8 bits each)
            h = (params >> 67) & 0xFF
            w = (params >> 59) & 0xFF
            rows = (params >> 51) & 0xFF
            cols = (params >> 43) & 0xFF
            self.macs += h * w * rows * cols

    def put_bytes(self, base, rows):
        """rows: list of 16 signed int8 values per line (bank 0 = first byte)."""
        for i, r in enumerate(rows):
            assert len(r) == 16
            self.put(base + 16 * i, int.from_bytes(bytes(s8(x) for x in r), "big"))

    def expect(self, pixels):
        """pixels: list of int lists (int32 results of any equal length), in the order the STOREs write them."""
        for p in pixels:
            self.out_words.extend(p)

    def finish(self, out_path, args=None):
        assert len(self.out_words) % 4 == 0, "output must be a whole number of 16-byte beats"
        n_beats = len(self.out_words) // 4
        for i, v in enumerate(self.prog):
            self.put(PROG + 16 * i, v)
        for b in range(n_beats):
            beat = sum(s32(self.out_words[4 * b + j]) << (32 * j) for j in range(4))
            self.put(EXP + 16 * b, beat)
            self.put(OUT + 16 * b, SENTINEL)
            self.put(ZERO + 16 * b, 0)
        last = max(self.mem)
        d = os.path.dirname(out_path) or "."
        os.makedirs(d, exist_ok=True)
        with open(out_path, "w") as f:
            for i in range(last + 1):
                f.write("%032x\n" % self.mem.get(i, 0))
        with open(os.path.join(d, "soc_test.defines"), "w") as f:
            f.write("`define NUM_INS %d\n`define OUT_BEATS %d\n" % (len(self.prog), n_beats))
            f.write("`define MEM_RD_LAT %d\n`define MEM_BW %d\n`define MAX_CYCLES %d\n"
                    % (args.mem_lat, args.mem_bw, args.max_cycles))
        info = {"macs": self.macs, "ops": 2 * self.macs, "instructions": self.counts,
                "output_bytes": n_beats * 16, "mem_lat": args.mem_lat, "mem_bw_bytes_per_cycle": args.mem_bw}
        with open(os.path.join(d, "test_info.json"), "w") as f:
            json.dump(info, f, indent=1)
        print("wrote %s: %d instructions, %d output words, %d output beats"
              % (out_path, len(self.prog), len(self.out_words), n_beats))


def rnd_rows(rnd, n, lo, hi):
    return [[rnd.randint(lo, hi) for _ in range(16)] for _ in range(n)]


# --------------------------------------------------------------------------------------------
def test_gemm1x1(a, rnd):
    t = Test()
    n = a.pixels
    inp = rnd_rows(rnd, n, 0, a.maxval)
    wgt = rnd_rows(rnd, ROWS, 0, a.maxval)
    t.put_bytes(INP, inp)
    t.put_bytes(WGT, wgt)
    t.add(OP_LOAD, 0, mem_params(INP, IBUF_START, 1, n, ROWS, 16, 16, 1))
    if a.preload:
        t.add(OP_LOAD, 0, mem_params(ZERO, OBUF1_START, 1, n, COLS, 16, 16, 0))
    t.add(OP_LOAD, PUSH_NEXT, mem_params(WGT, WBUF_START, 1, ROWS, COLS, 16, 16, 1))
    t.add(OP_GEMM, POP_PREV | PUSH_NEXT, gemm_params(0, 0, 0, 1, n, preload=a.preload))
    t.add(OP_ALU, POP_PREV | PUSH_NEXT, alu_params(ALU_ADD, 0, 0, 1, n, 1, 1, n, 1, 1))
    t.add(OP_STORE, POP_PREV, mem_params(OUT, OBUF1_START, 1, n, COLS, 16, 16, 0))
    t.expect([[sum(inp[p][k] * wgt[k][c] for k in range(ROWS)) for c in range(COLS)] for p in range(n)])
    return t


def conv_pads(hin, win, hout, wout, stride, k, r, s):
    """Pad flags (left, right, top, bottom) for kernel offset (r, s), pad = k//2; checks the ISA can express them."""
    pad = k // 2

    def counts(n_out, n_in, kk):
        bad = [o for o in range(n_out) if not (0 <= stride * o + kk - pad < n_in)]
        lead = 0
        while lead < len(bad) and bad[lead] == lead:
            lead += 1
        trail = 0
        while trail < len(bad) - lead and bad[len(bad) - 1 - trail] == n_out - 1 - trail:
            trail += 1
        assert lead + trail == len(bad), "padding pattern not expressible: %s" % bad
        assert lead <= 15 and trail <= 15
        return lead, trail
    top, bot = counts(hout, hin, r)
    left, right = counts(wout, win, s)
    return (left, right, top, bot)


def test_conv(a, rnd, hin, win, stride, cin_tiles, n_otiles, relu, pool, k=3, cin=16, cout=16, pool_op="max"):
    t = Test()
    pad = k // 2
    hout = (hin + 2 * pad - k) // stride + 1
    wout = (win + 2 * pad - k) // stride + 1
    n = hout * wout
    kk = k * k
    assert win * stride <= 15 and n <= 128 and hin * win * cin_tiles <= 256
    assert cin_tiles == 1 or cin == 16
    assert cout % 4 == 0 and 1 <= cin <= 16 and 4 <= cout <= 16
    rows_per_tile = cin if cin_tiles == 1 else 16
    # data: ifmap[tile][pixel][16] (channels >= cin are zero), weights[o][ct][tile][k][c]
    ifm = [[[rnd.randint(-8, 7) if c < (cin if cin_tiles == 1 else 16) else 0 for c in range(16)]
            for _ in range(hin * win)] for _ in range(cin_tiles)]
    wgt = [[[[[rnd.randint(-4, 3) if (kr < rows_per_tile and c < cout) else 0 for c in range(16)]
              for kr in range(rows_per_tile)] for _ in range(kk)] for _ in range(cin_tiles)]
           for _ in range(n_otiles)]
    # IBUF layout: channel tile ct occupies indices [ct*hin*win, (ct+1)*hin*win)
    ifm_flat = [row for ct in range(cin_tiles) for row in ifm[ct]]
    t.put_bytes(INP, ifm_flat)
    t.add(OP_LOAD, 0, mem_params(INP, IBUF_START, 1, len(ifm_flat), rows_per_tile, 16, 16, 1))

    # weight chunk = the k*k kernel-offset tiles of one (output tile, input-channel tile)
    chunks = [(o, ct) for o in range(n_otiles) for ct in range(cin_tiles)]
    chunk_len = kk * rows_per_tile
    assert chunk_len <= 255, "weights of one chunk do not fit in a LOAD / WBUF"
    single_load = chunk_len * len(chunks) <= 255
    chunk_rows = {}
    for (o, ct) in chunks:
        rows = []
        for ti in range(kk):
            rows += wgt[o][ct][ti]
        chunk_rows[(o, ct)] = rows
    if single_load:
        allrows = [row for c in chunks for row in chunk_rows[c]]
        t.put_bytes(WGT, allrows)
        t.add(OP_LOAD, PUSH_NEXT, mem_params(WGT, WBUF_START, 1, len(allrows), cout, 16, 16, 1))

    out_words_pixels = []
    pooled_n = (hout // 2) * (wout // 2)
    for o in range(n_otiles):
        obase = o * n if not pool else o * (n + pooled_n)
        for ct in range(cin_tiles):
            ci = chunks.index((o, ct))
            more_chunks = ci < len(chunks) - 1
            if not single_load:
                base = WGT + ci * chunk_len * 16
                t.put_bytes(base, chunk_rows[(o, ct)])
                fl = PUSH_NEXT | (POP_NEXT if ci > 0 else 0)
                t.add(OP_LOAD, fl, mem_params(base, WBUF_START, 1, chunk_len, cout, 16, 16, 1))
                w_off = 0
            else:
                w_off = ci * chunk_len
            for ti in range(kk):
                r, s = divmod(ti, k)
                padf = conv_pads(hin, win, hout, wout, stride, k, r, s)
                inp_addr = ct * hin * win + (r - pad) * win + (s - pad)
                fl = 0
                if ti == 0 and (not single_load or ci == 0):
                    fl |= POP_PREV
                if ti == kk - 1:
                    if not single_load and more_chunks:
                        fl |= PUSH_PREV
                    if ct == cin_tiles - 1:
                        fl |= PUSH_NEXT
                t.add(OP_GEMM, fl, gemm_params(inp_addr, obase, w_off + ti * rows_per_tile, hout, wout,
                                               stride * win, stride, padf,
                                               preload=0 if (ct == 0 and ti == 0) else 1,
                                               rows=rows_per_tile, cols=cout))
        # golden
        res = []
        for oy in range(hout):
            for ox in range(wout):
                acc = [0] * cout
                for ct in range(cin_tiles):
                    for r in range(k):
                        for s in range(k):
                            iy, ix = stride * oy + r - pad, stride * ox + s - pad
                            if 0 <= iy < hin and 0 <= ix < win:
                                px = ifm[ct][iy * win + ix]
                                wk = wgt[o][ct][r * k + s]
                                for c in range(cout):
                                    acc[c] += sum(px[kr] * wk[kr][c] for kr in range(rows_per_tile))
                res.append(acc)
        if relu:
            res = [[max(0, v) for v in p] for p in res]
            fl = POP_PREV | (0 if pool else PUSH_NEXT)
            t.add(OP_ALU, fl, alu_params(ALU_MAX, obase, obase, 1, n, 1, 1, n, 1, 1, active=cout, use_imm=1, imm=0))
        else:
            t.add(OP_ALU, POP_PREV | PUSH_NEXT,
                  alu_params(ALU_ADD, obase, obase, 1, n, 1, 1, n, 1, 1, active=cout))
        if pool:
            ph, pw = hout // 2, wout // 2
            pres = []
            for py in range(ph):
                for px_ in range(pw):
                    win_vals = [[res[(2 * py + dy) * wout + 2 * px_ + dx][c] for dy in (0, 1) for dx in (0, 1)]
                                for c in range(cout)]
                    pres.append([max(v) if pool_op == "max" else sum(v) for v in win_vals])
            t.add(OP_ALU, PUSH_NEXT, alu_params(ALU_MAX if pool_op == "max" else ALU_ADD, obase, obase + n,
                                                ph, pw, 2, 2, 2 * wout, 2, wout, active=cout))
            res, sbase, sn = pres, obase + n, pooled_n
        else:
            sbase, sn = obase, n
        # packed output: cout words per pixel
        t.add(OP_STORE, POP_PREV, mem_params(OUT + 4 * len(out_words_pixels) * cout, OBUF1_START + 16 * sbase,
                                             1, sn, cout, cout, cout, 0))
        out_words_pixels += res
    t.expect(out_words_pixels)
    return t


def test_alu(a, rnd):
    """GEMM 1x1 followed by a single ALU op in place: max/min/add with an immediate."""
    t = Test()
    n = a.pixels
    inp = rnd_rows(rnd, n, -8, 7)
    wgt = rnd_rows(rnd, ROWS, -4, 3)
    t.put_bytes(INP, inp)
    t.put_bytes(WGT, wgt)
    t.add(OP_LOAD, 0, mem_params(INP, IBUF_START, 1, n, ROWS, 16, 16, 1))
    t.add(OP_LOAD, PUSH_NEXT, mem_params(WGT, WBUF_START, 1, ROWS, COLS, 16, 16, 1))
    t.add(OP_GEMM, POP_PREV | PUSH_NEXT, gemm_params(0, 0, 0, 1, n))
    opc = {"max": ALU_MAX, "min": ALU_MIN, "add": ALU_ADD}[a.alu]
    t.add(OP_ALU, POP_PREV | PUSH_NEXT, alu_params(opc, 0, 0, 1, n, 1, 1, n, 1, 1, use_imm=1, imm=a.imm))
    t.add(OP_STORE, POP_PREV, mem_params(OUT, OBUF1_START, 1, n, COLS, 16, 16, 0))
    f = {"max": max, "min": min, "add": lambda x, y: x + y}[a.alu]
    t.expect([[f(a.imm, sum(inp[p][k] * wgt[k][c] for k in range(ROWS))) for c in range(COLS)] for p in range(n)])
    return t


def test_relu(a, rnd):
    t = Test()
    n = a.pixels
    inp = rnd_rows(rnd, n, -8, 7)
    wgt = rnd_rows(rnd, ROWS, -4, 3)
    t.put_bytes(INP, inp)
    t.put_bytes(WGT, wgt)
    t.add(OP_LOAD, 0, mem_params(INP, IBUF_START, 1, n, ROWS, 16, 16, 1))
    t.add(OP_LOAD, PUSH_NEXT, mem_params(WGT, WBUF_START, 1, ROWS, COLS, 16, 16, 1))
    t.add(OP_GEMM, POP_PREV | PUSH_NEXT, gemm_params(0, 0, 0, 1, n))
    t.add(OP_ALU, POP_PREV | PUSH_NEXT, alu_params(ALU_MAX, 0, 0, 1, n, 1, 1, n, 1, 1, use_imm=1, imm=0))
    t.add(OP_STORE, POP_PREV, mem_params(OUT, OBUF1_START, 1, n, COLS, 16, 16, 0))
    t.expect([[max(0, sum(inp[p][k] * wgt[k][c] for k in range(ROWS))) for c in range(COLS)] for p in range(n)])
    return t


def gcn_data(nodes, seed):
    """Small graph, binary features, weights; returns (A, X, W, T, Tq, O) with int lists (K = 16 padded)."""
    rnd = random.Random(seed)
    n = nodes
    adj = [[1 if i == j else 0 for j in range(16)] for i in range(16)]    # self loops
    for i in range(n):
        for j in range(i + 1, n):
            if rnd.random() < 0.2:
                adj[i][j] = adj[j][i] = 1
    for i in range(16):
        for j in range(16):
            if i >= n or j >= n:
                adj[i][j] = 0
    x = [[1 if (i < n and rnd.random() < 0.3) else 0 for _ in range(16)] for i in range(16)]
    w = rnd_rows(rnd, ROWS, -4, 3)
    t = [[sum(x[i][k] * w[k][c] for k in range(16)) for c in range(16)] for i in range(16)]
    tq = [[max(-128, min(127, v)) for v in row] for row in t]
    o = [[max(0, sum(adj[i][j] * tq[j][c] for j in range(16))) for c in range(16)] for i in range(16)]
    return adj, x, w, t, tq, o


def test_gcn(a):
    t = Test()
    n = a.nodes
    adj, x, w, tmat, tq, o = gcn_data(n, a.seed)
    if a.stage == 1:
        t.put_bytes(INP, x[:n])
        t.put_bytes(WGT, w)
        t.add(OP_LOAD, 0, mem_params(INP, IBUF_START, 1, n, ROWS, 16, 16, 1))
        t.add(OP_LOAD, PUSH_NEXT, mem_params(WGT, WBUF_START, 1, ROWS, COLS, 16, 16, 1))
        t.add(OP_GEMM, POP_PREV | PUSH_NEXT, gemm_params(0, 0, 0, 1, n))
        t.add(OP_ALU, POP_PREV | PUSH_NEXT, alu_params(ALU_ADD, 0, 0, 1, n, 1, 1, n, 1, 1))
        t.add(OP_STORE, POP_PREV, mem_params(OUT, OBUF1_START, 1, n, COLS, 16, 16, 0))
        t.expect(tmat[:n])
    else:
        t.put_bytes(INP, adj[:n])
        t.put_bytes(WGT, tq)
        t.add(OP_LOAD, 0, mem_params(INP, IBUF_START, 1, n, ROWS, 16, 16, 1))
        t.add(OP_LOAD, PUSH_NEXT, mem_params(WGT, WBUF_START, 1, ROWS, COLS, 16, 16, 1))
        t.add(OP_GEMM, POP_PREV | PUSH_NEXT, gemm_params(0, 0, 0, 1, n))
        t.add(OP_ALU, POP_PREV | PUSH_NEXT, alu_params(ALU_MAX, 0, 0, 1, n, 1, 1, n, 1, 1, use_imm=1, imm=0))
        t.add(OP_STORE, POP_PREV, mem_params(OUT, OBUF1_START, 1, n, COLS, 16, 16, 0))
        t.expect(o[:n])
    return t


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--test", default="gemm1x1")
    ap.add_argument("--pixels", type=int, default=2, help="gemm1x1/relu/alu: ifmap pixels")
    ap.add_argument("--preload", type=int, default=0, help="gemm1x1: GEMM preload_output flag")
    ap.add_argument("--size", type=int, default=None, help="conv tests: input height = width (default 8; 7 for stride 2)")
    ap.add_argument("--relu", type=int, default=1, help="conv tests: add ReLU")
    ap.add_argument("--k", type=int, default=3, help="conv: kernel size (1, 3, 5, 7)")
    ap.add_argument("--stride", type=int, default=1, help="conv: stride")
    ap.add_argument("--cin", type=int, default=16, help="conv: active input channels (<=16, one tile)")
    ap.add_argument("--cout", type=int, default=16, help="conv: active output channels (multiple of 4)")
    ap.add_argument("--cin-tiles", type=int, default=1)
    ap.add_argument("--cout-tiles", type=int, default=1)
    ap.add_argument("--pool", default="none", help="conv: none | max | sum (2x2, stride 2)")
    ap.add_argument("--nodes", type=int, default=16, help="gcn test: number of graph nodes (<= 16)")
    ap.add_argument("--stage", type=int, default=1, help="gcn test: 1 = X*W, 2 = ReLU(A*T_q)")
    ap.add_argument("--alu", default="max", help="alu test: max | min | add")
    ap.add_argument("--imm", type=int, default=0, help="alu test: immediate 0..255")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--maxval", type=int, default=7)
    ap.add_argument("--mem-lat", type=int, default=0, help="memory model: read latency in cycles (0 = ideal)")
    ap.add_argument("--mem-bw", type=int, default=0, help="memory model: shared read+write bytes per cycle (0 = unlimited)")
    ap.add_argument("--max-cycles", type=int, default=2000000, help="testbench timeout in cycles")
    ap.add_argument("--out", default="build_soc/code.mem")
    a = ap.parse_args()
    rnd = random.Random(a.seed)
    name = a.test
    presets = {"conv3x3": dict(), "conv3x3_s2": dict(stride=2), "conv_cout32": dict(cout_tiles=2),
               "conv_cin32": dict(cin_tiles=2), "pool": dict(pool="max")}
    if name == "gemm1x1":
        t = test_gemm1x1(a, rnd)
    elif name == "relu":
        t = test_relu(a, rnd)
    elif name == "alu":
        t = test_alu(a, rnd)
    elif name == "gcn":
        t = test_gcn(a)
    elif name == "conv" or name in presets:
        for key, val in presets.get(name, {}).items():
            setattr(a, key.replace("-", "_"), val)
        if a.size is None:
            a.size = 7 if a.stride == 2 else 8
        t = test_conv(a, rnd, a.size, a.size, a.stride, a.cin_tiles, a.cout_tiles, a.relu, a.pool != "none",
                      k=a.k, cin=a.cin, cout=a.cout, pool_op=a.pool if a.pool != "none" else "max")
    else:
        raise SystemExit("unknown test " + name)
    t.finish(a.out, a)


if __name__ == "__main__":
    main()
