---
name: wse-memory-dfx
description: Generate or inspect an offline WSE memory-access animation and matching PE swimlane. Use for Qwen3-1.7B wsesim replay, Host-to-SRAM placement, or instruction-level SRAM access capture for a supported WSE workload.
---

# Replay WSE memory access

Use the same submission for memory data and the PE swimlane. For the Qwen example, replay the measured Host uploads and explicit kernel copies from a full decode. If a complete run already exists, go to [Render the same run](#render-the-same-run) and set `module`, `run` and `view`.

For a supported WSE workload that needs ordinary scalar loads/stores or PTO Tile access measurements, use the Linux AArch64 [instruction capture and replay commands](../../../src/wse/docs/sram.md#trace-application-memory-in-wsesim). Capture with `memory_capture --mode all` to include Host, local, remote and Global accesses. Run `memory_report` on that capture to produce `wse_memory_report.html` and `merged_swimlane.json`. Use the Qwen path below for its model-scale explicit-copy report.

## Capture Qwen decode

Use the project virtual environment with PyTorch, Transformers and safetensors installed. Build the WSE simulation target once per checkout.

```bash
python3 -m venv --system-site-packages .venv
source .venv/bin/activate
SIMPLER_BUILD_RUNTIMES=host_build_graph python -m pip install \
  --no-build-isolation --config-settings=build.targets=build_package_wsesim -e .
```

The example maps 36 cores with four PEs each. The default 40-core simulation spec provides this topology and has four idle cores. Select the path to the original BF16 checkpoint directory containing the safetensors index. Generate the Hugging Face reference once and reuse it across runs.

```bash
module=examples.wse.host_build_graph.qwen3_1_7b_decode
model=/path/to/Qwen3-1.7B
reference=build/qwen-reference
run=outputs/qwen-memory/run
view=outputs/qwen-memory/view

python -m "$module.reference" generate --checkpoint "$model" \
  --output "$reference" --threads 16
python -m "$module.run" --model "$model" --reference "$reference" \
  --case primary --level 2 --out "$run"
python -m "$module.reference" compare --reference "$reference/primary.safetensors" \
  --actual "$run/actual.safetensors" --output "$run/accuracy.json"
```

## Render the same run

```bash
python -m "$module.memory_replay" --run "$run" --output "$view"
realpath "$view/memory-replay.html" "$view/$(basename "$run")-communication.json"
```

The renderer requires a full 28-layer, single-launch run with `layout.json`, `manifest.json`, `phase_names.json`, `chip_swimlane_records.json`, and `transfers/`. Keep these together. The renderer validates transfer addresses and verifies that each copy fits inside its issuing PE's kernel interval. Keep the generated HTML and communication JSON in the same directory when sharing them.

- Open `memory-replay.html` locally. Play from Host deployment or jump to Context gather, Attention archive read, FFN activation shard, FFN input gather, FFN output shard, or Hidden archive read. Use the slider or Next to inspect the source and destination intervals, byte count, access type and issuing Core / PE.
- Open the companion communication JSON in Perfetto. The HTML displays time relative to the same monotonic-clock origin. Playback advances by step, and the recorded copy intervals can overlap.
- Report completed-copy payload bytes for the full decode. The Qwen report covers Host uploads and explicit remote and Global copies. Its totals exclude individual scalar operands, Tile accesses and local loads and stores within a kernel.

For a before/after comparison, pass two runs of the same input to `python -m "$module.communication_report" --before "$baseline" --after "$run" --output "$view"`. Share the actual HTML and Perfetto realpaths together.
