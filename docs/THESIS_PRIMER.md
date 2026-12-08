# Thesis primer: SHAKTIMAAN baseline, theory, and status (as of v5-perf-monitor)

Goal: a measured, reproducible **baseline** (no FPGA, Bluesim) for ResNet-50 and GCN-Cora, against which architecture changes are compared with a roofline.
Details: [BASELINE_AND_CHANGES.md](BASELINE_AND_CHANGES.md) (what is baseline vs. changed), [CHANGES.md](CHANGES.md) (every edit), [../README_V2.md](../README_V2.md) (commands).

---

## 1. Theory you need

### 1.1 Convolution as matrix multiply (GEMM)

For output pixel `p`, output channel `c`, kernel offset `(r,s)`:

$$out[p][c] = \sum_{r,s}\sum_{k} in[p+(r,s)][k]\cdot w[r,s][k][c]$$

- Each `(r,s)` is one dense GEMM: (pixels x Cin) times (Cin x Cout).
- A 3x3 conv = 9 GEMMs accumulated into the same output. A 1x1 conv or a fully connected layer = 1 GEMM.
- MACs of a layer = pixels x Cin x Cout x k x k. Ops = 2 x MACs.

### 1.2 Weight-stationary systolic array

- Weights are loaded once into the PEs (row = input channel k, column = output channel c). Then the pixels stream through.
- Inputs move west to east, partial sums move north to south. PE: `acc_out = acc_in + w * in`.
- Reuse: each weight is used for every pixel of the GEMM; each input is used by all 16 columns; no partial sum leaves the array until a full column sum is done.
- A GEMM can use at most 16 input channels (rows) and 16 output channels (columns). Larger layers are **tiled** over channels and the tiles are accumulated.

```mermaid
flowchart LR
  I0["input row 0"] --> P00["PE"] --> P01["PE"] --> P0N["... 16 columns"]
  I1["input row 1"] --> P10["PE"] --> P11["PE"] --> P1N["..."]
  IN["... 16 rows"] --> PN0["PE"] --> PN1["PE"] --> PNN["..."]
  P00 -- "sum down" --> P10 -- "sum down" --> PN0 --> O0["result column 0 to OBUF"]
```

### 1.3 Roofline

$$\text{attainable ops/s}=\min\big(\text{peak compute},\ \text{operational intensity}\times \text{memory bandwidth}\big),\qquad OI=\frac{\text{ops}}{\text{bytes moved to/from DRAM}}$$

- Left of the ridge point the layer is memory-bound, right of it compute-bound.
- Assumed (not verified): 400 MHz, DDR3-1600 x64 = 12.8 GB/s peak / about 10 GB/s effective.
- Peak = 512 ops/cycle x 0.4 GHz = **204.8 GOPS**. Ridge = 204.8 / 10 = **20.5 ops/byte**.
- Roofline gives the ceiling; **latency** and **serialisation** (see section 3) can keep a design far below it, even with plenty of bandwidth.

```mermaid
flowchart LR
  A["low OI<br/>(1x1 conv, FC, GCN aggregation)<br/>slope = bandwidth"] --> R["ridge 20.5 ops/B"] --> B["high OI<br/>(3x3 conv, many channels)<br/>flat = 204.8 GOPS"]
```

### 1.4 Control: instructions and dependency tokens (VTA style)

- 128-bit instructions: LOAD(8), STORE(9), GEMM(10), ALU(11) plus 4 dependency flags (pop_prev 8, push_prev 4, pop_next 2, push_next 1).
- Four units (load, GEMM, ALU, store) run from separate queues; tokens between neighbours enforce order (load -> GEMM -> ALU -> store) and allow overlap (e.g. loading the next tile while computing).
- Data layout: bank j of a buffer = byte/word j of a 128-bit beat, so 16 channels of one pixel = one buffer index.

---

## 2. Current architecture (baseline = RTL as built)

```mermaid
flowchart TB
  CPU["CPU (testbench)<br/>writes start PC + count to 0x00900000"] --> XB["AXI4 crossbar, 128-bit"]
  XB <--> MEM["Memory 0x00800000-0x008FFFFF<br/>(1 MB; ideal, or latency/bandwidth model)"]
  subgraph ACC["mkshaktimaan"]
    FD["Fetch + decode"] --> DEP["Dependency resolver<br/>4 queues + token queues"]
    DEP --> LD["LOAD"] & GM["GEMM control"] & AL["ALU 16 lanes"] & ST["STORE"]
    LD --> IBUF["IBUF 4 KiB INT8"] & WBUF["WBUF 4 KiB INT8"] & OBUF["OBUF1+OBUF2 16 KiB each INT32"]
    IBUF --> ARR["16x16 PE array<br/>INT8xINT8 to INT32<br/>256 MAC/cycle"]
    WBUF --> ARR
    GM -.-> ARR
    ARR --> OBUF
    OBUF <--> AL
    OBUF --> ST
  end
  FD -- "fetch master" --> XB
  LD -- "load master" --> XB
  ST -- "store master" --> XB
```

| Item | Value |
|---|---|
| Array / dataflow | 16 x 16, weight stationary, INT8 x INT8 -> INT32 |
| On-chip memory | 40 KiB total, no global buffer, no NoC |
| Off-chip | AXI4 128-bit = 16 B/cycle per master (6.4 GB/s at 400 MHz); 3 masters share one DRAM |
| ALU | max, min, add, shift-left, window reduce (ReLU, max-pool, sum-pool) |
| Original limits (kept) | <=255 pixels per GEMM (<=128 when accumulating); input width x stride <=15; <=16 in/out channels per GEMM; no right shift or divide (no on-chip requantisation); INT8/INT32 only |

Not in the RTL although drawn in the repo's figures: compressor/decompressor, im2col unit, micro-op generator.

---

## 3. What was done and found

```mermaid
flowchart LR
  v1["v1 original<br/>does not run"] --> v2["v2 RTL generation<br/>BSC 2021.12.1"] --> v3["v3 SoC sim<br/>testbench, array fix"] --> v4["v4 ISA verified<br/>35-test regression"] --> v5["v5 perf monitor<br/>counters, DRAM model, GEMM fix"]
```

- 8 RTL bugs fixed (data dropped in the array, ALU write-back, fetch/decode deadlocks, output serialisation); results are bit-exact against a Python golden model (`software/gen_code_mem.py`).
- Verified: conv 1x1/3x3/5x5/7x7, stride 1 and 2, padding, accumulate over kernel offsets and 2 channel tiles, ReLU, min/max/add, 2x2 max/sum pool, programs up to about 55 instructions.
- Measured (3x3 conv, 8x8x16->16, ReLU, 147 456 MACs):

| Memory | Cycles | GOPS | Load busy | GEMM busy | Store busy |
|---|---|---|---|---|---|
| ideal | 5581 | 21.1 | 1290 | 3681 | 513 |
| 30-cycle latency, 10 GB/s | 12001 | 9.8 | 7680 | 3681 | 513 |
| 60-cycle latency | 18421 | 6.4 | 14070 | 3681 | 513 |

- **Latency-bound, not bandwidth-bound**: the fabric allows 1 outstanding read; the load unit issues 1 burst per 16-byte row, so every row pays the full memory latency. Bandwidth matters only below about 6 B/cycle.
- Units do not overlap (load + GEMM + store busy = run time); PE utilisation is about 10 % even with ideal memory.

---

## 4. Can the baseline run ResNet-50 and GCN-Cora now?

**Not yet.** The hardware operations are there; the software flow and scale are not.

| Workload | Fits the ISA? | Size |
|---|---|---|
| ResNet-50 (224x224) | Yes: conv 7x7/s2, 3x3, 1x1 (s1/s2), max-pool, ReLU, FC as 1x1 GEMM, residual add (ALU add). Needs strips (width x stride <=15), tiling over 16 channels, folded BatchNorm. Global average pool = sum-pool + host divide. | about 4.1 GMAC, 25.6 MB INT8 weights, largest activation 112x112x64 = 0.8 MB |
| GCN-Cora (2708 nodes, 1433 features, 16 hidden, 7 classes) | `X*W` = dense GEMM (fits). `A*H` has no sparse support: run as dense GEMM on the quantised adjacency (7.3 MB) or on the host. | dense about 231 MMAC; `X*W1` alone 62 MMAC; sparse `A*H` would be only 0.2 MMAC |

### What must be done

1. **Layer-to-instruction compiler**: tiling (strips of <=15 columns, <=128 pixels, 16-channel tiles), DRAM layout, dependency flags, golden model; built on `software/gen_code_mem.py`.
2. **Larger memory map** (1 MB now; ResNet-50 weights alone are 25.6 MB) and a testbench that takes program/result addresses from memory.
3. **Layer-by-layer simulation**: simulate one representative tile per layer type in Bluesim and scale by tile count (full network in Bluesim is too slow).
4. **Requantisation between layers outside the accelerator** (ALU cannot shift right); bias via folded weights or host.
5. **GCN decision**: dense adjacency vs. host sparse aggregation; document it as a baseline limitation.
6. **Baseline software double-buffering** (overlap LOAD with GEMM) is untested; decide whether the baseline includes it.

### Pending from earlier steps

- GEMM costs about 3.2 cycles per pixel for a 1x1 GEMM (ideal 1): **cause not analysed**.
- Single outstanding read in the fabric (`mkFIFOF1`): baseline property; relaxing it is an architecture change.
- Untested: stride >2, non-square images, kernels other than 1/3/5/7, >2 input-channel tiles, OBUF2, ALU shift, programs of hundreds of instructions.
- 400 MHz and DDR3 numbers are assumptions; no synthesis (frequency, area, power).
- Next in plan: dataflow study and architecture changes, compared on the same roofline.

---

## 5. Reproduce

```bash
export PATH=/opt/tools/bsc/bsc-2021.12.1-ubuntu-20.04/bin:$PATH   # never BSC 2026.07.1 (crashes)
make soc_regress                                                    # 35 tests, build_soc/regression_perf.csv
make soc_run SOC_ARGS="--test conv3x3 --size 8 --mem-lat 30 --mem-bw 25"
python3 software/perf_report.py --label my_run                      # cycles, busy per unit, GOPS, OI, roofline
make soc_memsweep SOC_ARGS="--test conv3x3 --size 8"                # latency/bandwidth sweep
```
