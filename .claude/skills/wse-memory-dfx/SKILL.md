---
name: wse-memory-dfx
description: Generate an offline WSE memory-access animation and its matching Perfetto swimlane from a wsesim run. Use for Qwen3-1.7B replay or instruction-level scalar and PTO Tile access capture on supported Linux AArch64 workloads.
---

# Replay WSE memory access

Use the Qwen workflow for a full model decode. It records Host uploads and completed kernel copies, including cross-core SRAM and Global copies. For individual scalar loads and stores, local SRAM accesses, or PTO Tile operands, use the [instruction-level capture workflow](#capture-scalar-and-tile-accesses).

## Capture Qwen decode

From the checkout root, use a project-local virtual environment with PyTorch, Transformers and safetensors available. Build the WSE simulation target once per checkout.

```bash
python3 -m venv --system-site-packages .venv
source .venv/bin/activate
SIMPLER_BUILD_RUNTIMES=host_build_graph python -m pip install \
  --no-build-isolation --config-settings=build.targets=build_package_wsesim -e .
```

Set `model` to the original BF16 checkpoint directory containing the safetensors index. The default simulator spec has 40 cores, of which the model uses 36 with four PEs each. Generate the Hugging Face reference once per checkpoint and reuse it. Use a fresh output directory for each capture.

```bash
module=examples.wse.host_build_graph.qwen3_1_7b_decode
model=/path/to/Qwen3-1.7B
reference=build/qwen-reference
mkdir -p outputs/qwen-memory
run=$(mktemp -d outputs/qwen-memory/run.XXXXXX)

python -m "$module.reference" generate --checkpoint "$model" \
  --output "$reference" --threads 16
python -m "$module.run" --model "$model" --reference "$reference" \
  --case primary --level 2 --out "$run"
python -m "$module.reference" compare --reference "$reference/primary.safetensors" \
  --actual "$run/actual.safetensors" --output "$run/accuracy.json"
```

The run captures explicit copy intervals and the PE swimlane together. Level 2 supplies the calendar synchronization records used in the replay. Keep the full 28-layer submission for the animation.

## Render the same run

For an existing capture, set `module` as above and `run` to its output directory. Keep the run directory intact, particularly `layout.json`, `manifest.json`, `phase_names.json`, `chip_swimlane_records.json`, and `transfers/`.

```bash
view="${run}-view"
python -m "$module.memory_replay" --run "$run" --output "$view"
realpath "$view/memory-replay.html" "$view/$(basename "$run")-communication.json"
```

- Open `memory-replay.html` in a browser. Play from the Host initial state to follow SRAM and Global deployment. For a specific transfer, use the category jump or select **Every record** and step through. The details show the issuing Core and PE, direction, offset ranges and transferred bytes.
- Open the companion `*-communication.json` in Perfetto. It aligns the transfer intervals with the issuing PE's kernel interval. Animation steps follow copy completion order, and copies can overlap on the original timeline. Keep the two files in the same directory when sharing them.
- Use completed-copy payload bytes for the model's traffic totals. The totals cover the copies captured by the example. Use instruction-level capture to inspect individual memory operands.
- To compare two captures with the same input, run `python -m "$module.communication_report" --before "$baseline" --after "$run" --output "$view"`.

## Capture scalar and Tile accesses

For a supported workload on Linux AArch64, follow the [DynamoRIO build, capture and report commands](../../../src/wse/docs/sram.md#trace-application-memory-in-wsesim). Launch the workload through `memory_capture --mode all` so it compiles the WSE Tile probes and records Host, local, remote and Global accesses on the same clock as the swimlane. The documented SS and Group example has a 36-byte remote read and a 36-byte remote write for checking the capture.

Run `memory_report` on that capture. Open `wse_memory_report.html` for the animation and `merged_swimlane.json` in Perfetto. The decoded records are in `memory_accesses.json`.
