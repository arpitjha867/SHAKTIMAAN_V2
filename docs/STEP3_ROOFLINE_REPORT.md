# Step 3 report: analytical roofline model of the SHAKTIMAAN baseline

Scope: establish the compute and memory limits of the baseline for ResNet-50 and GCN-Cora **before** running them, and separate
**theoretical** from **measured** traffic.
Code: [../software/roofline_model.py](../software/roofline_model.py). Outputs and inputs: [roofline/](roofline/).
Background: [THESIS_PRIMER.md](THESIS_PRIMER.md), [BASELINE_AND_CHANGES.md](BASELINE_AND_CHANGES.md).

---

## 1. Status of Step 3

| Part | Status | Note |
|---|---|---|
| Hardware specifications (peak compute, DRAM bandwidth, precision) | Done | Derived from the RTL and stated assumptions (section 2). The 500 GOPS / 20 GB/s placeholders are replaced. |
| Operational intensity of each workload | Done | Per layer, ResNet-50 (54 layers) and GCN-Cora (4 GEMMs). |
| Theoretical vs measured memory traffic | Done | Model reproduces the measured bytes of all 35 regression runs exactly (section 4). |
| Roofline model (plots, bounds) | Done | [roofline/roofline.png](roofline/roofline.png), [roofline/summary.csv](roofline/summary.csv). |
| Eyexam-style loss analysis | Skipped on request | Needed to explain the gap between the roofline bound and measured performance (section 7). |
| Timeloop and Accelergy | Blocked here | Not installable in this environment (section 8). |
| Reference architecture chosen, assumptions replaced by real specs | Open | 400 MHz and DDR3-1600 are still assumptions; no synthesis. |

---

## 2. Hardware inputs

| Input | Value | Source | Why it matters |
|---|---|---|---|
| Array | 16 x 16 = 256 PEs | RTL (`systolic.defines`) | Sets the compute roof and the channel-tiling granularity. |
| Precision | INT8 inputs/weights, INT32 results | RTL | Bytes per element for traffic; results leave the chip as 4 B because the ALU cannot requantise. |
| Peak compute | 512 ops/cycle x 0.4 GHz = **204.8 GOPS** | derived from the clock assumption | The flat part of the roofline. |
| Clock | 400 MHz | **assumption** (no synthesis) | Scales the compute roof linearly. |
| DRAM | DDR3-1600 x64, about **10 GB/s** effective (12.8 GB/s peak) | **assumption** | Slope of the memory roof. 6.4 GB/s (one AXI master) and 12.8 GB/s are shown as sensitivity. |
| Ridge point | 204.8 / 10 = **20.5 ops/B** | derived | Layers below it are memory-bound. |
| On-chip memory | 40 KiB, no global buffer | RTL | Weights (25.5 MB for ResNet-50) can never be resident, so they are streamed from DRAM. |

Both assumptions are inputs of the script (`--freq-mhz`, `--dram-gbps`); every number below scales with them.

---

## 3. Method: three levels of traffic

```mermaid
flowchart LR
  A["Ideal traffic<br/>each byte crosses DRAM once, INT8<br/>= algorithmic minimum"] --> R["Roofline<br/>attainable = min(compute roof, OI x bandwidth)"]
  B["Baseline-mapped traffic<br/>tiling, halo re-fetch, 16-wide padding,<br/>INT32 outputs, weight reloads"] --> R
  C["Measured traffic<br/>AXI beat counters in Bluesim"] -. "validates the rules of B" .-> B
  R --> P["per-layer bound, network bound, plots"]
```

*Why three levels:* the ideal estimate is the best any mapping could do (upper bound on performance); the baseline-mapped estimate is
what this ISA and these buffers force; the measured counters prove that the second estimate follows the real hardware. The gap between
the first two is the room an architecture or compiler change can recover.

Baseline mapping rules (taken from the working test generator, not invented):

| Rule | Consequence |
|---|---|
| One pixel of one 16-channel tile = one 16-byte beat, even when fewer channels are active | Layers with 3 input channels (conv1) move 16 B per pixel. |
| Weights are loaded per tile: `k*k*Cin` rows of 16 B for each output-channel tile | Weights are re-fetched for every spatial tile. |
| Input width x stride <= 15, output tile <= 128 pixels, IBUF 256 pixel rows | Feature maps are cut into strips with a halo; interior halo rows are loaded twice. |
| IBUF holds all input-channel tiles only if `rows x width x tiles <= 256`; otherwise the input is re-loaded for every output-channel tile | Large channel counts re-read the input many times (partial sums cannot leave OBUF). |
| Results leave as INT32 (4 B per element); shortcut added by pre-loading it into OBUF as INT32 | Output and residual traffic is 4x the INT8 minimum. |
| Instruction fetch: 16 B per instruction | Counted; small. |

*Significance:* these rules define "the baseline" for traffic. A different compiler (for example different loop order) lands between the
ideal and this estimate, so the baseline-mapped value should be read as the result of the simple per-tile mapping.

---

## 4. Theoretical vs measured traffic (validation)

The model predicts load, store and fetch bytes of every regression test from its arguments. Result: **35 of 35 runs match exactly**
([roofline/validation.csv](roofline/validation.csv)); covered: 1x1 GEMM with and without pre-load, ALU/ReLU, conv 1/3/5/7, stride 2,
padding, 3-channel and 8-channel inputs, two input-channel tiles, two output-channel tiles, pooling.

*Why:* it shows the byte-counting rules are correct before they are applied to layers that cannot yet be simulated.
*Limit:* the tests are single-tile programs. The step from one tile to a whole layer (greedy strip tiling, input residency rule, no weight
reuse across tiles) is a modelling assumption, not yet measured.

The measured points (black squares in the plot) use the same definition of operational intensity (ops / load+store bytes).

---

## 5. Results

![roofline](roofline/roofline.png)

*Reading the plot:* each marker is placed at the roofline bound of one layer. Circles: ideal traffic. Crosses: baseline-mapped traffic.
Squares: measured test kernels. The crosses move left (lower intensity) of the circles; the squares are far below the roof.

### 5.1 Network level (10 GB/s)

| | ResNet-50 | GCN-Cora (dense adjacency) |
|---|---|---|
| Work executed | 4.089 GMAC (8.18 GOP) | 0.231 GMAC |
| Useful (non-zero) work | 4.089 GMAC | 0.0014 GMAC (0.6 %) |
| DRAM traffic, ideal | 52.2 MB | 18.8 MB |
| DRAM traffic, baseline-mapped | 347 MB (**6.7x**) | 22.1 MB (1.17x) |
| Operational intensity, ideal / baseline | 157 / 23.5 ops/B | 24.6 / 21.0 ops/B |
| Memory-bound layers (baseline-mapped) | 23 of 54 | 1 of 4 |
| Roofline-bound time, ideal / baseline | 45.1 / 52.6 ms | 2.92 / 2.92 ms |
| Effective GOPS, ideal / baseline | 181 / 155 (76 % of peak) | 158 / 158 |

At 6.4 GB/s the baseline-mapped ResNet-50 bound rises to 67.1 ms (38 memory-bound layers, 122 GOPS); at 12.8 GB/s it is 49.1 ms
(13 memory-bound layers, 167 GOPS). Full table: [roofline/summary.csv](roofline/summary.csv).

*Why 181 GOPS even with ideal traffic:* the roof is lowered by **mapping utilisation**: conv1 uses 3 of 16 array rows (18.8 %), and the
7-class GCN layers use 7 of 16 columns (44 %). The minimum time at 100 % of peak would be 8.18 GOP / 204.8 GOPS = 40 ms.

### 5.2 ResNet-50 by stage (10 GB/s)

| Stage | GMAC | Ideal MB | Baseline MB | Inflation | Memory-bound layers |
|---|---|---|---|---|---|
| conv1 | 0.118 | 0.4 | 15.3 | **42x** | 0 (compute-bound after mapping at 18.8 % of the roof) |
| conv2_x | 0.668 | 10.2 | 57.4 | 5.6x | 5 of 10 |
| conv3_x | 1.028 | 9.8 | 90.5 | 9.2x | 5 of 13 |
| conv4_x | 1.464 | 13.0 | 104.9 | 8.1x | 7 of 19 |
| conv5_x | 0.809 | 16.7 | 77.1 | 4.6x | 5 of 10 |
| fc | 0.002 | 2.1 | 2.3 | 1.1x | 1 of 1 (intensity 2 ops/B) |

Where the 347 MB comes from: input re-fetch 203 MB (ideal 10.7), weight re-loads 69 MB (ideal 25.5), INT32 outputs 42 MB, INT32
residual pre-loads 22 MB, instruction fetch 11 MB (1362 spatial tiles in total).

![traffic inflation](roofline/traffic_inflation.png)

*Significance:* with ideal traffic only the fully connected layer is memory-bound; the memory-bound layers of the baseline are created
by the mapping (re-fetch and INT32 traffic), not by the workload. This points directly at the places where an architecture change can
help: output-channel-stationary input reuse, on-chip requantisation (INT8 outputs), weight reuse across tiles, strided/halo-aware loads.

### 5.3 GCN-Cora

| GEMM | Shape (M x K x N) | Ideal OI | Baseline OI | Note |
|---|---|---|---|---|
| X W1 | 2708 x 1433 x 16 | 31.5 | 26.6 | feature transform, fits the array |
| A H1 | 2708 x 2708 x 16 | 31.6 | 27.1 | dense adjacency, 7.3 MB |
| H W2 | 2708 x 16 x 7 | 9.7 | 4.8 | memory-bound, 7 of 16 columns used |
| A H2 | 2708 x 2708 x 7 | 13.9 | 12.0 | dense adjacency again |

*Significance:* the roofline calls these GEMMs compute-bound, but only 0.6 % of the executed MACs are non-zero (adjacency and bag-of-words
features are sparse). **Useful throughput is therefore about 1 GOPS** (2.8 MOP in 2.9 ms) despite 158 GOPS "effective". The roofline hides
this; a sparse-aware comparison (useful ops per second) must be used for GCN.

---

## 6. Measured vs roofline (test kernels)

| 3x3 conv 8x8x16 -> 16 | Cycles | GOPS | % of roof (204.8) |
|---|---|---|---|
| ideal memory | 5581 | 21.1 | 10.3 % |
| 30-cycle latency, 10 GB/s | 12001 | 9.8 | 4.8 % |
| 60-cycle latency | 18421 | 6.4 | 3.1 % |

The operational intensity of this kernel (39.7 ops/B) is above the ridge, so the roofline says "compute-bound, 204.8 GOPS attainable".
The simulation reaches 10 % of that with ideal memory and 5 % with realistic latency.

*Significance:* **the roofline bound is not reachable by the baseline as built.** It is an upper bound only. The gap is caused by
properties the roofline cannot see: about 3.2 cycles per pixel in the GEMM (ideal 1, cause not analysed), load/GEMM/store units that do
not overlap, and one outstanding read in the fabric (latency-bound loading). Network-level estimates in 5.1 are therefore best-case
bounds; a measured per-tile run times the layer count would be the realistic baseline.

---

## 7. Skipped and open items

| Item | Why it matters | Needed |
|---|---|---|
| Eyexam-style loss analysis (skipped on request) | Explains the 10 %-of-roof gap step by step (PE utilisation, mapping, buffer capacity, bandwidth, latency, overlap) | Per-layer waterfall from 204.8 GOPS down to measured; the 3.2 cycles/pixel GEMM gap must be analysed first |
| Reference architecture and real specs | 400 MHz and 10 GB/s are assumptions | Synthesis (frequency, area) and a chosen DRAM |
| Layer-level measurement | Tile-to-layer extrapolation is modelled, not measured | Layer-to-instruction compiler, larger memory map, per-layer simulation (see THESIS_PRIMER section 4) |
| Modelling assumptions below | May shift the baseline-mapped traffic | Check against the compiler once it exists |

Modelling assumptions (all in `roofline_model.py`):
1. Batch size 1; BatchNorm folded into weights/bias; ResNet-50 v1.5 (stride on the 3x3 convolution).
2. 3x3/stride-2 max-pool after conv1 is fused into the ALU pass (only 2x2 pooling is tested in the RTL); global average pool is done on the host.
3. Shortcut added by pre-loading it as INT32 into OBUF; requantisation between layers on the host (its traffic is not counted).
4. Stride-2 layers load the full contiguous column span of a strip (no strided/skipping loads).
5. Weights are not kept across spatial tiles; the input stays resident only if all input-channel tiles fit in IBUF.
6. GCN: dense GEMMs on the quantised, normalised adjacency (2-layer, hidden 16, 7 classes); Cora has 2708 nodes, 1433 features, 10556
   edges plus self-loops; about 49 k non-zero features (approximate figure, used only for the useful-MAC count).
7. No DRAM efficiency effects (row misses, refresh), no host or CPU traffic.

---

## 8. Timeloop and Accelergy

Not run. The environment has no root access and no container runtime, and the Timeloop build needs libraries that are not installed
(libconfig++, ncurses headers, NTL, barvinok, isl, polylib). Building all of them from source in user space was judged out of scope here.
To run them elsewhere, the architecture is: 16 x 16 weight-stationary PE array with a 2-entry FIFO per link, 40 KiB of SRAM (IBUF 4 KiB,
WBUF 4 KiB, OBUF 32 KiB, 16 banks), 128-bit DRAM interface; and the workloads are the layer lists in `roofline_model.py`. Energy and area
would need a technology library (for example 28 nm); none exists for this design yet.

---

## 9. Reproduce

```bash
python3 software/roofline_model.py                       # writes docs/roofline/*.csv and *.png, prints validation
python3 software/roofline_model.py --freq-mhz 500 --dram-gbps 20 --out /tmp/rf   # other assumptions
```

Measured inputs are in [roofline/data/](roofline/data/) (copies of `build_soc/regression_perf.csv` and `mem_sweep.csv`).
