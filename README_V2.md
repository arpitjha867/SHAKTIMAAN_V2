# SHAKTIMAAN_V2 - SHAKTIMAAN accelerator, buildable and simulatable baseline

This repo is a working fork of [iitm-sysdl/SHAKTIMAAN](https://github.com/iitm-sysdl/SHAKTIMAAN)
(upstream commit `d3e240c`, a 16x16 weight-stationary INT8 systolic-array accelerator written in
Bluespec). The upstream README is kept unchanged in [README.md](README.md). This file describes what was
changed, how to build and run it, and what it can and cannot run today.

Companion documents:
- [docs/CHANGES.md](docs/CHANGES.md) - every change to the original code, with the reason.
- [docs/DEPENDENCIES.md](docs/DEPENDENCIES.md) - the vendored SHAKTI libraries (`common_bsv`, `fabrics`, `common_verilog`).

> These documents live on `main` (v3). Checking out an older tag shows the older tree without them.

---

## 1. Checkpoints (tags)

| Tag | Commit | State | Use it when |
|---|---|---|---|
| `v1-original` | 1 | Untouched upstream code (`d3e240c`). Dependencies are **not** included (upstream fetches them with `manager.sh`). | You want the pristine reference. |
| `v2-rtl-generation` | 2 | Your edits before the SoC work: `make generate_verilog` succeeds with BSC 2021.12.1 and the generated RTL is committed in `verilog/`. Dependencies vendored. `src/Soc.bsv` does **not** compile here. | You want the original architecture and RTL, with a compiler that works. |
| `v3-soc-sim` | 3 | Adds a working SoC testbench with self-checking PASS/FAIL, a test generator, and RTL back-pressure fixes. Regenerated RTL in `verilog/`. | You want to simulate and measure. |
| `v4-isa-verified` | 4 | Fixes found while verifying the full ISA (strides, multi-tile convolutions, pooling); 35-test regression. | You want a verified functional baseline. |
| `v5-perf-monitor` (= `main`) | 5 | Performance monitor, traffic counters, CSV output, DRAM-like memory model, fix for the 16x GEMM output serialisation. | You want to measure cycles, GOPS and roofline. |

Jump between them:

```bash
git tag -l                                  # list checkpoints
git switch --detach v1-original             # look at / build the original
git switch --detach v2-rtl-generation       # original architecture + working RTL generation
git switch main                             # latest (v5-perf-monitor)

git switch -c my-experiment v2-rtl-generation   # start a branch from a checkpoint
git diff --stat v1-original v2-rtl-generation   # what changed between checkpoints
git diff v2-rtl-generation v3-soc-sim -- src     # RTL/testbench changes only
```

After switching, remove stale build products before compiling (they are git-ignored and survive a switch):

```bash
rm -rf build build_soc bin
```

---

## 2. Environment used

| Item | Version |
|---|---|
| OS | Ubuntu 26.04.1 LTS, Linux 7.0.0, x86_64 |
| **Bluespec compiler** | **BSC 2021.12.1 (build fd50140)**, binary release for Ubuntu 20.04, installed at `/opt/tools/bsc/bsc-2021.12.1-ubuntu-20.04` |
| Rejected compiler | BSC 2026.07.1 (build 63665af1) - `make generate_verilog` ends with an *Internal Bluespec Compiler Error* (`APath.aPaths': nodes not in graph`) during code generation of `mkshaktimaan` (see `error_bsc.txt`). |
| C++ (for Bluesim) | g++ 13.4.0 |
| Python | 3.14.4 (only the standard library is used) |
| make | GNU make |

Not needed for the flows below: Verilator, GTKWave (only to view VCDs), Vivado (only the optional `make vivado_build`).

Every shell must use the 2021 compiler:

```bash
export PATH=/opt/tools/bsc/bsc-2021.12.1-ubuntu-20.04/bin:$PATH
bsc -v | head -1        # must print: Bluespec Compiler, version 2021.12.1 (build fd50140)
```

(`/opt/tools/bsc/latest` points to 2026.07.1 on the development machine - do not use it.)
The SoC Bluesim build and `generate_verilog` use `-aggressive-conditions`; without it, GEMMs with fewer than 16 active
columns deadlock. `BLUESPECDIR` is not needed; the root `Makefile` uses `%/Libraries` from the compiler install.
`src/Makefile` is the old upstream flow and is not used.

---

## 3. Build and run

All commands are run from the repository root.

### 3.1 Generate Verilog (accelerator top `mkshaktimaan`)

```bash
make generate_verilog        # writes verilog/*.v, build/*.bo|*.ba
```

Result: 10 files in `verilog/` (`mkshaktimaan`, `mkfetchdecode`, `mkdepend_resolver`, `mkload`, `mkstore`,
`mkcompute`, `mksystolic_ws`, `mkmac_ws`, `mktensoralu`, `mkonchip_buffers`). Do **not** run plain `make`
(default target `full_clean compile link simulate`): `full_clean` deletes `verilog/` and `mk*`.

### 3.2 SoC simulation in Bluesim (accelerator + AXI4 fabric + memory model + checker)

```bash
make soc_run                                       # 2 pixels (default), prints RESULT: PASS
make soc_run SOC_ARGS="--test conv3x3 --size 8"    # 3x3 conv, pad 1, ReLU, 8x8x16 -> 8x8x16
make soc_run SOC_ARGS="--test conv --k 7 --stride 2 --cin 3 --cout 8 --size 7"   # conv1-like layer
make soc_run SOC_ARGS="--test pool --size 8"       # conv + ReLU + 2x2 max-pool
make soc_regress                                   # full regression (35 tests), writes build_soc/regression.csv
grep RESULT build_soc/run.log
```

Test generator options (`software/gen_code_mem.py --help`): `--test gemm1x1|relu|alu|conv|conv3x3|conv3x3_s2|conv_cout32|conv_cin32|pool`,
`--k {1,3,5,7} --stride --size --cin --cout --cin-tiles --cout-tiles --relu --pool none|max|sum --alu max|min|add --imm`.

`soc_run` chains `soc_mem -> soc_compile -> soc_link -> run`:

| Target | What it does |
|---|---|
| `soc_mem` | `python3 software/gen_code_mem.py` writes `build_soc/code.mem` (program, input, weights, expected output) and `build_soc/soc_test.defines` (`NUM_INS`, `OUT_BEATS`). |
| `soc_compile` | `bsc -sim` of `src/Soc.bsv`, top `mkTbSoc`, into `build_soc/`. |
| `soc_link` | Links the Bluesim executable `build_soc/tbsoc`. |
| `soc_run` | Runs `tbsoc -m 250000` in `build_soc/`; log in `build_soc/run.log`. |

Expected last line, for example:
`RESULT: PASS, beats=8, errors=0, result_seen_at_cycle=283` (exit code 0). A failure prints `MISMATCH`
lines or `TIMEOUT: result never appeared (FAIL)` (exit code 1).

Waveform: `cd build_soc && ./tbsoc -m 5000 -V out.vcd && gtkwave out.vcd`.

### 3.3 What `build_soc/` contains (git-ignored, fully regenerable)

`code.mem`, `soc_test.defines`, `*.bo` / `*.ba` (BSC objects), `*.cxx` / `*.h` / `*.o` (Bluesim C++),
`tbsoc`, `tbsoc.so` (simulator), `run.log`. To rebuild everything from scratch:

```bash
rm -rf build_soc && make soc_run
```

### 3.3b How the testbench decides PASS/FAIL

`mkTbSoc` (`src/Soc.bsv`) is a CPU-less SoC: the "CPU" is an AXI master (id 0) that writes the start PC and
instruction count to the accelerator config register, then polls the last output beat in memory (initialised
to `0xDEADBEEF...`). When it changes, the CPU reads every output beat and the expected beat (computed by
Python, stored in memory) and compares them. `result_seen_at_cycle` is the cycle of the first poll that saw
the result (poll interval 16 cycles, so +/-16 cycles accuracy). Timeout: 200000 cycles.

---

### 3.4 Performance counters, CSV output and the memory model

Every run prints `PERF key=value` lines after `RESULT`. `software/perf_report.py` turns them (plus `build_soc/test_info.json`,
written by the generator) into a table or a CSV row:

```bash
make soc_run SOC_ARGS="--test conv3x3 --size 8"
python3 software/perf_report.py --label conv3x3_8x8                 # table on stdout
python3 software/perf_report.py --label conv3x3_8x8 --csv build_soc/perf.csv --quiet   # append a CSV row
```

Reported: execution cycles (config write to last unit finishing), busy cycles per unit (load, GEMM, ALU, store; a unit is busy
while an instruction is in flight), load/GEMM overlap, bytes per AXI master counted at the memory (fetch, load, store), MACs,
PE utilisation, GOPS and operational intensity at the assumed 400 MHz, achieved GB/s, and the roofline value for the assumed
10 GB/s. Time conversion and roofline use `--freq-mhz` and `--dram-gbps` (assumptions, see docs/BASELINE_AND_CHANGES.md).

Memory model: by default the memory is ideal (no latency, unlimited bandwidth). A DRAM-like behaviour is selected per run:

```bash
make soc_run SOC_ARGS="--test conv3x3 --size 8 --mem-lat 30 --mem-bw 25"   # 30 cycles latency, 25 B/cycle = 10 GB/s at 400 MHz
make soc_memsweep SOC_ARGS="--test conv3x3 --size 8"                       # 8 (latency, bandwidth) points -> build_soc/mem_sweep.csv
```

`--mem-lat` is the number of cycles between accepting a read address and serving it; `--mem-bw` is the data bandwidth shared by
reads and writes in bytes per cycle (0 = unlimited). The execution-cycle metric is not affected by the testbench CPU: it polls
only after the accelerator has been idle for 256 cycles and then every 2000 cycles.

---

## 4. Architecture (as implemented)

```
                 +------------- mkTbSoc (simulation only) -------------+
   CPU master -> |  AXI4 fabric (4 masters x 2 slaves, 32b addr/128b)   | -> Memory slave 0 : BRAM 0x00800000-0x008FFFFF
   (testbench)   |                                                      | -> Slave 1 : accelerator config 0x00900000-0x009FFFFF
                 +--^-------^-------^------^---------------------------+
                    |       |       |      |
                  fetch    load    store   config
                  master   master  master  slave
              +-----+-------+-------+------+------------------ mkshaktimaan (accelerator) -----+
              | mkfetchdecode -> mkdepend_resolver --+--> mkload  -> IBUF / WBUF / OBUF1 / OBUF2 |
              |   (fetch 128b instr, decode)         +--> mkcompute (weight-stationary 16x16)   |
              |                                      +--> mktensoralu (add/max/min/shift)       |
              |                                      +--> mkstore  <- OBUF                      |
              +----------------------------------------------------------------------------------+
```

Source: `src/accelerator.bsv` (top `mk_accelerator`, wrapper `mkshaktimaan`), `src/frontend_module/`
(fetch/decode, dependency resolver), `src/load_module/`, `src/store_module/`, `src/compute_module/`
(`compute_top.bsv` = control, `systolic.bsv`/`intMul_WS.bsv` = array/PE), `src/tensor_alu_module/`,
`src/buffers_module/` (BRAM-based buffers). Parameters: `src/commons/systolic.defines`.

### 4.1 Parameters (`src/commons/systolic.defines`)

| Parameter | Value | Meaning |
|---|---|---|
| `NUMROWS` x `NUMCOLS` | 16 x 16 | PE array (rows = input channels, columns = output channels) |
| `INWIDTH` / `OUTWIDTH` | 8 / 32 | INT8 inputs and weights (sign-extended in the MAC), 32-bit accumulators |
| `IBUF` / `WBUF` / `OBUF` | 256 entries each; banks 16 / 16 / 16 | `OBUF` exists twice (`OBUF1`, `OBUF2`), 32-bit words |
| `AXI_DATAWIDTH` / `DRAM_ADDR_WIDTH` | 128 / 32 | 16 bytes per beat; 3 accelerator masters + 1 slave |
| Queues | fetch 8, instruction 8, params 8, dependency 4 | `FETCH_QUEUE_SIZE`, `INS_QUEUE_SIZE`, `PARAMS_QUEUE_SIZE`, `DEP_QUEUE_SIZE` |
| Buffer address map (on-chip, used in LOAD/STORE `sram_address`) | IBUF `0x01000000`, WBUF `0x02000000`, OBUF1 `0x03000000`, OBUF2 `0x03800000` | 26-bit SRAM address: bank = low 4 bits, index = next 8 bits |
| Config register | `0x00900000` | write: `data[31:0]` = start PC, `data[47:32]` = number of instructions |
| AXI master ids | CPU 0, fetch 1, load 2, store 3 | |

### 4.2 Instruction set (128 bits, 16-byte aligned in memory)

`[127:124]` opcode: `8` LOAD, `9` STORE, `10` GEMM, `11` ALU. `[123:120]` dependency flags (MSB first):
`pop_prev, push_prev, pop_next, push_next`. `[119:0]` parameters (field order MSB first, from `src/commons/isa.bsv`):

| Opcode | Fields (bits) |
|---|---|
| LOAD / STORE | `dram_address`(32) `sram_address`(26) `x_size`(8) `y_size`(8) `z_size`(8) `z_stride`(8) `y_stride`(8) `is_reset`(1) `bitwidth`(1) pad(20). `bitwidth=1`: 8-bit elements (IBUF/WBUF); `0`: 32-bit (OBUF). Strides are in elements. |
| GEMM | `input_address`(15) `output_address`(15) `weight_address`(15) `ofmap_height`(8) `ofmap_width`(8) `active_rows`(8) `active_cols`(8) `stride_h`(4) `stride_w`(4) `pad_left/right/top/bottom`(4 each) `preload_output`(1) pad(18) |
| ALU | `alu_opcode`(2: 0 max, 1 min, 2 add, 3 shift) `input_address`(15) `output_address`(15) `output_height`(8) `output_width`(8) `window_height`(4) `window_width`(4) `mem_stride_OW/R/S`(8 each) `num_active`(8) `use_immediate`(1) `immediate_value`(8) pad(23) |

Dependency queues (from `dependency_resolver.bsv`): LOAD `push_next` -> GEMM `pop_prev`; GEMM `push_prev` ->
LOAD `pop_next`; GEMM `push_next` -> ALU `pop_prev`; ALU `push_prev` -> GEMM `pop_next`; ALU `push_next` ->
STORE `pop_prev`; STORE `push_prev` -> ALU `pop_next`. Instructions of one kind execute in order. Test program
used here: LOAD ifmap (0), LOAD weights (1 = push_next), GEMM (9), ALU (9), STORE (8).

### 4.3 Dataflow notes

- Weight-stationary: weights are loaded per GEMM instruction (row `k` of the weight matrix = WBUF index
  `weight_address+k`, bank = output channel); then `ofmap_height x ofmap_width` input pixels (one IBUF index =
  one pixel, 16 channels over 16 banks) are streamed. `out[p][c] = sum_k in[p][k] * w[k][c]`. Verified bit-exact.
- A GEMM instruction handles one (r,s) kernel offset with up to 16 input and 16 output channels; larger
  convolutions need several GEMM instructions accumulated with `preload_output=1`.
- IBUF/WBUF LOAD: byte `j` of a beat (MSB first) goes to bank `j`. STORE packs bank `j` into bits
  `[32j+31:32j]` of the beat (word 0 in the least significant bits). LOAD into OBUF uses the MSB-first order, so
  a non-zero LOAD->STORE round trip through OBUF reorders the 4 words of a beat (read from the code, not tested).
- Where a result goes: GEMM writes OBUF1 or OBUF2 chosen by the MSB of `output_address` (index bit 7). The
  accumulate (preload) read selects the buffer per index MSB; hence preload tiles are limited to 128 pixels.

---

## 5. What the accelerator can run now

All of the following are verified bit-exact against a Python golden model by `make soc_regress` (35 tests, all PASS):

| Feature | Tested |
|---|---|
| Dense GEMM (1x1 conv), 1..255 pixels | yes |
| Accumulation with `preload_output` (up to 128 pixels) | yes |
| Conv 1x1, 3x3, 5x5 (8 channels), 7x7 (3 channels) with zero padding `k//2` | yes |
| Stride 1 and 2 | yes |
| Accumulation over kernel offsets (up to 49 GEMM instructions) and over 2 input-channel tiles | yes |
| 2 output-channel tiles, WBUF reloaded between tiles with the load/GEMM dependency tokens | yes |
| Fewer than 16 active input rows (3, 8) and fewer than 16 active output columns (8, 12) | yes |
| ALU: ReLU (max with immediate 0), min/add/max with immediate, 2x2 max-pool, 2x2 sum-pool, plain add | yes |
| Multi-instruction programs of up to about 55 instructions, several STOREs | yes |
| Signed INT8 data (inputs -8..7, weights -4..3) | yes |

Typical results (Bluesim, ideal memory, execution cycles from the performance counters; full table in `build_soc/regression_perf.csv`):
3x3 conv 8x8x16->16 with ReLU 5581 cycles (147k MACs, 26 MAC/cycle, 21.1 GOPS at the assumed 400 MHz), 255-pixel GEMM 4784,
conv1-like 7x7/s2 (3->8 channels, 7x7 input) 5381. With 30 cycles memory latency the 3x3 conv takes 12001 cycles (9.8 GOPS); see
section 3.4 and docs/BASELINE_AND_CHANGES.md section 5.

Limits (ISA/encoding, not bugs):

- `ofmap_height*ofmap_width` is an 8-bit product: **max 255 pixels per GEMM instruction**; with preload (i.e. any
  accumulation, so any kernel larger than 1x1) **max 128**.
- Row pitch inside IBUF is `stride_h` (4 bits): **input width x stride <= 15** (a 56-wide feature map must be tiled into
  strips of at most 15 columns).
- IBUF holds 256 pixels per channel tile, WBUF 256 weight rows (so `k*k*active_rows <= 255` per weight chunk), OBUF1 128 pixels
  of accumulators per output tile (the buffer is selected by the index MSB).
- At most 16 input and 16 output channels per GEMM; channel counts must be a multiple of 4 for the STORE beats.
- The ALU has no right shift or division: **no requantisation and no average-pool divide** (shift is a left shift of the
  accumulator by the operand). INT32 outputs have to be requantised outside the accelerator for INT8 layer chaining.
- Immediates are 8-bit unsigned (0..255).

Not yet tested: stride > 2, non-square images, kernels other than 1/3/5/7, more than 2 input-channel tiles, OBUF2, negative
preload data coming from DRAM, double-buffered overlap of load and compute, ALU shift, programs of hundreds of instructions.
The memory model is 1 MB; ideal BRAM timing by default, optional latency/bandwidth limits (section 3.4). Cycle counts are
RTL-level (Bluesim); no frequency/area/power.

---

## 6. Can the original code run our workloads (ResNet-50, GCN on Cora)?

**Original (v1) / v2:** no.
- `src/Soc.bsv` does not compile (stale parameterised interface line) and has no program image, no checker.
- Even with a working testbench the original array **stalls after 2 pixels per column** (data is dropped inside
  the array, see CHANGES.md). The v2 RTL is identical to the original RTL, so it has the same flaw.

**v3 (array fix only):** the array no longer stalls, but the ALU write-back, the instruction decode and the fetch unit
still had bugs (see CHANGES.md part D): ReLU/pooling had no effect, instructions were dropped when a queue was full, programs
of more than about 25 instructions deadlocked, and fewer than 16 active output columns hung. These are fixed in v4 and v5.

**Still needed before real workloads** (the array dataflow itself needs no further change as far as is known):

1. A layer-to-instruction compiler (tiling into strips of at most 15 columns and 128 pixels, quantisation, DRAM layout,
   dependency flags, golden model) built on `software/gen_code_mem.py`.
2. A larger memory map (`MemoryEnd`/`ADDR_SPACE` in `systolic.defines`/`Soc.bsv`; currently 1 MB) and a testbench that reads
   the program/result addresses from memory instead of compile-time constants.
3. A way to run many layers (Bluesim is slow): simulate layer by layer and extrapolate.
4. Requantisation between layers outside the accelerator (the ALU cannot shift right).
5. GCN/Cora: the feature transform `X*W` is a dense GEMM and fits. Sparse aggregation `A*H` has no sparse
   support in this ISA: run it as a dense GEMM on the (quantised) adjacency matrix or on the host.

---

## 7. Roofline: what to change in the baseline

Peak compute (INT8): `NUMROWS * NUMCOLS` MAC/cycle = **256 MAC/cycle = 512 ops/cycle** at 100 % utilisation;
peak GOPS = `512 * f_clk[GHz]`. `f_clk` is **not** available from simulation (needs synthesis/STA).
Peak bandwidth: `AXI_DATAWIDTH/8` = **16 bytes/cycle per AXI master**; the accelerator has separate fetch, load and
store masters (instruction fetch uses little data).
Operational intensity of a layer = MACs*2 / bytes moved through load+store; attainable ops/cycle =
`min(512, intensity * bytes/cycle of the memory you model)`.

Where each roofline input lives:

| Input | File / symbol | Notes |
|---|---|---|
| Array size (compute roof) | `src/commons/systolic.defines`: `NUMROWS`, `NUMCOLS` | `IBUF_BANKS`/`WBUF_BANKS` follow them; the provisos in `accelerator.bsv` require `IBUF_BANKS` and `WBUF_BANKS` to be multiples of `AXI_DATAWIDTH/INWIDTH` (16) and `OBUF_BANKS` a multiple of `AXI_DATAWIDTH/OUTWIDTH` (4). So the array can only change in steps of 16 unless the bus width or data width changes too. |
| Data widths | `INWIDTH`, `OUTWIDTH` | |
| Bus width (bandwidth roof) | `AXI_DATAWIDTH`; also `` `BUS_WIDTH `` in `src/Soc.bsv` | Both must match. Burst logic in `load_module.bsv` / `store_module.bsv` uses it. |
| Buffer capacity (tiling limits) | `IBUF_ENTRIES`, `WBUF_ENTRIES`, `OBUF_ENTRIES` | Also limited by `DIM_WIDTH1..3` field widths in the ISA. |
| ISA field limits | `DIM_WIDTH1` (8), `DIM_WIDTH2` (4), `DIM_WIDTH3` (15), `src/commons/isa.bsv` | |
| Memory size and map | `MemoryBase/End`, `SysBase/End`, `CONFIG_ADDR` (`systolic.defines`), `ADDR_SPACE` (`Soc.bsv`) | |
| Memory latency / bandwidth model | `tb/bram.bsv` (`mkbram_axi4`) | Ideal on-chip BRAM; replace or wrap it with a latency/bandwidth-limited DRAM model for realistic rooflines. |
| Fabric | `fabrics/axi4/AXI4_Fabric.bsv` | Crossbar arbitration between the masters. |
| Measurement points | `src/Soc.bsv` (cycle counter `rg_cycle`) | Add per-phase cycle counters (load, gemm, alu, store) here or in the modules. |

Because the pixel and preload limits (255/128) are ISA/encoding limits, a roofline over large layers must be built
from many instructions; the compiler in item 1 of section 6 is required.

---

## 8. Repository layout (additions in bold)

```
Makefile                 root build (generate_verilog, Bluesim compile; **soc_* targets**)
src/                     accelerator sources; **Soc.bsv = SoC testbench top (mkTbSoc)**; Smoke.bsv = idle smoke test
tb/                      memory model (bram.bsv) and old unit testbenches
software/                conv_relu.c (old, unusable as-is), **gen_code_mem.py (test generator)**
common_bsv/ fabrics/ common_verilog/   **vendored dependencies (docs/DEPENDENCIES.md)**
verilog/                 **generated RTL (BSC 2021.12.1), regenerated at v3**
docs/                    upstream docs + **CHANGES.md, DEPENDENCIES.md**
BASELINE_VER_COMMIT, error_bsc.txt, log_compilation.txt   notes/logs from getting BSC to compile (v2)
build/ build_soc/ bin/   git-ignored build output
```

## 9. Git identity

Commits are authored by `arpitjha867 <arpitjha867@gmail.com>`.
