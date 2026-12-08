# Analytical roofline analysis of the SHAKTIMAAN baseline (ResNet-50 and GCN-Cora)

Dissertation report for Step 3: *establish the computational and memory limits of the baseline before running the workloads*, separating
**theoretical** traffic estimates from **measured** traffic. All numbers can be regenerated with `software/roofline_model.py` and `software/report_figures.py`.

Related reports: [02_baseline_architecture.md](02_baseline_architecture.md) (the hardware being analysed),
[03_workload_walkthrough.md](03_workload_walkthrough.md) (two executed examples). A short version of this report is `docs/STEP3_ROOFLINE_REPORT.md`.

---

## 1. Purpose and result in one page

*Why this step:* an architecture change is only meaningful against a baseline whose limits are understood. The roofline model tells, per layer, whether
a design can be limited by compute or by memory, and gives an upper bound that any mapping or architecture must respect.

| Question | Answer (assumed 400 MHz, DRAM 10 GB/s) |
|---|---|
| Peak compute | 204.8 GOPS (INT8), 20.5 ops/B ridge point |
| ResNet-50 work | 4.09 GMAC = 8.18 GOP per image (54 convolution/FC layers) |
| ResNet-50 DRAM traffic | 52 MB minimum; **347 MB** with the baseline's tiling (6.7x more) |
| ResNet-50 roofline bound | 45 ms (ideal traffic), 53 ms (baseline-mapped): 181 / 155 GOPS |
| GCN-Cora work | 231 MMAC executed densely, but only 1.4 MMAC (0.6 %) are non-zero |
| Do the model's numbers match the simulator? | Traffic: **yes, exactly** (35 of 35 runs). Performance: **no**, measured 5-10 % of the bound on test kernels |
| Main reason for the gap | the baseline draws about **1 GB/s** through LOAD (not 10), GEMM costs 66 fixed cycles and about 3 cycles per pixel, units do not overlap |

The roofline is therefore an **upper bound**; the real baseline sits far below it for reasons the plain model cannot see. Section 8 quantifies this and
section 10 lists what remains.

---

## 2. Theory

### 2.1 The roofline model

For a kernel that performs $W$ operations and moves $Q$ bytes between the accelerator and DRAM, the **operational intensity** is $OI=W/Q$ (ops/byte). The attainable performance is
$$P_{att}=\min\big(P_{peak},\ OI\cdot BW\big),\qquad P_{peak}=2\,N_{PE}\,f,\qquad OI_{ridge}=\frac{P_{peak}}{BW}$$
with $N_{PE}$ processing elements, clock $f$ and DRAM bandwidth $BW$. Left of the ridge point the kernel is **memory-bound** (performance rises with $OI$), right of it **compute-bound**.

![roofline theory](figures/roofline_theory.png)

For this accelerator: $P_{peak}=2\cdot 256\cdot 0.4\ \text{GHz}=204.8$ GOPS, $BW=10$ GB/s, $OI_{ridge}=20.5$ ops/B.

*Significance:* the model needs only three numbers per hardware point and one pair ($W$, $Q$) per layer, so it can be evaluated before any code is written. Its weakness is that
$Q$ is not a property of the layer alone: it depends on the **mapping** (how the layer is tiled onto the buffers), which is why this report distinguishes ideal and mapped traffic.

### 2.2 Convolution as matrix multiplication and the work count

A convolution with kernel $k\times k$, input $H\times W\times C_{in}$ and $C_{out}$ output channels performs
$$\text{MACs}=H_oW_o\,C_{out}\,C_{in}\,k^2,\qquad \text{ops}=2\cdot\text{MACs}$$
and equals $k^2$ matrix products of an $(H_oW_o\times C_{in})$ matrix with a $(C_{in}\times C_{out})$ matrix whose results are summed. Fully connected layers and the dense steps of a GCN are the case $k=1$.

### 2.3 Weight-stationary dataflow and reuse

In a weight-stationary $16\times16$ array each weight is loaded into a PE once per GEMM instruction and reused for every pixel of that instruction; each pixel is reused by the 16 columns
(output channels); partial sums stay inside the array until a column of 16 input channels is summed. Per GEMM the reuse factors are therefore:
weights $\le 128$ pixels, inputs $\le 16$ output channels, sums $16$ input channels (and $k^2\cdot N_{ct}$ more through accumulation in OBUF).

The **mapping utilisation** of a layer is the fraction of the array that is occupied:
$$u_{map}=\frac{C_{in}}{16\lceil C_{in}/16\rceil}\cdot\frac{C_{out}}{16\lceil C_{out}/16\rceil}$$
(conv1 with 3 input channels: $3/16=18.8\%$; a 7-class layer: $7/16=44\%$). It scales the compute roof: $P_{att}=\min(u_{map}P_{peak},\ OI\cdot BW)$.

### 2.4 Tiling and why traffic exceeds the minimum

The buffers are tiny (40 KiB), so a layer is processed in tiles and data are fetched again whenever a tile changes. For the baseline's buffers and ISA limits
(`software/gen_code_mem.py`, section 9 of the architecture report):

- an output tile has at most 128 pixels (accumulation), and the loaded input strip at most 256 pixel rows and $\lfloor 15/s\rfloor$ columns (4-bit row pitch);
- neighbouring strips overlap by $k-1$ columns/rows (**halo**), which are loaded twice;
- a weight tile is reloaded for every spatial tile (WBUF holds 255 rows, the weights of a layer are far larger);
- the input of a tile is reloaded for every output-channel tile when all input-channel tiles do not fit in IBUF (partial sums cannot leave OBUF);
- outputs leave as INT32 (4 B) because the ALU cannot requantise; a shortcut is added by preloading it as INT32.

### 2.5 GCN workload

A graph convolution layer (Kipf and Welling, 2017) is $H^{(l+1)}=\sigma(\hat A H^{(l)}W^{(l)})$ with $\hat A=D^{-1/2}(A+I)D^{-1/2}$. Cora has 2 708 nodes, 1 433 binary features, 7 classes,
10 556 directed edges (13 264 with self loops). With hidden size 16 the layers are dense GEMMs for $XW$ and sparse-times-dense products for $\hat A\,T$. The accelerator has no sparse
support, so $\hat A$ is processed as a dense 2 708 x 2 708 matrix. The roofline counts the **executed** MACs; the **useful** (non-zero) MACs are tracked separately because they are
what the application needs.

### 2.6 Related analytical frameworks and how this study relates

| Framework | What it does | Status here |
|---|---|---|
| **Roofline** (Williams et al., 2009) | upper bound from peak compute and bandwidth | **done** (this report) |
| **Eyexam** (Chen et al., Eyeriss project) | tightens the roofline step by step: workload parallelism, dataflow, array size and shape, storage capacity, bandwidth, temporal utilisation | **not done** (skipped by decision); a coarse performance ladder is given in section 8.3 |
| **Timeloop + Accelergy** (MIT/NVIDIA) | search over mappings, estimate performance, energy and area from a technology library | **not run**: not installable in this environment (section 10) |

*Why not simply Timeloop:* it needs the architecture and mapping description of this design (possible) and its toolchain, which has native dependencies (NTL, barvinok, isl, libconfig++).
The analysis here is a hand-built, validated equivalent of the *traffic* part of such a model for one fixed architecture.

---

## 3. Method

```mermaid
flowchart LR
  A["Layer list<br/>ResNet-50 (54), GCN-Cora (4)"] --> I["Ideal traffic<br/>each byte once, INT8"]
  A --> M["Baseline-mapped traffic<br/>tiling rules of the ISA/buffers"]
  H["Hardware parameters<br/>peak, bandwidth, u_map"] --> R["Roofline per layer"]
  I --> R
  M --> R
  S["Simulator counters<br/>AXI beats per master"] -. "35 runs: exact match" .-> M
  R --> O["Network bound, plots,<br/>sensitivity"]
```

1. **Layer lists.** ResNet-50 v1.5 for a 224 x 224 input (stride on the 3x3 convolution of each stage): conv1 7x7/2, 16 bottleneck blocks of three convolutions (1x1, 3x3, 1x1), 4 projection
   shortcuts, one 2048 -> 1000 fully connected layer; batch 1, BatchNorm folded into weights. GCN-Cora: 2 layers, hidden 16, 7 classes, four GEMMs.
2. **Ideal traffic** per layer: $B_{ideal}=H W C_{in}+k^2C_{in}C_{out}+H_oW_oC_{out}$ bytes (+ $H_oW_oC_{out}$ for a residual input), all INT8.
3. **Baseline-mapped traffic:** a greedy tiling that follows the rules of the working generator (section 2.4): strip width $W_{max}=\lfloor 15/s\rfloor$, output columns per strip
   $\lfloor (W_{max}-k)/s\rfloor+1$ (interior), output rows per tile limited by $h_ow_o\le128$ and $h_iw_i\le256$; per tile
   $B_{in}=16\,h_iw_i\,N_{ct}\,(1\ \text{or}\ N_{ot})$, $B_{wgt}=16\,k^2C_{in}N_{ot}$, $B_{out}=4\,h_ow_oC_{out}$, plus 16 B per instruction fetched. $N_{ct}=\lceil C_{in}/16\rceil$, $N_{ot}=\lceil C_{out}/16\rceil$.
4. **Roofline per layer** with $u_{map}$, then a network bound as the sum of per-layer minimum times.
5. **Measured traffic:** the memory model counts AXI beats per master in every simulation; the same counters give cycles per unit.

### 3.1 Hardware inputs and assumptions

| Input | Value | Source |
|---|---|---|
| Array / precision | 16 x 16, INT8 in, INT32 accumulate | RTL |
| Clock | **400 MHz** | assumption (no synthesis) |
| DRAM | **DDR3-1600 x64, 10 GB/s effective** (12.8 GB/s peak) | assumption |
| Peak compute | 204.8 GOPS | derived |
| One AXI master | 16 B/cycle = 6.4 GB/s | RTL + clock assumption |
| On-chip memory | 40 KiB, no global buffer | RTL |

The earlier placeholders of 500 GOPS and 20 GB/s are replaced by these derived values. They are parameters of the model (`--freq-mhz`, `--dram-gbps`); section 7.5 shows the sensitivity.

### 3.2 Modelling assumptions (flagged)

1. 3x3/stride-2 max-pool after conv1 is fused into the ALU pass (only 2x2 pooling was tested in the RTL); global average pooling is host work.
2. The shortcut of each block is added by preloading it as INT32 into OBUF.
3. Requantisation between layers is done by the host; its traffic is not counted.
4. Stride-2 layers load the full contiguous column span of a strip (no skipping loads).
5. Weights are not kept across spatial tiles; inputs stay resident only if all input-channel tiles fit in IBUF.
6. GCN uses dense GEMMs; about 49 000 non-zero features (approximate, used only for the useful-MAC count).
7. No DRAM efficiency effects (row misses, refresh), no host traffic.

---

## 4. Validation of the traffic model against the simulator

The model predicts load, store and instruction-fetch bytes of each regression program from its arguments. Comparison with the AXI beat counters of the memory model
([../roofline/validation.csv](../roofline/validation.csv)):

| Check | Result |
|---|---|
| Runs compared | 35 (1x1 GEMM with/without preload, ALU/ReLU, convolutions 1x1, 3x3, 5x5, 7x7, stride 1 and 2, 3- and 8-channel inputs, 2 channel tiles in and out, pooling) |
| Mismatches in load / store / fetch bytes | **0** |

*Significance:* the per-tile byte-counting rules are exactly those of the hardware. **Limit:** the tests are single-tile programs; the extension to whole layers (greedy strips, input residency rule, no weight reuse across tiles) is a modelling assumption that
a compiler for full layers must confirm.

---

## 5. Workloads

### 5.1 ResNet-50 (224 x 224, batch 1)

| Stage | Layers | GMAC | Ideal traffic (MB) |
|---|---|---|---|
| conv1 (7x7/2, 3->64) | 1 | 0.118 | 0.4 |
| conv2_x (56x56, 64/256 ch) | 10 | 0.668 | 10.2 |
| conv3_x (28x28, 128/512 ch) | 13 | 1.028 | 9.8 |
| conv4_x (14x14, 256/1024 ch) | 19 | 1.464 | 13.0 |
| conv5_x (7x7, 512/2048 ch) | 10 | 0.809 | 16.7 |
| fc (2048->1000) | 1 | 0.002 | 2.1 |
| **Total** | **54** | **4.089** | **52.2** (25.5 weights, 10.7 input, rest outputs and shortcuts) |

### 5.2 GCN-Cora (2 708 nodes, 1 433 features, hidden 16, 7 classes)

| GEMM (M x K x N) | Executed MACs | Non-zero MACs | Ideal traffic |
|---|---|---|---|
| $XW_1$: 2708 x 1433 x 16 | 62.1 M | 0.79 M | 3.9 MB |
| $\hat A H_1$: 2708 x 2708 x 16 | 117.3 M | 0.21 M | 7.4 MB |
| $H_1W_2$: 2708 x 16 x 7 | 0.30 M | 0.30 M | 0.06 MB |
| $\hat A H_2$: 2708 x 2708 x 7 | 51.3 M | 0.09 M | 7.4 MB |
| **Total** | **231 M** | **1.4 M (0.6 %)** | **18.8 MB** |

![gcn](figures/gcn_work_traffic.png)

---

## 6. Results: roofline of the workloads

![roofline](../roofline/roofline.png)

*Reading the plot:* each marker is the roofline bound of one layer (circle: ideal traffic, cross: baseline-mapped traffic). The black squares are measured test kernels (Bluesim); they lie far below the roof.
Moving from circle to cross shifts a layer to the left (lower intensity), and several layers cross the ridge point into the memory-bound region.

### 6.1 Network level (10 GB/s)

| | ResNet-50 | GCN-Cora (dense $\hat A$) |
|---|---|---|
| Executed work | 4.089 GMAC | 0.231 GMAC |
| Useful work | 4.089 GMAC | 0.0014 GMAC |
| DRAM traffic ideal / baseline-mapped | 52.2 / 347.4 MB (6.7x) | 18.8 / 22.1 MB (1.17x) |
| Operational intensity ideal / mapped | 157 / 23.5 ops/B | 24.6 / 21.0 ops/B |
| Memory-bound layers (mapped) | 23 of 54 | 1 of 4 |
| Roofline-bound time ideal / mapped | 45.1 / 52.6 ms | 2.92 / 2.92 ms |
| Effective GOPS ideal / mapped | 181 / 155 (76 % of peak) | 158 / 158 |
| **Useful** GOPS (non-zero work only) | 155 | **about 1** |

*Why 181 GOPS and not 204.8 even with ideal traffic:* the mapping utilisation (conv1 uses 3 of 16 rows; the 7-class layers use 7 of 16 columns). Minimum time at 100 % of peak: 8.18 GOP / 204.8 GOPS = 40 ms.

### 6.2 By ResNet-50 stage

| Stage | GMAC | Ideal MB | Mapped MB | Inflation | Memory-bound layers (mapped) |
|---|---|---|---|---|---|
| conv1 | 0.118 | 0.4 | 15.3 | **42x** | 0 (but only 18.8 % of the array is used) |
| conv2_x | 0.668 | 10.2 | 57.4 | 5.6x | 5 of 10 |
| conv3_x | 1.028 | 9.8 | 90.5 | 9.2x | 5 of 13 |
| conv4_x | 1.464 | 13.0 | 104.9 | 8.1x | 7 of 19 |
| conv5_x | 0.809 | 16.7 | 77.1 | 4.6x | 5 of 10 |
| fc | 0.002 | 2.1 | 2.3 | 1.1x | 1 of 1 (2 ops/B) |

![traffic by stage](figures/traffic_by_stage.png)

Composition of the 347 MB: input re-fetch 203 MB (ideal 10.7), weight reloads 69 MB (ideal 25.5), INT32 outputs 42 MB, INT32 shortcut preloads 22 MB, instruction fetch 11 MB, 1 362 spatial tiles.

### 6.3 Selected layers

| Layer | Shape | Tiles | Ideal MB | Mapped MB | Inflation | OI ideal | OI mapped | Mapped bound (GOPS) | Bound by |
|---|---|---|---|---|---|---|---|---|---|
| conv1 | 224x224, 3->64, 7x7/2 | 879 | 0.36 | 15.25 | 42.3 | 654 | 15.5 | 38.4 | compute at 18.8 % array use |
| conv2_1b | 56x56, 64->64, 3x3 | 30 | 0.44 | 3.05 | 7.0 | 528 | 75.7 | 204.8 | compute |
| conv2_1c | 56x56, 64->256, 1x1 | 27 | 1.82 | 10.17 | 5.6 | 56 | 10.1 | 101 | memory |
| conv3_1_down | 56x56, 256->512, 1x1/2 | 14 | 1.34 | 25.48 | **19.1** | 154 | 8.1 | 81 | memory |
| conv4_2b | 14x14, 256->256, 3x3 | 2 | 0.69 | 2.39 | 3.5 | 335 | 96.8 | 204.8 | compute |
| conv5_1b | 14x14, 512->512, 3x3/2 | 3 | 2.48 | 11.39 | 4.6 | 93 | 20.3 | 203 | memory (at the ridge) |
| conv5_2b | 7x7, 512->512, 3x3 | 1 | 2.41 | 3.44 | 1.4 | 96 | 67.1 | 204.8 | compute |
| fc | 2048->1000 | 1 | 2.05 | 2.33 | 1.1 | 2.0 | 1.8 | 17.6 | memory |

The largest inflation occurs in 1x1 projection layers with many channels (input re-fetched once per output-channel tile: 32 tiles for 512 outputs) and in conv1 (strips of at most 2 output columns, 3 of 16 rows used).

![layer intensity](figures/layer_intensity.png)

### 6.4 GCN-Cora

| GEMM | OI ideal | OI mapped | $u_{map}$ | Mapped bound (GOPS) |
|---|---|---|---|---|
| $XW_1$ | 31.5 | 26.6 | 99.5 % | 204 |
| $\hat A H_1$ | 31.6 | 27.1 | 99.6 % | 204 |
| $H_1W_2$ | 9.7 | 4.8 | 43.8 % | 48 (memory) |
| $\hat A H_2$ | 13.9 | 12.0 | 43.6 % | 89 |

The roofline calls the large GEMMs compute-bound, but 99.4 % of their MACs multiply zeros. On the **useful** work the throughput is about $2\cdot1.4\,\text{MMAC}/2.92\,\text{ms}\approx1$ GOPS:
for a sparse workload the roofline of a dense machine is a misleading yardstick; useful ops per second and per byte must be reported alongside.

### 6.5 Sensitivity

![sensitivity](figures/sensitivity.png)

| DRAM (GB/s) | ResNet-50 bound ideal / mapped (ms) | Mapped memory-bound layers | GCN mapped bound (ms) |
|---|---|---|---|
| 6.4 (one AXI master) | 45.2 / 67.1 | 38 | 3.45 |
| 10 | 45.1 / 52.6 | 23 | 2.92 |
| 12.8 (DDR3 peak) | 45.1 / 49.1 | 13 | 2.92 |

| Clock (MHz) | 200 | 300 | 400 | 500 | 600 | 800 |
|---|---|---|---|---|---|---|
| ResNet-50 bound, ideal traffic (ms) | 90.0 | 60.1 | 45.1 | 36.1 | 30.1 | 22.7 |
| ResNet-50 bound, mapped traffic (ms) | 91.7 | 64.9 | 52.6 | 46.7 | 43.6 | 40.0 |

*Significance:* with ideal traffic the bound scales almost as $1/f$ (45.1 ms at 400 MHz, 22.7 ms at 800 MHz); with the baseline's traffic the gains diminish above about 500 MHz because the
memory roof takes over. Both properties depend on the assumed DRAM, which must be replaced when a reference system is chosen.

---

## 7. Theoretical vs measured traffic and performance

### 7.1 Traffic

Section 4: the traffic model equals the measured AXI traffic bit-exactly for all 35 programs. The roofline of the test kernels uses the measured counters directly.

### 7.2 Performance of test kernels against the roofline

![measured vs bound](figures/measured_vs_bound.png)

| 3x3 conv 8x8x16 -> 16, ReLU (147 456 MACs) | Cycles | GOPS | % of the 204.8 GOPS bound |
|---|---|---|---|
| ideal memory | 5 581 | 21.1 | 10.3 % |
| 15-cycle latency | 8 791 | 13.4 | 6.6 % |
| 30-cycle latency (75 ns) | 12 001 | 9.8 | 4.8 % |
| 60-cycle latency | 18 421 | 6.4 | 3.1 % |

The kernel has $OI=39.7$ ops/B, above the ridge, so the roofline predicts "compute-bound, 204.8 GOPS". The simulator reaches 5-10 %.

### 7.3 Bandwidth actually drawn by the baseline

![effective bandwidth](figures/effective_bandwidth.png)

| Path | Measured | In GB/s at 400 MHz |
|---|---|---|
| LOAD, ideal memory | 6.2 cycles per 16-byte beat (median of 35 runs) | **1.0** |
| LOAD, 15 / 30 / 60-cycle latency | 22 / 37 / 68 cycles per beat | 0.30 / 0.17 / 0.09 |
| STORE | 2.0 cycles per beat | 3.2 |
| Assumed in the roofline | - | 10 |

The AXI4 fabric allows one outstanding read per master and the load unit issues one read burst per 16-byte row, so every row waits for a full round trip. The DRAM bandwidth of the roofline is therefore
**not reachable** by the baseline; its effective memory roof for loads is about 1 GB/s with ideal memory.

### 7.4 What this implies for ResNet-50 (extrapolation, not a measurement)

Loads alone: 294 MB = 18.4 M beats.

| Load speed | Cycles | Time at 400 MHz |
|---|---|---|
| 6.25 cycles/beat (ideal memory) | 115 M | **0.29 s** |
| 36.9 cycles/beat (30-cycle latency) | 678 M | **1.7 s** |

against a roofline bound of 53 ms. This extrapolates the per-beat figure measured on small programs to whole layers and ignores GEMM and STORE time (the units do not overlap in the programs written so far).

### 7.5 Performance ladder for ResNet-50 (indicative)

| Level | Constraint added | Bound (GOPS) | Basis |
|---|---|---|---|
| 1 | peak compute | 204.8 | RTL, assumed clock |
| 2 | + mapping utilisation, ideal traffic at 10 GB/s | 181 | model |
| 3 | + baseline tiling traffic at 10 GB/s | 155 | model, validated rules |
| 4 | + measured LOAD speed with ideal memory (loads only) | <= 28 | extrapolation (8.18 GOP / 0.29 s) |
| 5 | + 30-cycle memory latency (loads only) | <= 4.8 | extrapolation (8.18 GOP / 1.7 s) |
| measured | small test kernel, 3x3 conv, ideal / 30-cycle memory | 21.1 / 9.8 | simulation |

This is a coarse first version of the stepwise "loss analysis" (Eyexam style); a complete one would also include the GEMM fixed cost and rate and the lack of overlap.

---

## 8. Discussion

1. **The workloads are not intrinsically memory-bound on this array.** With ideal traffic only the fully connected layer (2 ops/B) is below the ridge point; the memory-bound layers of ResNet-50
   in the baseline are caused by re-fetching and INT32 traffic, i.e. by the mapping and the missing on-chip requantisation.
2. **Largest traffic levers** (from the breakdown): input reuse across output-channel tiles (203 MB of 347 MB), weight reuse across spatial tiles (69 MB), INT8 outputs and shortcuts (64 MB), strips/halo for strided layers (conv1: 42x).
3. **Largest performance levers** are not in the roofline at all: LOAD throughput (about 1 GB/s with ideal memory), GEMM fixed cost and rate, no overlap of load and compute.
4. **GCN needs sparse support** (or a different metric): 99.4 % of the dense work is zero multiplication; the dense roofline says 158 GOPS while the useful rate is about 1 GOPS.
5. **Clock scaling** helps only while the design stays compute-bound (section 6.5).

Architecture changes in later steps should be compared on the same three axes: traffic (this model), roofline position (this model) and measured cycles (simulator).

---

## 9. Limitations

- 400 MHz and DDR3-1600 are assumptions; there is no synthesis result for frequency, area or power.
- Whole-layer traffic is a model validated on single-tile programs; real layers need a compiler (not yet written).
- Latency, overlap and GEMM efficiency are not in the roofline; section 7.5 only estimates them for loads.
- The modelling assumptions in section 3.2 can shift the mapped traffic (for example weight reuse across tiles would reduce it).
- Energy and area are not covered (no Accelergy run).

## 10. Status of the Step 3 items

| Item | Status |
|---|---|
| Hardware specifications (peak, bandwidth, precision) | done (section 3.1) |
| Operational intensity of each workload | done (sections 5-6) |
| Theoretical vs measured traffic | done (sections 4, 7) |
| Roofline model and plots | done |
| Eyexam-style loss analysis | **skipped by decision**; coarse ladder in 7.5; GEMM efficiency analysis (66 fixed cycles, about 3 cycles per pixel) is documented in the architecture report |
| Timeloop and Accelergy | **not run**: no root access/container; missing NTL, barvinok, isl, libconfig++, ncurses headers. The architecture description (16 x 16 weight stationary, 40 KiB, 128-bit DRAM) and the layer lists are available to run it elsewhere |
| Reference architecture and real specifications | open (frequency from synthesis, chosen DRAM) |

## 11. Reproduce

```bash
python3 software/roofline_model.py                 # docs/roofline/*.csv, validation.csv, roofline.png, traffic_inflation.png
python3 software/report_figures.py                 # docs/report/figures/*.png
python3 software/roofline_model.py --freq-mhz 500 --dram-gbps 20 --out /tmp/rf   # other assumptions
```

Data: [../roofline/resnet50_layers.csv](../roofline/resnet50_layers.csv), [../roofline/gcn_cora_layers.csv](../roofline/gcn_cora_layers.csv), [../roofline/summary.csv](../roofline/summary.csv),
measured inputs in [../roofline/data/](../roofline/data/).

## 12. References

1. S. Williams, A. Waterman, D. Patterson, "Roofline: an insightful visual performance model for multicore architectures", Communications of the ACM 52(4), 2009.
2. Y.-H. Chen, T.-J. Yang, J. Emer, V. Sze, "Eyexam: a systematic methodology for analyzing performance of DNN accelerators" (Eyeriss project), arXiv 2019; Y.-H. Chen et al., "Eyeriss: an energy-efficient reconfigurable accelerator for deep convolutional neural networks", IEEE JSSC 2017.
3. A. Parashar et al., "Timeloop: a systematic approach to DNN accelerator evaluation", ISPASS 2019; Y. N. Wu, J. Emer, V. Sze, "Accelergy: an architecture-level energy estimation methodology for accelerator designs", ICCAD 2019.
4. T. Moreau et al., "A hardware-software blueprint for flexible deep learning specialization" (VTA), IEEE Micro 2019.
5. K. He et al., "Deep residual learning for image recognition", CVPR 2016.
6. T. Kipf, M. Welling, "Semi-supervised classification with graph convolutional networks", ICLR 2017.
