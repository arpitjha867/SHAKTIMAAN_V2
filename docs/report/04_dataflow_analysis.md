# Dataflow analysis of the SHAKTIMAAN baseline

Short note for the dissertation. Related: [02_baseline_architecture.md](02_baseline_architecture.md), [01_roofline_analysis.md](01_roofline_analysis.md).

## 1. What a dataflow is

A dataflow decides **which loops of the matrix multiply run in space (across the PE array) and which run in time**, and therefore **what stays inside a PE and what moves**. It sets how often data is reused on chip, and so how many DRAM and SRAM accesses are needed.

## 2. Taxonomy

![dataflows](figures/dataflows.png)

| Dataflow | Stays in the PE | Moves | Good for |
|---|---|---|---|
| Weight stationary (WS) | weights | inputs, partial sums | high weight reuse, many pixels or tokens per weight |
| Output stationary (OS) | partial sums (accumulators) | inputs, weights | wide feature maps; long reductions |
| Row stationary (RS), Eyeriss | one filter row and one input row | all three, in a diagonal pattern | balances reuse of all three; fewer accesses to the global buffer and DRAM |
| Mode-switchable engine (MSE), TRINE | chosen per layer | chosen per layer | one PE array shared by WS/OS systolic, SIMD ($1\times C_S$) and routable adder-tree (RADT) modes, for varying sparsity and irregular reductions |

## 3. SHAKTIMAAN is weight stationary

Evidence from the RTL: PE $(k,c)$ keeps $w[k][c]$ for a whole GEMM instruction, pixels move west to east, partial sums move north to south.

**Loop mapping** (conv: loops over output pixels, kernel offsets $(r,s)$, input channel $k$, output channel $c$):

| Loop | Mapped to |
|---|---|
| input channel $k$ | **space**: 16 array rows (tiles of 16 in time) |
| output channel $c$ | **space**: 16 array columns (tiles of 16 in time) |
| pixels $(y,x)$ | **time**, inside one GEMM (at most 128 when accumulating) |
| kernel offsets $(r,s)$ | **time**: one GEMM instruction each, summed in OBUF |
| spatial tiles / strips | time, outermost (software) |

```mermaid
flowchart LR
  D["DRAM"] -- "LOAD" --> B["IBUF / WBUF (SRAM)"]
  B -- "weights once per GEMM,<br/>pixels streamed" --> P["PE registers + 2-entry FIFOs"]
  P -- "partial sums stay<br/>on chip" --> O["OBUF (SRAM)"]
  O -- "STORE (INT32)" --> D
```

**Reuse obtained per operand**

| Operand | Reuse in the array | Reuse in SRAM |
|---|---|---|
| Weight | every pixel of the instruction (14 to 123 in our layers) | reloaded per spatial tile, not kept |
| Input pixel | 16 columns | $k^2$ times (one per kernel offset) while it stays in IBUF |
| Partial sum | 16 rows | $k^2\cdot N_{ct}$ instructions in OBUF; never goes to DRAM until final |

There is no global buffer between DRAM and these buffers (40 KiB in total).

## 4. The cost of weight stationary here

![ws reuse](figures/ws_reuse.png)

- Each GEMM pays about **66 fixed cycles** to load weights and fill the array. This is only worth it if many pixels use those weights.
- **Late layers and FC** have few pixels per weight load (49 for the $7\times7$ maps, 1 for FC at batch 1), so the array spends most of its time loading weights.
- **conv1** gets only 14 pixels per tile because of the strip limit (width $\times$ stride $\le 15$).
- The baseline pipeline (about 3 cycles per pixel) lowers all bars further.
- *Method note:* efficiency = pixels / (66 + $a$ · pixels), $a=3$ measured, $a=1$ ideal. It is an indicative estimate, not a simulation.

## 5. Fit of each dataflow to our workloads (assessment from the literature and our measurements)

| Case | WS | OS | RS | MSE (switchable) |
|---|---|---|---|---|
| CNN, large feature maps | good | good | good | good |
| CNN, small maps and FC (batch 1) | poor (few pixels per weight) | better (long reduction stays in the PE) | fair | picks OS |
| GNN feature transform $XW$ (dense) | good | good | fair | WS |
| GNN aggregation $\hat A\,T$ (sparse) | poor (99% zero MACs) | poor on a dense array | not designed for it | adder-tree / SIMD mode |

## 6. Implication for the thesis

- Keep WS for dense CNN layers and for $XW$.
- The gaps are **small-pixel layers** (an OS-like mode or batching) and **sparse aggregation** (gather plus reduction instead of a dense systolic pass), which matches the dual-mode idea of enhancement 1.
- The reconfiguration cost between modes is the trade-off to measure (FEATHER and TRINE show it can be made small).

## 7. Questions to finish this report

1. Do you want a **quantitative comparison** of WS vs OS vs RS (needs a small analytical model or Timeloop), or is the qualitative table enough?
2. Which extra mode will you implement: **OS-like**, **adder-tree for aggregation**, or both?
3. Should the dataflow section use **batch 1** only (as now), or also larger batches?

## References

Eyeriss (JSSC 2017) for RS; TPU (ISCA 2017) for WS systolic; Eyeriss v2 (JETCAS 2019) for Eyexam; FEATHER (ISCA 2024) for dataflow switching; TRINE (DAC 2026) for the mode-switchable engine.
