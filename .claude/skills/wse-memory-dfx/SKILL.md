---
name: wse-memory-dfx
description: Capture or replay WSE memory access in an offline HTML animation and open its matching Perfetto swimlane. Use for Qwen3-1.7B Host uploads and kernel transfers or for scalar and PTO Tile access capture on supported Linux AArch64 workloads.
---

# Replay WSE memory access

Use the Qwen workflow to animate Host deployment and measured kernel copies during a full model decode. Use the [instruction-level capture workflow](#capture-scalar-and-tile-accesses) for individual scalar loads and stores, local SRAM accesses, or PTO Tile operands.

## Render an existing Qwen capture

Run from the repository root in the project-local virtual environment. Set `run` to a successful full decode capture. Keep the capture directory intact, including `manifest.json`, `layout.json`, `phase_names.json`, `calendar.json`, `chip_swimlane_records.json` and `transfers/`. Rendering uses these files and can run without the model checkpoint.

```bash
source .venv/bin/activate
module=examples.wse.host_build_graph.qwen3_1_7b_decode
run=/path/to/qwen-run
view="${run%/}-view"

python -m "$module.memory_replay" --run "$run" --output "$view" &&
  realpath "$view/memory-replay.html" "$view/$(basename "$run")-communication.json"
```

- Open `memory-replay.html` locally. Choose **Host initial state** and press **Play** to follow weights into Local SRAM and the KV prefix into Global. Use **Jump to** to inspect a measured **Gate/up BF16 carry**, **FFN activation shard**, **FFN input gather** or **Down BF16 carry** when present in the capture. Choose **Logits readback** to see the final Core-to-Host copies, including the token ID range on each Core.
- Attention's `KV read` records identify the K or V operand. V prefetch records indicate whether the transfer began before both query heads finished softmax.
- Select **Every record** and use **Previous** or **Next** to inspect individual transfers. The dashed border marks the source. The solid border marks the destination. The detail panel shows the issuing Core / PE, operation, half-open byte ranges relative to the source and destination windows when available, and measured payload length. Host uploads show `worker.copy_to()`. A coalesced FFN activation upload shows the logical shard count and activation row range even though it occupies one copy record. Switching to **Deployment and tasks** groups the playback into milestones.
- Open the companion `*-communication.json` in Perfetto. It aligns copy intervals with the issuing PE's kernel intervals from the same run. Replay steps follow copy completion order. Use the recorded clock range or Perfetto to inspect overlapping accesses.
- Give the user both absolute paths. The HTML embeds its replay data and can be opened offline. Keep the companion JSON beside it so the link to the swimlane works.
- Count a Qwen copy as cross-Core when its source and destination are Local SRAM windows on different Cores. Sum recorded payload bytes. Host uploads and Global KV reads and writes have separate categories. The Qwen example records explicit copies and shows calendar synchronization separately. Use the instruction-level workflow for individual scalar and Tile accesses.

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

Set `model` to the original BF16 checkpoint directory with `config.json`, tokenizer files, `README.md` containing the model card used for the input prefix, and the weight files listed by `model.safetensors.index.json`. The example uses 36 cores with four PEs each. Reuse a reference cache from that checkpoint for both inputs. Use a fresh output directory for each capture.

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
    [ -s "$reference/prefix.safetensors" ];
} || python -m "$module.reference" generate --checkpoint "$model" \
  --output "$reference" --threads 16

python -m "$module.run" --model "$model" --reference "$reference" \
  --case "$case_name" --level 2 --out "$run" &&
  python -m "$module.reference" compare --reference "$reference/$case_name.safetensors" \
    --actual "$run/actual.safetensors" --output "$run/accuracy.json" &&
  python -m "$module.memory_replay" --run "$run" --output "$view" &&
  realpath "$view/memory-replay.html" "$view/$(basename "$run")-communication.json" "$run/accuracy.json"
```

Use the full 28-layer submission so the animation follows deployment through token selection. Level 2 includes calendar synchronization in the PE swimlane captured alongside the copies. Check that `accuracy.json` reports `passed: true`. Open the HTML and verify that **Host initial state**, **Layer 0**, **Layer 27** and **Logits readback** are available. Load the companion JSON in Perfetto to inspect the same run. Set `case_name=alternate` to use the second token input.

To compare traffic across captures of the same input, run `python -m "$module.communication_report" --before "$baseline" --after "$run" --output "$view"` with `baseline` set to the older capture directory.

## Capture scalar and Tile accesses

For a supported workload on Linux AArch64, follow the [DynamoRIO build, capture and report commands](../../../src/wse/docs/sram.md#trace-application-memory-in-wsesim). Launch the workload through `memory_capture --mode all` so it compiles the WSE Tile probes and records Host, local, remote and Global accesses on the same clock as the swimlane. The documented SS and Group example has a 36-byte remote read and a 36-byte remote write for checking the capture.

Run `memory_report` on that capture. Open `wse_memory_report.html` for the animation and `merged_swimlane.json` in Perfetto. The decoded records are in `memory_accesses.json`.
