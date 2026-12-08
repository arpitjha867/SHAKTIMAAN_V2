# SHAKTIMAAN baseline accelerator: architecture and configuration

Reference document for the dissertation. It describes the accelerator used as the **baseline** of this work: the original IIT Madras
SHAKTIMAAN design, built from the repository at tag `v6-roofline-model` (RTL as built, with the bug fixes of `v2`-`v4`; the ISA and the
architectural parameters are unchanged). Everything here is taken from the source (`src/`) or measured in Bluesim simulation; values that
are assumptions are marked as such.

Related reports: [01_roofline_analysis.md](01_roofline_analysis.md), [03_workload_walkthrough.md](03_workload_walkthrough.md).

---

## 1. Summary

| Item | Baseline |
|---|---|
| Type | Weight-stationary systolic-array DNN accelerator, VTA-style decoupled access/execute with dependency tokens |
| PE array | 16 x 16 = 256 PEs; rows = input channels, columns = output channels |
| Arithmetic | signed INT8 x INT8, 32-bit accumulate, 1 MAC / PE / cycle (256 MAC = 512 ops per cycle at full rate) |
| On-chip memory | 40 KiB in 4 SRAM structures (IBUF, WBUF, OBUF1, OBUF2), all 16-bank; no global buffer, no NoC |
| Off-chip | AXI4, 128-bit data (16 B/beat), 3 masters (fetch, load, store) + 1 config slave |
| Instruction set | 4 instructions (LOAD, STORE, GEMM, ALU), 128 bit, 4 dependency flags |
| Fusion | ALU operates in place on OBUF: ReLU, min/max/add with immediate, 2x2-type window reduction (pooling) |
| Not in the design | requantisation (no right shift/divide), floating point, sparsity support, compression, im2col unit |
| Frequency / area / power | **not available** (no synthesis); 400 MHz is an assumption used for time and GOPS |

---

## 2. System context

```mermaid
flowchart LR
  CPU["CPU master (testbench)<br/>master 0"] --> XB["AXI4 crossbar<br/>128-bit data, 32-bit address"]
  XB <--> MEM["Memory slave 0<br/>0x0080_0000 - 0x008F_FFFF"]
  XB -- "config slave 1<br/>0x0090_0000" --> ACC["mkshaktimaan"]
  ACC -- "fetch master 1" --> XB
  ACC -- "load master 2" --> XB
  ACC -- "store master 3" --> XB
```

- In simulation the SoC is `src/Soc.bsv` (mkTbSoc): a CPU master, the AXI4 crossbar from `fabrics/axi4`, a 1 MB memory slave (`tb/bram.bsv`)
  and the accelerator. The CPU writes one 64-bit word to the config address (start PC in bits 31:0, instruction count in bits 47:32), then
  waits until the last output beat differs from a sentinel and compares the output region with the expected region (PASS/FAIL).
- The memory model is ideal by default; `--mem-lat` / `--mem-bw` add read latency and a shared bandwidth limit.
- Program, input, weights and output are placed in the 1 MB memory by the Python generator (`software/gen_code_mem.py`).

---

## 3. Configuration (all values from `src/commons/systolic.defines`)

| Parameter | Value | Meaning |
|---|---|---|
| `NUMROWS` x `NUMCOLS` | 16 x 16 | PE array size |
| `INWIDTH` / `OUTWIDTH` | 8 / 32 bit | activation, weight / accumulator and result width |
| `IBUF_ENTRIES`, `WBUF_ENTRIES`, `OBUF_ENTRIES` | 256 each | entries per bank |
| `IBUF_BANKS`, `WBUF_BANKS`, `OBUF_BANKS` | 16 each (= `NUMROWS`, `NUMCOLS`) | one bank per array row / column |
| `AXI_DATAWIDTH`, `DRAM_ADDR_WIDTH` | 128 bit, 32 bit | bus |
| `SRAM_ADDR_WIDTH` | 26 bit | address field of LOAD/STORE |
| `INSTRUCTION_LEN` | 120 bit parameters (+ 8 bit header = 128) | |
| `DIM_WIDTH1` / `DIM_WIDTH2` / `DIM_WIDTH3` | 8 / 4 / 15 bit | size/count fields, small fields (strides, pads, window), buffer index fields |
| `FETCH_QUEUE_SIZE`, `INS_QUEUE_SIZE`, `PARAMS_QUEUE_SIZE`, `DEP_QUEUE_SIZE` | 8, 8, 8, 4 | front-end queue depths |
| `MemoryBase` .. `MemoryEnd` | 0x0080_0000 .. 0x008F_FFFF | DRAM window (1 MB in simulation) |
| `CONFIG_ADDR` | 0x0090_0000 | configuration register |
| Master IDs | CPU 0, fetch 1, load 2, store 3 | AXI ids |
| SRAM address map (used by LOAD/STORE `sram_address`) | IBUF 0x0100_0000, WBUF 0x0200_0000, OBUF1 0x0300_0000, OBUF2 0x0380_0000 | selects the target buffer |

Derived quantities:

| Quantity | Value |
|---|---|
| IBUF, WBUF | 16 banks x 256 x 8 b = 4 KiB each |
| OBUF1, OBUF2 | 16 banks x 256 x 32 b = 16 KiB each |
| Total SRAM | 4 + 4 + 16 + 16 = **40 KiB** |
| Peak compute | 256 MAC/cycle = 512 ops/cycle; **204.8 GOPS at the assumed 400 MHz** |
| Bus bandwidth per master | 16 B/cycle = 6.4 GB/s at 400 MHz (assumed clock) |
| Pixels per IBUF index | 1 pixel x 16 channels (one index = one 16-byte beat) |
| Accumulator capacity | 128 pixels x 16 output channels per output tile when accumulating (OBUF index MSB selects OBUF1/OBUF2) |

---

## 4. Block diagram

![architecture](figures/architecture.png)

The same structure as a data-flow graph:

```mermaid
flowchart TB
  FD["Fetch + decode"] --> DR["Dependency resolver"]
  DR --> LD["LOAD"]
  DR --> GC["GEMM control"]
  DR --> AL["Tensor ALU"]
  DR --> ST["STORE"]
  LD -- "write" --> IB["IBUF"]
  LD -- "write" --> WB["WBUF"]
  LD -- "write (preload)" --> OB["OBUF1 / OBUF2"]
  IB -- "pixels (16 rows)" --> PE["16 x 16 PE array"]
  WB -- "weights (once per GEMM)" --> PE
  GC -. "addresses, padding, counters" .-> PE
  PE -- "results (16 columns)" --> OB
  OB -- "old partial sums" --> PE
  OB <--> AL
  OB --> ST
```

---

## 5. Block descriptions

### 5.1 Fetch and decode (`frontend_module/fetch_decode.bsv`)

*Role:* gets the program from DRAM and splits it by opcode.

- The CPU writes the config word; `rg_pc` and `rg_num_ins` are loaded.
- **Credit-based burst fetch:** a read burst (up to 255 instructions of 16 B) is requested only for as many instructions as there are free credits
  (`FETCH_QUEUE_SIZE` = 8 in total); a credit returns when an instruction is decoded. *Why:* a long burst that could not be absorbed would block the shared memory read port
  and deadlock the loads that decode is waiting for (fixed in v4).
- Decode: opcode = `inst[127:124]` (LOAD 8, STORE 9, GEMM 10, ALU 11), flags = `inst[123:120]`, parameters = `inst[119:0]`. Each opcode has its
  own FIFO; instructions wait there until the dependency resolver accepts them (nothing is dropped; the original dropped them).

### 5.2 Dependency resolver (`frontend_module/dependency_resolver.bsv`)

*Role:* in-order issue per unit, concurrency across units, with explicit **token queues** (VTA style) instead of a scoreboard.

- Per unit: one flag queue and one parameter queue (depth 8). Six single-bit token queues (depth 4) connect neighbouring units.
- Four flags per instruction decide which token queues the instruction pops before it starts and pushes when it completes:

| Unit | `pop_prev` (8) waits for | `pop_next` (2) waits for | `push_prev` (4) sends | `push_next` (1) sends |
|---|---|---|---|---|
| LOAD | - | GEMM -> LOAD (buffer free again) | - | LOAD -> GEMM (data ready) |
| GEMM | LOAD -> GEMM | ALU -> GEMM | GEMM -> LOAD | GEMM -> ALU |
| ALU | GEMM -> ALU | STORE -> ALU | ALU -> GEMM | ALU -> STORE |
| STORE | ALU -> STORE | - | STORE -> ALU | - |

```mermaid
flowchart LR
  LD["LOAD"] -- "load>gemm" --> GM["GEMM"]
  GM -- "gemm>load" --> LD
  GM -- "gemm>alu" --> AL["ALU"]
  AL -- "alu>gemm" --> GM
  AL -- "alu>store" --> ST["STORE"]
  ST -- "store>alu" --> AL
```

- *Why tokens:* the units share buffers (IBUF/WBUF between LOAD and GEMM, OBUF between GEMM, ALU and STORE). A token is a hand-over of
  a buffer: the producer pushes when its data is complete, the consumer pops before it reads; and in the opposite direction a consumer
  pushes when a buffer may be overwritten. There is no hardware arbitration on the buffer ports; correctness relies on the program using the flags correctly.
- **Performance monitor (added):** `busy_flags` = one start/done toggle pair per unit; busy = dispatch to completion.

### 5.3 LOAD unit (`load_module/load_module.bsv`)

*Role:* DRAM to SRAM, a 3-D strided copy.

- Parameters: `dram_address`, `sram_address`, sizes `x`, `y`, `z`, strides `z_stride`, `y_stride`, `bitwidth` (1 = 8-bit elements for IBUF/WBUF, 0 = 32-bit for OBUF).
- Loop: for each `x`, for each `y`, read `z` elements starting at the current DRAM address; after a `y` step the address advances by `z_stride`,
  after an `x` step by `y_stride` (elements). One AXI read burst of `z` x element bytes per (x, y), i.e. **one beat per 16 channels** for activations.
- The target buffer is chosen by the range of `sram_address`; each returned beat is split into banks: byte j (MSB first) goes to bank j. The SRAM
  index increases by one per burst.
- Weights: row k of a 16 x 16 weight tile (input channel k, 16 output channels) is one 16-byte row of DRAM = one IBUF-style index in WBUF.
- LOAD into OBUF (32-bit) is used to **preload old partial sums** (for example zeros or a residual).

### 5.4 GEMM control (`compute_module/compute_top.bsv`, wrapped in `accelerator.bsv`)

*Role:* turns one GEMM instruction into address streams for the array and counts outputs.

Parameters of a GEMM instruction: `input_address`, `weight_address`, `output_address` (buffer indices), `ofmap_height` x `ofmap_width` (number of pixels, product limited to 255),
`active_rows` (input channels used), `active_cols` (output channels used), `stride_h` (row pitch of the input in IBUF indices), `stride_w` (column step),
`pad_left/right/top/bottom` (number of output border columns/rows that read zero), `preload_output`.

1. **Weight load.** `active_rows` weight rows are requested from WBUF, highest row first. Each weight is passed down its column until it reaches its row (`rg_counter` vs
   the PE's coordinate) and stays there. Weight w[k][c] is stationary in PE (row k, column c).
2. **Input addresses.** For each output pixel (`h`, `w`) an IBUF index is generated: the index steps by `stride_w` along a row and by `stride_h` per output row,
   starting from `input_address` (may point before the data for a negative kernel offset, the 15-bit index wraps). If the pixel lies in the padded border for this
   kernel offset the request is marked `pad_zero` and a zero is delivered instead of IBUF data. Rows `>= active_rows` also receive zeros.
3. **Accumulator initialisation.** Without `preload_output`, a zero is injected at the top of every column for every pixel. With `preload_output`, the old
   partial sum is read from OBUF at `output_address + pixel` and injected instead. This is how 9 kernel offsets (and several channel tiles) accumulate in OBUF.
4. **Output.** The result of pixel p of column c is written to OBUF index `output_address + p`, bank c. OBUF1 or OBUF2 is chosen by the MSB of `output_address`.
   Columns `>= active_cols` are drained. The instruction completes when all `pixels` outputs have been written.

### 5.5 PE array (`compute_module/systolic.bsv`, `intMul_WS.bsv`)

![pe](figures/pe_microarchitecture.png)

- Each PE holds one weight and has three 2-entry FIFOs: `ff_west` (pixel from the west), `ff_input_acc` (partial sum from the north), `ff_east` (pixel forwarded to the east).
- It fires when `ff_west` and `ff_input_acc` both have data and the output FIFOs have room: `acc_out = acc_in + w * pixel`; the pixel is copied to `ff_east`.
  Because every link is an elastic FIFO, nothing is lost when a neighbour is slow (the original code dropped data).
- **Data flow:** pixels move west to east, partial sums move north to south, weights stay. The last row delivers one INT32 result per pixel per column.
- **Measured wavefront:** a pixel needs 1 cycle per row downwards and 2 cycles per column eastwards, so PE(i, j) first fires at t0 + i + 2j
  (PE(15, 15) at t0 + 45). See section 3 of the walkthrough report.

![array](figures/array_dataflow.png)

### 5.6 Tensor ALU (`tensor_alu_module/tensor_alu.bsv`)

*Role:* element-wise and window operations on OBUF, in place, 16 lanes (one per column) at once.

- Computes `out = op(out, in)` over a `window_height` x `window_width` window; the accumulator starts at the immediate (if `use_immediate`) or 0 and one result is written per window.
- Operations: Max (0), Min (1), Add (2), Shift-left (3). **ReLU = Max with immediate 0.** Pooling = Max or Add over a 2 x 2 window.
- `num_active` lanes are used; input/output addresses and the three memory strides (`s_OW`, `s_R`, `s_S`) walk through OBUF1 or OBUF2.
- No right shift and no divide: results stay INT32 and cannot be requantised on chip.

### 5.7 STORE unit (`store_module/store_module.bsv`)

*Role:* SRAM to DRAM, 3-D strided like LOAD. It reads OBUF (four 32-bit words per 128-bit beat) and issues AXI write bursts. Output is always INT32
(4 bytes per element), so a 16-channel pixel is 64 bytes = 4 beats.

### 5.8 On-chip buffers (`buffers_module/onchip_buffers.bsv`)

| Buffer | Banks x depth x width | Capacity | Content | Writers | Readers |
|---|---|---|---|---|---|
| IBUF | 16 x 256 x 8 b | 4 KiB | INT8 activations, one pixel x 16 channels per index (bank = channel) | LOAD (port A) | GEMM (port B) |
| WBUF | 16 x 256 x 8 b | 4 KiB | INT8 weights, row = input channel, bank = output channel | LOAD (port A) | GEMM (port B) |
| OBUF1 | 16 x 256 x 32 b | 16 KiB | INT32 partial sums / results, bank = output channel (index MSB 0) | LOAD, GEMM, ALU (port B) | GEMM old sums, ALU (port A); STORE (port B) |
| OBUF2 | 16 x 256 x 32 b | 16 KiB | same (index MSB 1) | same | same |

Each bank is a dual-port BRAM (`mkBRAM2Server`). *Why banked by channel:* one array row (or column) reads/writes exactly one bank per cycle, so 16 channels are accessed in parallel without conflicts.

---

## 6. Instruction set

![isa](figures/isa_formats.png)

| Instruction | Opcode | Main fields | Typical use |
|---|---|---|---|
| LOAD | 8 | DRAM address, SRAM address (selects buffer), x/y/z sizes, z/y strides, element width | activations, weights, partial-sum preload |
| STORE | 9 | same | write INT32 results |
| GEMM | 10 | input/output/weight index, output height x width, active rows/cols, stride_h/w, 4 pad counts, preload | one (kernel offset x channel tile) matrix product |
| ALU | 11 | op, input/output index, output height x width, window height x width, 3 strides, active lanes, immediate | ReLU, pooling, add |

Conventions of the working programs (from the generator): a convolution with a k x k kernel is **k x k GEMM instructions**, one per kernel offset, accumulated
with `preload_output = 1` (the first one uses 0). A 3x3 kernel over a 4-wide image uses `stride_h = 4`, `stride_w = 1`, `input_address` = offset (r-1)*4 + (s-1)
(negative offsets wrap in 15 bits), and pad counts that mark the border pixels which would read outside the image.

---

## 7. Measured timing characteristics (Bluesim, ideal memory, 400 MHz assumed)

| Quantity | Value | How obtained |
|---|---|---|
| GEMM fixed cost per instruction | **about 66 cycles** = 21 (dispatch to first MAC: weight load) + 45 (array fill: 15 rows + 2 x 15 columns) | 1-pixel GEMM busy = 67 cycles; trace of first MAC |
| GEMM sustained rate, no preload | about **3 cycles per pixel** (ideal 1): bursts of 7-8 pixels, then a pause | 64 and 255 pixel runs: slope 2.98 |
| GEMM sustained rate, with preload | about 6 cycles per pixel | 4 and 128 pixel runs |
| LOAD | **about 6.2 cycles per 16-byte beat** = 2.6 B/cycle = 1.0 GB/s (ideal memory); 37 cycles per beat at 30-cycle latency | 35 regression runs (median), latency sweep |
| STORE | about 2.0 cycles per 16-byte beat = 8 B/cycle = 3.2 GB/s | 35 regression runs (median) |
| ALU | about 1 cycle per pixel + about 3 | 16-pixel ALU busy 19 cycles |
| Overlap between units | none in the verified programs (load + GEMM + store busy = run time) | overlap counter |

Causes (analysed in simulation):

- **LOAD 6.2 cycles per beat.** The AXI4 fabric keeps one read outstanding per master and per slave, and the load unit issues one burst per 16-byte row
  (`z_size` = 16 bytes). Every row therefore pays the full request-to-response round trip of the crossbar and memory (about 6 cycles with ideal memory).
- **GEMM 3 cycles per pixel.** The address generator sends each pixel to all 16 array rows in the same cycle, but the partial-sum wave needs about
  16 cycles to reach row 15. The elastic FIFOs of the lower rows (about 7-8 entries including `ff_inp_req`, `ff_inp_is_zero` and the PE input FIFO) fill, block the generator, and the
  array runs at about 7 pixels per 21 cycles. A prototype that staggers the row and column requests (not part of the baseline) reaches 1 cycle per pixel; the baseline keeps the RTL as built.

These two effects, not the arithmetic array, dominate the baseline's measured performance (see the roofline report).

---

## 8. Differences from the repository's drawings, and fixes applied

Drawings in `files/systolic_block.png` and `docs/source/images/microarchitecture.png` show a compressor/decompressor, an im2col module in the load unit
and a micro-op generator in the compute unit, and a 3-bit opcode. **None of these exists in `src/`**; the load unit only copies, padding and kernel-offset
addressing are done by GEMM control, and the opcode is 4 bits. The baseline of this work is the RTL, not the drawings.

RTL fixes applied to make the design simulate and give correct results (details in `docs/CHANGES.md`): elastic FIFOs in the PE array (no dropped data), per-column zero-injection
counters and per-column output pulses, request FIFOs and in-order zero/data responses at the buffer interface, ALU write-back and OBUF convention, decode FIFOs per opcode, credit-based fetch,
active-lane reads and `-aggressive-conditions`. The MAC arithmetic and the ISA encoding are unchanged.

---

## 9. Limits of the baseline (kept)

| Limit | Origin | Consequence |
|---|---|---|
| <= 255 pixels per GEMM, <= 128 when accumulating | 8-bit pixel count; OBUF index MSB selects the buffer | tiling of large feature maps |
| input width x stride <= 15 | 4-bit `stride_h` | strips with halo |
| <= 16 input and 16 output channels per GEMM; output channels multiple of 4 | array size, 128-bit store beats | channel tiling |
| 256 IBUF indices per channel tile, 256 WBUF rows | buffer sizes | `k*k*rows <= 255` per weight chunk |
| No right shift / divide; immediates 0..255 | ALU opcode set | requantisation and average-pool divide outside the chip |
| INT8 / INT32 only | PE design | no other precisions |
| One outstanding read per master | `mkFIFOF1` in the AXI4 fabric | latency-bound loading |

---

## 10. Source map

| Function | File |
|---|---|
| Accelerator top, buffer interfacing | `src/accelerator.bsv` |
| ISA types | `src/commons/isa.bsv`, parameters `src/commons/systolic.defines` |
| Fetch/decode, dependency resolver | `src/frontend_module/` |
| LOAD, STORE | `src/load_module/load_module.bsv`, `src/store_module/store_module.bsv` |
| GEMM control, array, PE | `src/compute_module/compute_top.bsv`, `systolic.bsv`, `intMul_WS.bsv` |
| Tensor ALU | `src/tensor_alu_module/tensor_alu.bsv` |
| Buffers | `src/buffers_module/onchip_buffers.bsv` |
| SoC testbench, memory model | `src/Soc.bsv`, `tb/bram.bsv` |
| Program generator, golden model | `software/gen_code_mem.py` |
| Performance counters and report | `src/Soc.bsv`, `software/perf_report.py` |
