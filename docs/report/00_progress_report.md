# Progress report in easy words: what is done, the concepts behind it, and what comes next

Thesis: *a reconfigurable accelerator for CNN and GNN workloads on a RISC-V SoC.* Baseline = the open **SHAKTIMAAN** accelerator (IIT Madras).
Longer reports: [01 roofline](01_roofline_analysis.md), [02 architecture](02_baseline_architecture.md), [03 examples](03_workload_walkthrough.md), [04 dataflow](04_dataflow_analysis.md).

---

## 1. The goal in one picture

```mermaid
flowchart LR
  A["Build a working,<br/>measurable baseline"] --> B["Find where it<br/>loses performance"] --> C["Improve it for<br/>CNN + GNN"] --> D["Compare with<br/>the baseline"]
  style A fill:#e3f1d8
  style B fill:#e3f1d8
  style C fill:#fde9c9
  style D fill:#fde9c9
```
Green = done so far. Orange = next.

---

## 2. What has been done

| Step | Work | Result |
|---|---|---|
| 1 | Got the original code to build and run (Bluespec compiler 2021.12.1; the 2026 one crashes) | RTL generated, simulated in Bluesim |
| 2 | Fixed 8 bugs in the original design (lost data, ALU result, fetch deadlocks, output slowdown) | design now gives correct results |
| 3 | Wrote a testbench and a Python "golden model" | every test says PASS/FAIL automatically |
| 4 | Verified 35 tests (conv 1x1 to 7x7, stride, padding, ReLU, pooling, channel tiling) | all PASS, bit-exact |
| 5 | Added counters (cycles per unit, bytes on the bus) and a slow-memory model | we can measure, not guess |
| 6 | Built an analytical model (roofline) for ResNet-50 and GCN-Cora | limits known before running |
| 7 | Traced one CNN layer and one GCN layer through the hardware | clear examples for the thesis |
| 8 | Wrote reports, figures and slides | in `docs/report/` |

---

## 3. Concepts you need (short)

### 3.1 Systolic array and "weight stationary"
A grid of 16 x 16 small multipliers (PEs). **Weights stay in the PEs. Pixels flow right. Partial sums flow down.** Each PE does `sum = sum + weight x pixel`.

![array](figures/array_dataflow.png)

Why: data is fetched once and reused many times, so less memory traffic. Other dataflows keep something else still (see [04](04_dataflow_analysis.md)).

![dataflows](figures/dataflows.png)

### 3.2 A CNN layer is a matrix multiply
A 3x3 convolution = **9 small matrix multiplies added together** (one per kernel position). Our chip does one per instruction (GEMM) and keeps the running sum on chip.

### 3.3 A GNN layer = gather, then multiply
`H' = ReLU( A x (X x W) )`. `X x W` is a normal matrix multiply. `A x (...)` adds up neighbour rows. **A is mostly zeros**, but our dense array multiplies the zeros too (99.4% wasted on Cora).

### 3.4 How the chip runs a program
Four instruction types: **LOAD, GEMM, ALU, STORE.** Four units run them in order and pass small "tokens" to say *data ready* or *buffer free*.

```mermaid
flowchart LR
  L["LOAD"] -- "data ready" --> G["GEMM"]
  G -- "buffer free" --> L
  G -- "result ready" --> A["ALU (ReLU)"]
  A -- "buffer free" --> G
  A -- "result ready" --> S["STORE"]
  S -- "buffer free" --> A
```

![architecture](figures/architecture_simple.png)

### 3.5 How we measure without a chip
Bluespec RTL -> compiler -> **Bluesim** (cycle-accurate software simulator) -> counters -> CSV. A Python **golden model** gives the right answer to compare with.

```mermaid
flowchart LR
  R["RTL"] --> S["Bluesim + testbench"] --> C["counters / CSV"] --> M["roofline model"]
  P["Python program generator<br/>+ golden model"] --> S
```

### 3.6 Roofline (speed limit chart)
Speed = the smaller of **chip peak** and **(ops per byte) x (memory bandwidth)**. Left of the corner = memory-bound; right = compute-bound. It gives an **upper bound**.

![roofline](figures/roofline_theory.png)

Our assumed numbers (not measured, no synthesis yet): 400 MHz, 10 GB/s -> peak 204.8 GOPS.

---

## 4. Main results (what we learned)

| Finding | Number |
|---|---|
| ResNet-50 data moved, minimum vs baseline tiling | 52 MB vs 347 MB (6.7x) |
| Loading from memory | about 1 GB/s (not 10): 6.2 cycles per 16 bytes |
| One GEMM instruction | 66 fixed cycles + about 3 cycles per pixel (ideal: 1) |
| Units overlap? | No: load, compute, store run one after another |
| 3x3 conv example | 6% of peak; measured speed is 5-10% of the roofline bound |
| GCN-Cora | 99.4% of the dense multiplications are by zero |

![timeline](figures/cnn_timeline.png)

---

## 5. Is the baseline "complete"? (short answer)

**Yes, as hardware: the design is fixed, correct and measured.** We keep its weaknesses on purpose, because they are what we will improve.
**What is missing is the software around it:** a compiler, host steps, bigger-scale tests. That is why the full workloads cannot run yet.

---

## 6. Next steps

### A. Make the baseline run ResNet-50 and GCN-Cora

**Idea:** do not simulate the whole network at once. Split every layer into **tiles** (the pieces the chip can handle), simulate each *kind* of tile, then **multiply by how many tiles there are**. This also avoids needing a huge memory: one tile fits in the 1 MB memory.

```mermaid
flowchart TB
  L["Layer list<br/>(ResNet-50: 54, GCN: 4)"] --> T["Tiling plan<br/>(roofline_model.py already has it)"]
  T --> G["Tile program generator<br/>(extend gen_code_mem.py)"]
  G --> S["Bluesim run per tile type<br/>PASS + cycles per unit"]
  S --> A["Add up: cycles = tiles x tile cycles"]
  A --> R["Per-layer table + network total + roofline plot"]
```

1. **Write the layer description file** (H, W, Cin, Cout, kernel, stride, ReLU, shortcut) for ResNet-50 and GCN-Cora. `software/roofline_model.py` already has both lists.
2. **Reuse its tiling plan** (`blocks()` and `tile_traffic()`): it already decides strip widths (at most 15 columns), at most 128 pixels, and channel tiles.
3. **Extend the program generator** (`software/gen_code_mem.py`, `test_conv`) so one tile can be built for any layer:
   - more than 2 input-channel tiles (ResNet needs up to 128; GCN needs 170) and up to 63 output tiles for FC;
   - interior strips (load the halo, no padding flags on that side);
   - the shortcut add (pre-load into OBUF) and 3x3 stride-2 max-pool.
4. **Test the generator on small layers first** with the golden model (PASS = bit-exact), then on one real tile of each ResNet stage.
5. **Run all unique tile types** in Bluesim (use the memory model with 0 latency first, then 30 cycles). First measure how many cycles per second Bluesim does, to plan the runs. Raise `--max-cycles` if a tile is long.
6. **Add up** the cycles per layer and per network; compare with the roofline model. Check the "tiles x tile cycles" idea on one or two layers simulated completely.
7. **Host steps in Python:** requantise between layers (clip to INT8), fold BatchNorm, global average pool. They are not on the chip, so only describe their cost.
8. **GCN-Cora:** run the dense GEMMs the same way (22 node tiles x 170 feature tiles); also record the useful-MAC fraction.

Later, only if you need a full functional run: enlarge the memory map in `src/Soc.bsv` (`ADDR_SPACE`) and `systolic.defines`.

### B. After the baseline numbers exist
1. **Deepen the analysis:** loss waterfall (compute, mapping, memory, overlap); Timeloop/Accelergy on another machine; synthesis to replace the assumed 400 MHz and 10 GB/s.
2. **Pick the enhancements** (order by effect and effort): skewed input injection (cheap, up to about 3x on GEMM), load/compute overlap, on-chip requantisation, sparse aggregation mode, buffer partitioning, host mode control.
3. **Evaluate each one** with the same counters, same tile runs, same roofline.
4. **Write the results chapter** (before/after tables and plots).

### C. Where things are
| Need | File |
|---|---|
| Run a test | `make soc_run SOC_ARGS="--test conv3x3 --size 8"` |
| Build a program | `software/gen_code_mem.py` |
| Read cycles and traffic | `software/perf_report.py` |
| Layer lists, tiling, roofline | `software/roofline_model.py` |
| Figures | `software/report_figures.py` |
