---
name: wse-memory-dfx
description: Generate an offline WSE memory-access animation and its matching Perfetto swimlane from a wsesim run. Use for Qwen3-1.7B replay or instruction-level scalar and PTO Tile access capture on supported Linux AArch64 workloads.
---

# Replay WSE memory access

Use the Qwen workflow for Host deployment and completed kernel copies during a full model decode. Use the [instruction-level capture workflow](#capture-scalar-and-tile-accesses) for individual scalar loads and stores, local SRAM accesses, or PTO Tile operands.

## Render an existing Qwen capture

Run from the repository root in the project-local virtual environment. Set `run` to the directory from one successful full decode. Keep `manifest.json`, `layout.json`, `phase_names.json`, `calendar.json`, `chip_swimlane_records.json` and `transfers/` from that run together. Rendering reads the saved data and can run without the model checkpoint.

```bash
source .venv/bin/activate
module=examples.wse.host_build_graph.qwen3_1_7b_decode
run=/path/to/qwen-run
view="${run%/}-view"

python -m "$module.memory_replay" --run "$run" --output "$view" &&
  realpath "$view/memory-replay.html" "$view/$(basename "$run")-communication.json"
```

- Open `memory-replay.html` locally. Press **Play** from **Host initial state** to follow weight and KV uploads. Use **Jump to** for **Output BF16 carry**, **Down BF16 carry** or **FFN input gather**. Select **Every record** to step through individual transfers. **Current record** shows the issuing Core / PE, read or write, source and destination offsets, and payload bytes.
- Open the companion `*-communication.json` in Perfetto. It aligns copy intervals with the issuing PE's kernel intervals from the same run. Replay steps follow copy completion order. Copies can overlap on the original timeline.
- Give the user both absolute paths. The HTML embeds its replay data and can be opened offline. Keep the companion JSON beside it so the link to the swimlane works.
- Use captured payload bytes for Qwen traffic totals. The example instruments explicit copies. Local arithmetic and individual memory operands require the instruction-level workflow.

## Capture Qwen decode

For a fresh checkout, install the model dependencies and build the WSE simulation target. Use Python 3.10 or later and a C++ toolchain. If the checkout already has a working wsesim environment, activate it and go directly to the capture command.

```bash
python3 -m venv --system-site-packages .venv
source .venv/bin/activate
python -m pip install "scikit-build-core>=0.10" "nanobind>=2,<3" "cmake>=3.20"
python -m pip install "torch>=2.3" "transformers==5.12.1" safetensors numpy
SIMPLER_BUILD_RUNTIMES=host_build_graph python -m pip install \
  --no-build-isolation --config-settings=build.targets=build_package_wsesim -e .
```

Set `model` to the original BF16 checkpoint directory with `config.json`, tokenizer files and the weight files listed by `model.safetensors.index.json`. The example uses 36 cores with four PEs each. Reuse a reference cache from that checkpoint for both inputs. Use a fresh output directory for each capture.

```bash
module=examples.wse.host_build_graph.qwen3_1_7b_decode
model=/path/to/Qwen3-1.7B
reference=build/qwen-reference
case_name=primary
mkdir -p outputs/qwen-memory
run=$(mktemp -d outputs/qwen-memory/run.XXXXXX)

if [ ! -s "$reference/$case_name.safetensors" ] || [ ! -s "$reference/prefix.safetensors" ]; then
  python -m "$module.reference" generate --checkpoint "$model" \
    --output "$reference" --threads 16
fi
python -m "$module.run" --model "$model" --reference "$reference" \
  --case "$case_name" --level 2 --out "$run" &&
  python -m "$module.reference" compare --reference "$reference/$case_name.safetensors" \
    --actual "$run/actual.safetensors" --output "$run/accuracy.json"
```

Use the full 28-layer submission so the animation includes deployment through token selection. Level 2 adds calendar synchronization to the PE swimlane captured alongside the copies. Once `accuracy.json` reports `passed: true`, use [the render commands](#render-an-existing-qwen-capture) with the generated `run` path. Set `case_name=alternate` to use the second token input.

To compare traffic across captures of the same input, run `python -m "$module.communication_report" --before "$baseline" --after "$run" --output "$view"` with `baseline` set to the older capture directory.

## Capture scalar and Tile accesses

For a supported workload on Linux AArch64, follow the [DynamoRIO build, capture and report commands](../../../src/wse/docs/sram.md#trace-application-memory-in-wsesim). Launch the workload through `memory_capture --mode all` so it compiles the WSE Tile probes and records Host, local, remote and Global accesses on the same clock as the swimlane. The documented SS and Group example has a 36-byte remote read and a 36-byte remote write for checking the capture.

Run `memory_report` on that capture. Open `wse_memory_report.html` for the animation and `merged_swimlane.json` in Perfetto. The decoded records are in `memory_accesses.json`.
