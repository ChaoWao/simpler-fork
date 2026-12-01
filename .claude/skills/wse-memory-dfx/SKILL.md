---
name: wse-memory-dfx
description: Generate the offline Qwen3-1.7B wsesim memory DFX animation and its matching Perfetto swimlane from a fresh decode or a saved capture. Use for replaying Host uploads, Local SRAM and cross-Core copies, or for locating the scalar and PTO Tile capture workflow.
---

# Replay WSE memory access

For Qwen3-1.7B on wsesim, render an existing capture first. If a capture is unavailable, record one full decode. Use the [instruction-level workflow](#capture-scalar-and-tile-accesses) when the request calls for individual scalar instructions or PTO Tile operands.

## Render an existing Qwen capture

Run from the repository root in the project-local virtual environment. Use the checkout that produced the capture so its transfer and layout definitions match. Set `run` to a successful full decode capture. Keep the capture directory intact, including `manifest.json`, `layout.json`, `phase_names.json`, `calendar.json`, `chip_swimlane_records.json` and `transfers/`. The renderer can use these saved records without a model checkpoint or another simulation run.

```bash
source .venv/bin/activate
module=examples.wse.host_build_graph.qwen3_1_7b_decode
run=/path/to/qwen-run
view="${run%/}-view"

python -m "$module.memory_replay" --run "$run" --output "$view" &&
  realpath -e "$view/memory-replay.html" "$view/$(basename "$run")-communication.json"
```

- Open `memory-replay.html` locally. Start at **Host initial state** and press **Play** to visit task starts and the first access of each kind per task. **Previous** and **Next** step through every recorded change. **Access path** filters the displayed accesses and **Speed** sets playback speed. **Jump to** lists task starts and access shortcuts in recorded time order. **Most simultaneous copies** opens the time with the most recorded copies in flight for the selected path. Scrub the timeline or enter a time in milliseconds to see all accesses in flight. Each Core shows its full window and scratch allocation. Click an access in the table to zoom to its exact source and destination ranges. The Remote + Local option is available when the capture contains Local records.
- Open `*-communication.json` in Perfetto. Find the issuing PE and the copy category to inspect overlap with computation and synchronization from the same run. Replay steps are ordered by start time. Use both recorded timestamps to resolve overlaps.

The timeline gives kernel execution most of the slider width. Use **Setup**, **Execution** and **Readback** to jump to each phase. **Time (ms)** remains on the recorded clock.

Select **Sync SRAM** and jump to **First Calendar sync** or **First Kernel sync**. The replay shows accesses from the same capture at their recorded observation times. The address map distinguishes the calendar and application regions. Select an access to inspect the issuing PE, word offset and value. The kernel records capture synchronization operations and successful observations, with polling summarized in the observation interval.

Return both absolute paths and keep the files together. Link the HTML first when the user asks for the animation. Its replay data is embedded, and its trace link opens the adjacent JSON file. Position ranges are half-open and relative to the named memory window. The Host upload and logits readback records mark `worker.copy_to()` and `worker.copy_from()`. PE-private buffers can lack a window offset.

For an FFN input gather in the access table, check the issuer, operation and both ranges. The receiving PE issues the read. Global KV traffic, Host copies and synchronization have separate categories. **Local FFN rows reused**, when present, shows which rows were already available on the receiving Core and the packed bytes that read skipped.

The replay combines Host deployment, application copies and recorded synchronization. A KV read's details show RMS overlap when the read started before the previous layer published its RMS scale. Find **Down local prefix GEMV** or **Down local segment GEMV** in the Qwen analysis trace to inspect computation on activation rows already in Local SRAM. **Down column GEMV** shows the remaining columns. The simulated timestamps include CPU scheduling and capture overhead.

## Capture Qwen decode

For a fresh checkout, install the model dependencies and build the WSE simulation target. Use Python 3.10 or later and the [wsesim toolchain](../../../src/wse/docs/README.md). If the checkout already has a working wsesim environment, activate it and go directly to the capture command.

```bash
python3 -m venv --system-site-packages .venv
source .venv/bin/activate
python -m pip install "scikit-build-core>=0.10" "nanobind>=2,<3" "cmake>=3.20"
python -m pip install "torch>=2.3" "transformers==5.12.1" safetensors numpy
SIMPLER_BUILD_RUNTIMES=host_build_graph python -m pip install \
  --no-build-isolation --config-settings=build.targets=build_package_wsesim -e .
```

After switching commits, an editable install may fail with `_task_interface was built from … but this source tree is at …`. Run the WSE build command above again in the same virtual environment before capturing.

Set `model` to the original BF16 checkpoint directory with `config.json`, tokenizer files, `README.md` containing the model card used for the input prefix, and the weight files listed by `model.safetensors.index.json`. The example uses 36 cores with four PEs each. Reuse a reference cache from that checkpoint for both inputs. Give each capture a fresh, empty run directory so the animation and swimlane share one execution. If redirecting output to a log, put it beside the run directory, such as `"$run.log"`.

```bash
module=examples.wse.host_build_graph.qwen3_1_7b_decode
model=/path/to/Qwen3-1.7B
reference=build/qwen-reference
case_name=primary
mkdir -p outputs/qwen-memory
run=$(mktemp -d outputs/qwen-memory/run.XXXXXX)
view="$run-view"

{
  [ -s "$reference/manifest.json" ] &&
    [ -s "$reference/$case_name.safetensors" ] &&
    [ -s "$reference/prefix.safetensors" ] \
  || python -m "$module.reference" generate --checkpoint "$model" \
    --output "$reference" --threads 16
} && python -m "$module.run" --model "$model" --reference "$reference" \
  --case "$case_name" --level 2 --out "$run" &&
  python -m "$module.reference" compare --reference "$reference/$case_name.safetensors" \
    --actual "$run/actual.safetensors" --output "$run/accuracy.json" &&
  python -m "$module.memory_replay" --run "$run" --output "$view" &&
  realpath -e "$view/memory-replay.html" "$view/$(basename "$run")-communication.json" "$run/accuracy.json"
```

Omit `--layer` to record the full 28-layer submission. Level 2 includes calendar synchronization in the PE swimlane captured alongside the copies. Check that `accuracy.json` reports `passed: true`. Open the HTML and verify that **Host initial state**, the Embedding and Decode task starts, and **First Host readback** are available. Set `case_name=alternate` to use the second token input.

To compare traffic across captures of the same input, run `python -m "$module.communication_report" --before "$baseline" --after "$run" --output "$view"` with `baseline` set to the older capture directory.

When the request includes SRAM capacity or range validation, run the capacity audit against the same capture and spec:

```bash
python -m "$module.capacity_audit" --model "$model" --reference "$reference" \
  --run "$run" --spec src/wse/platform/config/default_simulation.json \
  --output "$run/capacity.json"
```

Use the audit to inspect the deployed ranges and per-Core space remaining. Keep the audit JSON alongside the raw capture.

## Capture scalar and Tile accesses

For a supported workload on Linux AArch64, follow the [DynamoRIO build, capture and report commands](../../../src/wse/docs/sram.md#trace-application-memory-in-wsesim). Launch the workload through `memory_capture --mode all` and build its kernels with the WSE Tile probes as documented. This records Host, local, remote and Global accesses on the same clock as the swimlane. The documented SS and Group example has a 36-byte remote read and a 36-byte remote write for checking the capture.

Run `memory_report` on that capture. In `wse_memory_report.html` select **Remote** or **Remote + Local** to control playback and the operations table. The address map retains writes that occurred before the current step, including writes hidden by the filter. Open `merged_swimlane.json` in Perfetto. The decoded records are in `memory_accesses.json`.
