# Baseline architecture and what was changed to make it work

This document separates three things, so that every later architecture change can be compared against a clearly
defined baseline:

1. **What the original SHAKTIMAAN repo already defined** (the baseline architecture and its parameters).
2. **What was changed in the original code** to make it compile, simulate and produce correct results, and why.
3. **What was added** because the original repo did not provide it (testbench, test programs, tooling, documentation).

Checkpoints (git tags): `v1-original` -> `v2-rtl-generation` -> `v3-soc-sim` -> `v4-isa-verified`.
Details of every edit are in [CHANGES.md](CHANGES.md); build and run commands are in [../README_V2.md](../README_V2.md).

---

## 1. Baseline architecture (taken unchanged from the original repo)

`src/commons/systolic.defines` and `src/commons/isa.bsv` are **not modified** in this repo. All values below are the original ones.

| Item | Baseline value | Where defined |
|---|---|---|
| PE array | 16 x 16 = 256 PEs (rows = input channels, columns = output channels) | `NUMROWS`, `NUMCOLS` |
| Dataflow | Weight stationary: weights stay in the PEs, inputs flow west to east, partial sums flow north to south | `src/compute_module/` |
| MAC | signed INT8 x INT8, 32-bit accumulate, 1 MAC per PE per cycle | `INWIDTH` 8, `OUTWIDTH` 32 |
| Peak compute | 256 MAC/cycle = 512 ops/cycle | derived |
| On-chip buffers | IBUF 16 banks x 256 x 8 b = 4 KiB; WBUF 4 KiB; OBUF1 and OBUF2 16 banks x 256 x 32 b = 16 KiB each; total 40 KiB | `IBUF/WBUF/OBUF_ENTRIES`, `*_BANKS` |
| Global buffer, NoC | none (point-to-point systolic links only) | - |
| Off-chip interface | AXI4, 128-bit data, 32-bit address; three masters (fetch, load, store) and one config slave; 16 B/cycle peak per master | `AXI_DATAWIDTH`, `DRAM_ADDR_WIDTH` |
| Instruction word | 128 bits: 4-bit opcode (8 LOAD, 9 STORE, 10 GEMM, 11 ALU), 4 dependency flags, 120 parameter bits | `isa.bsv` |
| Operations | LOAD/STORE (3-D strided copies DRAM <-> SRAM), GEMM (conv or dense, kernel-offset addressing, padding, stride, accumulate with `preload_output`), ALU (max, min, add, left shift; immediate; window reduction) | `isa.bsv` |
| Control | fetch/decode, dependency-token queues between load, GEMM, ALU and store (VTA style), queue depths 8/8/8/4 | `FETCH_QUEUE_SIZE`, ... |
| Memory map | memory slave `0x00800000-0x008FFFFF`, accelerator config register `0x00900000` (start PC in bits 31:0, instruction count in bits 47:32) | `systolic.defines` |
| Field widths (ISA limits) | sizes and strides 8 bit, buffer addresses 15 bit, `stride_h`/`stride_w`/pad 4 bit | `DIM_WIDTH1..3` |

### 1.1 Block diagram of the baseline (as implemented in the RTL)

```mermaid
flowchart TB
  subgraph SOC["SoC around the accelerator (simulation testbench, src/Soc.bsv)"]
    CPU["CPU master<br/>writes start PC and instruction count<br/>to 0x00900000, then polls the result"]
    XBAR["AXI4 crossbar<br/>128-bit data, 32-bit address<br/>4 masters x 2 slaves"]
    MEM["Memory slave<br/>0x00800000 - 0x008FFFFF<br/>ideal BRAM model, 1 MB"]
  end

  subgraph ACC["SHAKTIMAAN accelerator (mkshaktimaan)"]
    FD["Fetch and decode<br/>128-bit instructions<br/>credit-based fetch"]
    DEP["Dependency resolver<br/>load / GEMM / ALU / store queues<br/>plus dependency-token queues"]
    LD["Load unit<br/>DRAM to SRAM, 3-D strided"]
    CTRL["Compute control<br/>address generation, padding,<br/>weight load, accumulate"]
    ARR["16 x 16 PE array<br/>weight stationary<br/>INT8 x INT8 to INT32, 256 MAC/cycle"]
    ALU["Tensor ALU, 16 lanes<br/>max, min, add, shift-left<br/>ReLU and pooling"]
    ST["Store unit<br/>SRAM to DRAM, 3-D strided"]
    subgraph BUF["On-chip buffers, 40 KiB, 16 banks each, 256 entries per bank"]
      IBUF["IBUF 4 KiB<br/>INT8 activations"]
      WBUF["WBUF 4 KiB<br/>INT8 weights"]
      OBUF["OBUF1 + OBUF2, 16 KiB each<br/>INT32 partial sums and results"]
    end
  end

  CPU --> XBAR
  XBAR <--> MEM
  XBAR -- "config write, slave port" --> FD
  FD -- "fetch master, 128-bit" --> XBAR
  LD -- "load master, 128-bit" --> XBAR
  ST -- "store master, 128-bit" --> XBAR

  FD --> DEP
  DEP --> LD
  DEP --> CTRL
  DEP --> ALU
  DEP --> ST
  LD --> IBUF
  LD --> WBUF
  LD --> OBUF
  IBUF -- "inputs, west to east" --> ARR
  WBUF -- "weights, loaded per GEMM" --> ARR
  CTRL -. "controls" .-> ARR
  ARR -- "partial sums, north to south" --> OBUF
  OBUF -- "old partial sums when preload_output" --> ARR
  OBUF <--> ALU
  OBUF --> ST
```

PE array detail (one tile, weights stay in the PEs):

```mermaid
flowchart LR
  IN["input row r<br/>from IBUF"] --> PE00["PE r,0"] --> PE01["PE r,1"] --> PE0N["... PE r,15"]
  W["weight w[k][c]<br/>from WBUF, loaded once per GEMM"] -.-> PE00
  ACCIN["partial sum from PE r-1,c<br/>(zero or old OBUF value at the top)"] --> PE00
  PE00 --> ACCOUT["partial sum to PE r+1,c<br/>(result to OBUF at the bottom)"]
```

Each PE does `acc_out = acc_in + weight x input`, keeps its weight, passes the input east and the sum south. Each link
is a 2-entry FIFO.

The repo's own drawings are [files/systolic_block.png](../files/systolic_block.png) and
[docs/source/images/microarchitecture.png](source/images/microarchitecture.png). The RTL differs from the drawings in these points:

- The drawings show a **compressor and decompressor** next to the buffers; there is none in `src/`.
- The detailed drawing shows an **im2col module in the load unit** and a **micro-op generator** in the compute unit. In the RTL the load unit
  only copies data; padding and kernel-offset addressing are done by the compute control, and the GEMM instruction has no micro-op fields.
- The detailed drawing shows a 3-bit opcode; the RTL uses a 4-bit opcode.

### 1.2 Assumptions that are not in the repo (chosen for the roofline)

The repo has no synthesis result and no DRAM model. These values were chosen by the project and must be replaced by measured or
documented values when available.

| Assumption | Value | Basis |
|---|---|---|
| Clock frequency | **400 MHz** | Chosen target. Not verified; no synthesis or timing result exists. |
| DRAM | **DDR3-1600 x64: 12.8 GB/s peak, about 10 GB/s effective** | Chosen reference; effective is about 75-80 % of peak. |

Derived values at these assumptions (peak compute and bus widths come from section 1):

| Quantity | Value |
|---|---|
| Peak compute | 512 ops/cycle x 0.4 GHz = **204.8 GOPS** (INT8) |
| AXI bandwidth per master (128-bit) | 16 B/cycle x 0.4 GHz = **6.4 GB/s** |
| Load + store masters, both saturated | 12.8 GB/s (equals the DDR3 peak; they share one DRAM channel) |
| Roofline memory slope | **10 GB/s** effective (12.8 GB/s as an upper bound) |
| Ridge point | 204.8 GOPS / 10 GB/s = **20.5 ops/byte** (16 ops/byte at 12.8 GB/s; 32 ops/byte if limited to one AXI master at 6.4 GB/s) |
| Example (derived from the instructions, not measured) | A 1x1 GEMM tile moves 16 B in and 64 B out per pixel for 512 ops = 6.4 ops/B, so it is memory-bound at 64 GOPS (31 % of peak) at 10 GB/s |

The simulation counts cycles at the RTL level, so cycle results convert to time at 400 MHz (1 cycle = 2.5 ns).

---

## 2. Changes made to the original code, and why

Everything below was necessary: without it the design either did not compile with a usable compiler, did not simulate,
or produced wrong results / hung. None of it changes the architectural parameters in section 1.

### 2.1 Toolchain (v2)

| Change | Why |
|---|---|
| Use **BSC 2021.12.1** instead of 2026.07.1 | 2026.07.1 stops with an *Internal Bluespec Compiler Error* while generating `mkshaktimaan`. 2021.12.1 generates all 10 modules. |
| Dependencies (`common_bsv`, `fabrics`, `common_verilog`) vendored at fixed commits | Upstream fetches moving branches with `manager.sh`; vendoring makes every checkpoint reproducible. |

### 2.2 RTL fixes (bugs in the original design)

| # | Where | Bug in the original | Fix | Tag |
|---|---|---|---|---|
| 1 | PE `intMul_WS.bsv`, `systolic.bsv` | Input forwarded east through a `Wire`; if the next PE's 2-entry FIFO was full the value was silently dropped. Arrays larger than 2 pixels per column lost data and hung. | East-forward FIFO (back-pressure); last column drains it. | v3 |
| 2 | `compute_top.bsv` | One shared zero-injection counter for all 16 columns; address requests dropped when a BRAM/FIFO was busy; 16 output methods conflicted on one counter. | Per-column counters, request FIFOs, drain of inactive columns, pulse-wire output counter. | v3 |
| 3 | `accelerator.bsv` | Zero-padding responses carried in a one-cycle register (lost under stalls); OBUF1/OBUF2 select swapped for the accumulate (`preload_output`) read path. | In-order FIFO for row responses; select conditions corrected. | v3 |
| 4 | `tensor_alu.bsv`, `accelerator.bsv` | ALU results never reached the buffer correctly: result method fired every cycle, result FIFO never dequeued, counters ran on the clock instead of per operand (addresses shifted, last outputs dropped), and the ALU used the opposite OBUF1/OBUF2 convention to GEMM and STORE. ReLU, pooling, bias had no effect. | Per-operand counters, result FIFO with back-pressure, convention aligned with GEMM/STORE. | v4 |
| 5 | `fetch_decode.bsv` | Decoded instructions were written to wires and dropped when the target queue (8 entries) was full; a 9th GEMM was lost. | Per-opcode decode rules feeding FIFOs. | v4 |
| 6 | `fetch_decode.bsv` | One long instruction burst blocked the single memory read port when decode stalled, deadlocking programs of more than about 25 instructions; next-PC advanced by burst length minus one. | Credit-based fetch (burst only if it fits), correct PC advance. | v4 |
| 7 | `accelerator.bsv`, `Makefile` | With fewer than 16 active columns the ALU read all 16 banks but consumed only some, and BSC's default implicit conditions made the weight rule wait for all banks: hang. | ALU reads active lanes only; `-aggressive-conditions` for the SoC build and `generate_verilog`. | v4 |
| 8 | `compute_top.bsv` | The 16 per-column GEMM output methods conflicted (a shared register in the original, a shared pulse wire in my v3 fix), so BSC let only one column deliver a result per cycle: 16 cycles per pixel instead of 1, PE utilisation 6 % while the GEMM ran. Found with the per-unit busy counters. | One pulse wire per column. 255-pixel GEMM: 4116 -> 825 busy cycles. | after v4 |

Arithmetic (the MAC) and the ISA encoding are unchanged; results are bit-exact against the golden model.

### 2.3 SoC testbench and build (the original `Soc.bsv` could not run)

| Change | Why |
|---|---|
| `Soc.bsv`: removed the stale parameterised accelerator line, fixed the config write (`awlen 0`, `awsize 4`, full strobe), memory 1 MB (`ADDR_SPACE 20`), added timeout | The original did not compile, sent a malformed config write, and could hang forever. |
| `Soc.bsv`: self-checking CPU master (polls the last output beat, compares output with expected data, prints PASS/FAIL, exit code) | The original has no completion signal and no result check. |
| `Makefile`: `soc_mem`, `soc_compile`, `soc_link`, `soc_run`, `soc_regress`; search path without non-existent BSC directories | The default targets build the accelerator, not the SoC testbench. |

---

## 3. Added because the original repo did not provide it

| Added | What it is |
|---|---|
| `software/gen_code_mem.py` | Test-program generator with a Python golden model. Documents the working instruction encodings: weight and input layout in memory and buffers (bank j = byte j), conv mapping (one GEMM per kernel offset, padding flags per offset, `stride_h` = row pitch x stride), dependency-flag recipes for load/GEMM/ALU/store and for WBUF reload, packed output layout. The original `software/conv_relu.c` could not be used (wrong config address, host pointers, 16-bit data, overlapping regions, hangs). |
| `software/regress.sh` | 35-test regression; results and cycle counts in `build_soc/regression.csv`. All pass. |
| Verified feature list and limits | Conv 1x1/3x3/5x5/7x7, stride 1/2, padding, accumulation over kernel offsets and channel tiles, 2 output-channel tiles with WBUF reload, partial rows/columns, ReLU/min/max/add, 2x2 max/sum pool, programs up to about 55 instructions. |
| Measured cycle counts | For example 3x3 conv 8x8x16->16 with ReLU: 11784 cycles; 255-pixel GEMM: 8511 cycles (Bluesim, ideal memory, +/-16 cycles). |
| Performance monitor | Per-unit busy flags (`perf_busy`, 4 bits, 8 flip-flops in `dependency_resolver.bsv`), per-AXI-master beat and burst counters in the memory model, `PERF` lines, `software/perf_report.py` (CSV with cycles, busy cycles per unit, bytes, MACs, PE utilisation, GOPS, operational intensity, roofline). |
| DRAM-like memory model | `mkbram_axi4_dram` in `tb/bram.bsv`: read latency and shared bandwidth, selected per run (`--mem-lat`, `--mem-bw`); `software/mem_sweep.sh` / `make soc_memsweep`. Default is the ideal memory. |
| Generated RTL | `verilog/` regenerated at each checkpoint with BSC 2021.12.1. |
| Documentation | `README_V2.md`, `docs/CHANGES.md`, `docs/DEPENDENCIES.md`, this file. |

---

## 4. Limits of the baseline (kept unchanged)

These come from the original ISA and buffer design. They are part of the baseline; a later change that removes one should be
reported as an architecture change, not as a bug fix.

| Limit | Origin | Consequence |
|---|---|---|
| At most 255 pixels per GEMM instruction, 128 when accumulating | 8-bit pixel count; OBUF index MSB selects the buffer | Large feature maps are tiled; every kernel larger than 1x1 accumulates, so tiles are at most 128 pixels. |
| Input width x stride <= 15 | 4-bit `stride_h` is the IBUF row pitch | Feature maps wider than 15 are cut into strips with a halo (a 3x3 conv on a 15-wide strip yields 13 useful columns). More LOAD traffic and more instructions. |
| At most 16 input and 16 output channels per GEMM; channel counts multiple of 4 | 16x16 array, 128-bit store beats | Channel tiling over 16. |
| 256 pixels in IBUF per channel tile, 256 weight rows in WBUF | buffer sizes | `k*k*active_rows <= 255` per weight chunk. |
| No right shift, no divide in the ALU; immediates 0..255 | ALU opcode set | No on-chip requantisation to INT8 and no average-pool divide: INT32 outputs are rescaled outside the accelerator. |
| INT8 / INT32 only, no floating point | PE design | Other precisions are architecture changes. |

---

## 5. Baseline findings from the performance monitor and memory model

Measured in Bluesim with a 3x3 conv, 8x8x16 -> 16, ReLU (147456 MACs), 400 MHz assumed:

| Memory | Cycles | Load busy | GEMM busy | Store busy | GOPS |
|---|---|---|---|---|---|
| ideal | 5581 | 1290 | 3681 | 513 | 21.1 |
| 15 cycles latency, 10 GB/s | 8791 | 4485 | 3681 | 513 | 13.4 |
| 30 cycles latency (75 ns), 10 GB/s | 12001 | 7680 | 3681 | 513 | 9.8 |
| 60 cycles latency, 10 GB/s | 18421 | 14070 | 3681 | 513 | 6.4 |
| 30 cycles, 2.4 GB/s | 12823 | 7695 | 3681 | 1320 | 9.2 |

- The baseline is **latency-bound**: the AXI4 fabric keeps one read outstanding per master and per slave
  (`mkFIFOF1` in `fabrics/axi4/AXI4_Fabric.bsv`), and the load unit issues one burst per 16-byte row, so every row costs the
  full memory latency (about latency + 7 cycles). Bandwidth only matters below about 6 bytes/cycle.
- The units do not overlap: load, GEMM and store busy cycles add up to the run time (load/GEMM overlap is 0).
- GEMM runs about 3 cycles per pixel (ideal 1) for a 1x1 GEMM; the cause is not analysed yet. PE utilisation over a whole run is
  low (a few percent at 30 cycles latency) mainly because loads and stores are serial and latency-bound.

---

## 6. Not covered yet

Frequency, area and power (need synthesis); the cause of the remaining GEMM throughput gap; a layer-to-instruction compiler;
ResNet-50 and GCN-Cora programs; tests for stride above 2, non-square images, more than 2 input-channel tiles and programs of
hundreds of instructions.
