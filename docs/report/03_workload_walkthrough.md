# Workload walk-throughs on the baseline accelerator: one CNN layer and one GCN layer

Two small workloads that were **simulated and verified** (bit-exact against a Python golden model) on the baseline RTL in Bluesim are followed from the
instruction stream down to the data movement in the PE array. Both are scaled-down versions of the real workloads
(ResNet-50 convolutions and GCN-Cora); the mechanisms are identical, only the number of tiles changes.

Related reports: [02_baseline_architecture.md](02_baseline_architecture.md) (hardware), [01_roofline_analysis.md](01_roofline_analysis.md) (limits).
All cycle numbers are RTL cycles with ideal memory; time uses the assumed 400 MHz (1 cycle = 2.5 ns).

---

## 1. How a program runs (common to both examples)

```mermaid
sequenceDiagram
  participant CPU as CPU (testbench)
  participant F as Fetch + decode
  participant R as Dependency resolver
  participant U as LOAD / GEMM / ALU / STORE
  participant M as DRAM (memory model)
  CPU->>F: write config word (start PC, number of instructions)
  F->>M: burst read of the instructions (credit-based)
  F->>R: decoded instruction + 4 dependency flags, one queue per opcode
  R->>U: release the instruction when its pop tokens are available
  U->>M: LOAD reads / STORE writes over AXI
  U->>R: completion: push tokens to the neighbouring units
  CPU->>M: poll the last output beat; compare output region with expected region
```

The units execute their own instruction streams in order; **tokens** order them against each other (LOAD -> GEMM -> ALU -> STORE, and back to free buffers).
Data between the units never moves through registers, only through the on-chip buffers (IBUF, WBUF, OBUF).

---

## 2. Example A: a 3x3 convolution layer (CNN)

### 2.1 Problem

Layer: 3x3 convolution, stride 1, zero padding 1, ReLU. Input 4 x 4 pixels x 16 channels (INT8, random in -8..7), weights 3 x 3 x 16 x 16 (INT8, random in -4..3),
output 4 x 4 x 16 (INT32). Command: `make soc_run SOC_ARGS="--test conv3x3 --size 4"`. Result: **PASS**, 36 864 MACs.

$$out[y][x][c]=\max\Big(0,\ \sum_{r=0}^{2}\sum_{s=0}^{2}\sum_{k=0}^{15} in[y+r-1][x+s-1][k]\cdot w[r][s][k][c]\Big)$$

*Why this example:* it uses every instruction type (LOAD, GEMM, ALU, STORE), padding, accumulation across kernel offsets and the dependency tokens.

### 2.2 Mapping onto the array

| Concept | Mapping |
|---|---|
| Input channel k (0..15) | array **row** k; IBUF bank k |
| Output channel c (0..15) | array **column** c; WBUF/OBUF bank c |
| Pixel (y, x) | one IBUF index p = 4y + x (16 channels = one 16-byte beat) |
| Kernel offset (r, s) | one **GEMM instruction** (9 in total); its weights are a 16 x 16 matrix w[r][s][k][c] |
| Sum over offsets | accumulation in OBUF through `preload_output` |

DRAM layout (from the generator): program at 0x0080_0000, input 0x0081_0000 (16 rows of 16 B, row p = pixel p), weights 0x0082_0000 (144 rows of 16 B: row 16 t + k = input channel k of
kernel offset t, bytes = 16 output channels), output 0x0083_0000, expected result 0x0084_0000.

### 2.3 The program (13 instructions, decoded with `software/decode_program.py`)

| # | Unit | Flags | Parameters | What it does |
|---|---|---|---|---|
| 0 | LOAD | - | dram 0x810000, sram IBUF 0x1000000, x=1 y=16 z=16, strides 16/16, 8-bit | copy 16 pixels (16 channels each) into IBUF indices 0..15 |
| 1 | LOAD | push_next | dram 0x820000, sram WBUF 0x2000000, x=1 y=144 z=16 | copy all 144 weight rows into WBUF indices 0..143; then give the token to GEMM |
| 2 | GEMM | pop_prev | in=-5, wgt=0, 4x4 pixels, rows=16 cols=16, stride_h=4 stride_w=1, pad_left=1 pad_top=1, preload=0 | kernel offset (0,0); first GEMM: accumulators start at 0 |
| 3 | GEMM | - | in=-4, wgt=16, pad_top=1, preload=1 | offset (0,1) |
| 4 | GEMM | - | in=-3, wgt=32, pad_right=1, pad_top=1, preload=1 | offset (0,2) |
| 5 | GEMM | - | in=-1, wgt=48, pad_left=1, preload=1 | offset (1,0) |
| 6 | GEMM | - | in=0, wgt=64, no padding, preload=1 | offset (1,1) |
| 7 | GEMM | - | in=1, wgt=80, pad_right=1, preload=1 | offset (1,2) |
| 8 | GEMM | - | in=3, wgt=96, pad_left=1, pad_bottom=1, preload=1 | offset (2,0) |
| 9 | GEMM | - | in=4, wgt=112, pad_bottom=1, preload=1 | offset (2,1) |
| 10 | GEMM | push_next | in=5, wgt=128, pad_right=1, pad_bottom=1, preload=1 | offset (2,2); then give the token to ALU |
| 11 | ALU | pop_prev, push_next | op=max, immediate 0, 1 x 16 window 1 x 1, 16 lanes | ReLU in place on the 16 pixels in OBUF1 |
| 12 | STORE | pop_prev | dram 0x830000, sram OBUF1 0x3000000, y=16 pixels, z=16 words of 32 bit | write 16 pixels x 64 B = 1024 B (64 beats) |

Input addresses of the GEMMs are the 15-bit index of the first source pixel: for offset (r, s) it is (r-1) x 4 + (s-1), so -5, -4, -3, -1, 0, 1, 3, 4, 5 (the negative ones wrap).
The pad counts say how many output rows/columns at each border read zeros instead of memory for that offset (for offset (0,0): the first output row and the first output column).

**Token flow.** Instruction 1 pushes load->gemm; instruction 2 pops it (the GEMM cannot start before weights and pixels are in the buffers). Instruction 10 pushes gemm->alu;
instruction 11 pops it, then pushes alu->store; instruction 12 pops it. The middle GEMMs carry no flags: they run back to back in the same unit.

### 2.4 Execution timeline (measured in the RTL)

![cnn timeline](figures/cnn_timeline.png)

| Instruction | Start | Done | Cycles | Remark |
|---|---|---|---|---|
| LOAD 0 (pixels) | 0 | 132 | 132 | 16 AXI bursts of one beat, partly overlapped with the instruction fetch |
| LOAD 1 (weights) | 133 | 1003 | 870 | 144 rows x 6.0 cycles per row |
| GEMM 1 | 1004 | 1100 | 96 | no preload |
| GEMM 2..9 | 1101 .. | .. 2244 | 142 each | with preload (old sums are read from OBUF) |
| ALU | 2245 | 2264 | 19 | ReLU |
| STORE | 2265 | 2394 | 129 | 64 beats |
| **Total** | | | **2394** | LOAD 1002 (42 %), GEMM 1232 (51 %), ALU 19, STORE 129; no overlap |

Observations: the LOAD of the weights alone takes as long as 7 GEMMs; the GEMM unit and the load unit never work at the same time (GEMM 1 waits for the LOAD token, STORE waits for the ALU token, and
the program has no second buffer to load into while computing); the array is busy computing in only 36 864 MACs / (256 x 2394 cycles) = **6.0 %** of its peak.

### 2.5 What happens inside LOAD 0 (pixels)

The load unit issues 16 read bursts, one per pixel (z = 16 bytes = 1 beat). Each returned 128-bit beat is split into 16 bytes; byte j is written to IBUF bank j, index p.

```
DRAM row p (16 bytes)  = [ch0 ch1 ... ch15]
IBUF index p:   bank0 <- ch0,  bank1 <- ch1, ... bank15 <- ch15
```

Bank j feeds array row j, so one IBUF read at index p delivers the 16 channels of pixel p to the 16 rows at once. WBUF is filled the same way: row k of a weight tile goes to
WBUF index k, byte c goes to bank c (output channel c).

### 2.6 What happens inside GEMM 1 (offset (0,0))

1. **Weight load** (about 21 cycles from dispatch): the control reads WBUF indices 0..15 (one bank per column); each weight is passed down its column and is kept by PE (k, c) = w[0][0][k][c]
   for the whole instruction (weight stationary).
2. **Address generation:** for the 16 output pixels (y, x) the control produces IBUF index 4y + x - 5 (stride_w = 1 along a row, stride_h = 4 per row). Output row 0 and output column 0 are marked
   `pad_zero`, so the 16 rows receive zeros there instead of data. Output (1, 1) reads index 0 = input pixel (0, 0).
3. **Accumulator:** `preload_output = 0`: a zero is injected into the top of every column for each pixel.
4. **Streaming:** each pixel's 16 channels enter the 16 array rows (row k gets channel k) and are forwarded east, one PE per hop.
5. **Results:** the INT32 sum of column c for pixel p leaves at the bottom of the column and is written to OBUF1 index p, bank c.

### 2.7 Data flow between PEs (worked numbers)

Output pixel (1, 1), channel 0, GEMM 1 reads input pixel (0, 0). The sum travels down column 0 of the array; each PE row k adds `in[k] x w[k]`:

| Row k | 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 | 13 | 14 | 15 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| input channel `in[k]` | -4 | -6 | 0 | -5 | 7 | 6 | 7 | 4 | -2 | -5 | 7 | -8 | 4 | 5 | -8 | 6 |
| stationary weight `w[k][0]` | -2 | -4 | 3 | 2 | -3 | -2 | -4 | 2 | -2 | -2 | -4 | 2 | 2 | 3 | -3 | 2 |
| product | 8 | 24 | 0 | -10 | -21 | -12 | -28 | 8 | 4 | 10 | -28 | -16 | 8 | 15 | 24 | 12 |
| partial sum leaving the PE | 8 | 32 | 32 | 22 | 1 | -11 | -39 | -31 | -27 | -17 | -45 | -61 | -53 | -38 | -14 | **-2** |

The same pixel is at the same time multiplied in columns 1..15 with the other 15 weight columns (the pixel moves east two cycles per PE), and the next pixel follows one cycle behind in the
same pipeline. This is the weight-stationary dataflow: weights do not move, pixels move east, sums move south (see `array_dataflow.png` in the architecture report).

**Wavefront (measured).** The first MAC of PE (i, j) happens at t0 + i + 2j: one cycle per row down, two cycles per column across.

![wavefront](figures/cnn_wavefront.png)

Left: first-MAC time of every PE. Right: which PEs fire at four instants and which pixel (number) they process; the diagonal bands are pixels travelling through the array. Pixels 0-7 enter back to back, then
the generator pauses (the lower rows' FIFOs are full), then pixels 8-15 follow:

![pixel rate](figures/gemm_pixel_rate.png)

This is the source of the "about 3 cycles per pixel" of the baseline GEMM (section 7 of the architecture report). The fixed cost of one GEMM instruction is the 21 cycles for the weight load plus the
45 cycles (15 + 2 x 15) the wave needs to cross the array: **66 cycles**, independent of the number of pixels.

### 2.8 Accumulation, ReLU and STORE

GEMMs 2..9 repeat the process for the other 8 kernel offsets with `preload_output = 1`: instead of a zero, the control reads the old sum for pixel p from OBUF1 (second port) and injects it at the top
of the column, so the array adds the new offset on top. For output pixel (1, 1), kernel offsets read input pixels (0,0), (0,1), ..., (2,2):

| Channel | Partial result of GEMM 1 .. 9 | Running sum in OBUF1 after GEMM 9 | After ReLU |
|---|---|---|---|
| 3 | -23, 41, 7, -1, 49, 18, 20, 63, -12 | **162** | 162 |
| 0 | -2, -7, -49, -24, -10, 44, -69, 17, 77 | -23 | 0 |

The ALU then computes max(0, x) for the 16 pixels x 16 channels in place (16 lanes at once, 19 cycles). STORE reads OBUF1 (4 words per beat) and writes 64 beats to 0x0083_0000.
The testbench compares all 256 words with the expected region computed by the Python model (0 mismatches). The golden model was cross-checked independently from the memory image.

### 2.9 Summary of example A

| Quantity | Value |
|---|---|
| Instructions | 13 (2 LOAD, 9 GEMM, 1 ALU, 1 STORE) |
| MACs | 36 864 (4 x 4 x 16 x 16 x 9) |
| Total cycles | about 2.4 k (6 us at 400 MHz) |
| Array utilisation over the run | 6.0 % (GEMM busy phase: 11.7 %) |
| DRAM traffic | loads 2 560 B (16 B x 16 pixels + 144 weight rows), stores 1 024 B, instructions 208 B |
| Operational intensity | 36 864 x 2 / 3 584 B = 20.6 ops/B |

---

## 3. Example B: one GCN layer on a small graph

### 3.1 Background

A graph convolution layer (Kipf and Welling) computes
$$H^{(1)}=\sigma\big(\hat A\,X\,W\big),\qquad \hat A = D^{-1/2}(A+I)D^{-1/2}$$
for node features $X$ (nodes x features), adjacency $A$ and weight $W$. Computing $T=XW$ first (a dense matrix product) and then aggregating $\hat A\,T$ keeps the intermediate small when the
feature count is larger than the hidden size (Cora: 1433 features, 16 hidden units). The accelerator has no sparse support, so both steps run as dense GEMMs.

*Why two runs:* after $T=XW$ the 32-bit results must be converted to INT8 before they can be used as weights of the next GEMM. The ALU has no right shift, so this **requantisation is done by
the host** (here: saturate to -128..127, an identity because all values are small). The second GEMM is therefore a second program.

*Mini-Cora example* (`make soc_run SOC_ARGS="--test gcn --stage 1"` and `--stage 2`): 16 nodes, 16 binary input features, 16 hidden units, a random undirected graph with self loops,
sum aggregation (unnormalised, so that the integer arithmetic is exact). Both stages: **PASS**.

### 3.2 Data and mapping

| | Shape | Content (seed 1) |
|---|---|---|
| A (with self loops) | 16 x 16 | 56 non-zeros (21.9 %); node degrees 1..6 including the self loop; row 0 has neighbours {0, 1, 9, 10, 14} |
| X | 16 x 16 | binary, 88 non-zeros (34 %) |
| W | 16 x 16 | INT8 in -4..3 |
| T = X W | 16 x 16 | INT32 in -14..12; T_q = saturate to INT8 (identical) |
| O = ReLU(A T_q) | 16 x 16 | INT32 |

A matrix product $C = M \cdot B$ maps like a 1 x 1 convolution: each **pixel** is one row of $M$ (here one node), the 16 **array rows** carry the 16 values of that row of $M$ (the "input channels"),
the stationary **weights** are $B$ and the 16 **columns** are the columns of $B$.

| Run | Input pixels (rows of ...) | Array rows k | Stationary weights | Array columns c | Output |
|---|---|---|---|---|---|
| 1: T = X W | X (node i) | feature k | W[k][c] | hidden unit c | T[i][c] |
| 2: O = A T_q | A (node i) | neighbour j | T_q[j][c] | hidden unit c | O[i][c] |

In run 2 the adjacency row of a node is the "pixel": it is a dense 16-vector with mostly zeros, and the array multiplies all 16 entries regardless.

### 3.3 The two programs (5 instructions each)

| # | Unit | Flags | Run 1 (T = X W) | Run 2 (O = ReLU(A T_q)) |
|---|---|---|---|---|
| 0 | LOAD | - | X rows (16 x 16 B) -> IBUF | A rows (16 x 16 B) -> IBUF |
| 1 | LOAD | push_next | W (16 rows) -> WBUF | T_q (16 rows) -> WBUF |
| 2 | GEMM | pop_prev, push_next | 1 x 16 pixels, rows=16, cols=16, preload 0 | same shape |
| 3 | ALU | pop_prev, push_next | add, no immediate (copy, keeps INT32) | **max with immediate 0 (ReLU)** |
| 4 | STORE | pop_prev | 16 x 64 B to DRAM | 16 x 64 B to DRAM |

The structure is the 1 x 1-convolution recipe of the regression suite; only the data differ. The GEMM has `ofmap_height = 1` and `ofmap_width = 16` (16 nodes), `stride_h = stride_w = 1`, no padding.

### 3.4 Execution (measured)

![gcn timeline](figures/gcn_timeline.png)

| Instruction | Cycles | Remark |
|---|---|---|
| LOAD X (or A) | 102 | 16 rows x 6.4 cycles |
| LOAD W (or T_q) | 102 | 16 rows |
| GEMM | 110 | 66 fixed + 16 pixels at about 2.7 cycles |
| ALU | 19 | |
| STORE | 129 | 64 beats |
| **Total** | **466** (about 1.2 us) | identical for both runs: the timing does not depend on the data |

### 3.5 Worked example: node 0

**Run 1.** Node 0 has features {0, 3, 4, 5, 7, 8, 11, 12, 14, 15} equal to 1. Hidden unit 3 therefore sums the weights W[k][3] of these features:
-2 + 2 + 1 - 4 + 1 + 0 + 2 + 1 - 3 + 3 = **1** = T[0][3]. In the array: pixel 0 (X row 0) enters row k with value X[0][k]; the zeros contribute nothing but still occupy their PE and cycle.

**Run 2.** Node 0 has neighbours {0, 1, 9, 10, 14}. For hidden unit 3 the stored values are T_q[j][3] = {1, 4, 5, 3, 0}; sum = **13** = O[0][3] (ReLU keeps it).
For hidden unit 0 the neighbour values are {-8, -1, -2, -3, -3}; sum = -17, ReLU gives **0**. The array computes the full dot product over all 16 nodes; the 11 non-neighbours multiply by 0.

### 3.6 Utilisation and the cost of density

| Quantity | Run 1 | Run 2 |
|---|---|---|
| MACs issued | 4 096 | 4 096 |
| Non-zero (useful) MACs | 88 x 16 = 1 408 (34 %) | 56 x 16 = 896 (21.9 %) |
| Array utilisation over the run | 4 096 / (256 x 484) = 6.6 % | same |

On the real Cora graph (2 708 nodes, 13 264 edges including self loops, about 49 000 non-zero features) the useful fraction drops to **0.6 %**: the dense `A` has 7.3 million entries for 13 264 edges.
The same structure scales as follows: $X W$ becomes 22 node tiles (128 pixels each) x 90 feature tiles (16 channels) = 1 980 accumulating GEMMs of one tile each; $A T$ needs 22 x 170 tiles.
The roofline report quantifies the resulting traffic and work.

### 3.7 Summary of example B

| Quantity | Value |
|---|---|
| Instructions | 5 per run, 2 runs, host step between them (requantisation) |
| MACs | 2 x 4 096 |
| Cycles | 2 x 466 (data independent) |
| Verified | both runs PASS (256 output words each) |
| Limitation shown | dense execution of a sparse problem; requantisation outside the accelerator |

---

## 4. What the two examples show about the baseline

| Observation | Where | Consequence for the dissertation |
|---|---|---|
| LOAD takes 6 cycles per 16-byte beat even with ideal memory | 2.4, 3.4 | memory bandwidth drawn is about 1 GB/s, far below the assumed 10 GB/s |
| GEMM costs 66 fixed cycles per instruction and about 3 cycles per pixel | 2.6, 2.7 | small tiles (3x3 kernel = 9 GEMMs) are dominated by the fixed cost |
| Units do not overlap | 2.4 | no latency hiding; double buffering would need a software and buffer-space change |
| Accumulation needs `preload_output`, which is slower (about 6 cycles/pixel) | 2.4 | multi-offset convolutions are slower than single GEMMs |
| Requantisation and sparse aggregation are not supported on chip | 3.1, 3.6 | host work and 99 % wasted MACs for GCN |

## 5. Reproduce

```bash
export PATH=/opt/tools/bsc/bsc-2021.12.1-ubuntu-20.04/bin:$PATH
make soc_run SOC_ARGS="--test conv3x3 --size 4"               # example A
make soc_run SOC_ARGS="--test gcn --stage 1"                  # example B, run 1
make soc_run SOC_ARGS="--test gcn --stage 2"                  # example B, run 2
python3 software/gen_code_mem.py --test conv3x3 --size 4 --out /tmp/p/cnn.mem && python3 software/decode_program.py /tmp/p/cnn.mem   # listing
python3 software/perf_report.py --label cnn                   # cycles per unit, utilisation
```

Per-instruction timelines and the per-PE firing times were obtained with a temporary instrumentation of the RTL (`docs/report/data/trace_instrumentation.patch`, applied to a scratch copy) and reduced with
`software/trace_extract.py`; the figures are produced by `software/report_figures.py`.
