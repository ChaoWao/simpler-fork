---
name: wse-memory-dfx
description: Generate an offline WSE memory-access animation and its matching Perfetto swimlane from a wsesim run. Use for Qwen3-1.7B replay or instruction-level scalar and PTO Tile access capture on supported Linux AArch64 workloads.
---

# Replay WSE memory access

Use the Qwen workflow for a full model decode. It records Host uploads and completed kernel copies, including cross-core SRAM and Global copies. For individual scalar loads and stores, local SRAM accesses, or PTO Tile operands, use the [instruction-level capture workflow](#capture-scalar-and-tile-accesses).

## Capture Qwen decode

Run from the checkout root with a C++ toolchain and a project-local virtual environment. For a fresh environment, install the model dependencies and build the WSE simulation target. Use Python 3.10 or later for the Transformers reference.

```bash
python3 -m venv --system-site-packages .venv
source .venv/bin/activate
python -m pip install "scikit-build-core>=0.10" "nanobind>=2,<3" "cmake>=3.20"
python -m pip install "torch>=2.3" "transformers==5.12.1" safetensors numpy
SIMPLER_BUILD_RUNTIMES=host_build_graph python -m pip install \
  --no-build-isolation --config-settings=build.targets=build_package_wsesim -e .
```

Set `model` to the original BF16 checkpoint directory with `config.json`, tokenizer files and `model.safetensors.index.json` plus its weights. The model uses 36 cores with four PEs each. Point `reference` at a cache for that checkpoint and reuse it for both inputs. Use a fresh output directory for each capture.

```bash
module=examples.wse.host_build_graph.qwen3_1_7b_decode
model=/path/to/Qwen3-1.7B
reference=build/qwen-reference
mkdir -p outputs/qwen-memory
run=$(mktemp -d outputs/qwen-memory/run.XXXXXX)

if [ ! -s "$reference/primary.safetensors" ] || \
   [ ! -s "$reference/alternate.safetensors" ] || \
   [ ! -s "$reference/prefix.safetensors" ]; then
  python -m "$module.reference" generate --checkpoint "$model" \
    --output "$reference" --threads 16
fi
python -m "$module.run" --model "$model" --reference "$reference" \
  --case primary --level 2 --out "$run"
python -m "$module.reference" compare --reference "$reference/primary.safetensors" \
  --actual "$run/actual.safetensors" --output "$run/accuracy.json"
```

The run captures explicit copy intervals and the PE swimlane together. Level 2 supplies the calendar synchronization records used in the replay. Use the full 28-layer submission and check that `accuracy.json` reports `passed: true` before presenting the animation. For the alternate input, use `--case alternate` and `alternate.safetensors` for comparison.

## Render the same run

For an existing full capture, skip model setup and execution. Activate the checkout's virtual environment, set `module` as above and set `run` to the capture directory. Keep `manifest.json`, `layout.json`, `phase_names.json`, `calendar.json`, `chip_swimlane_records.json` and `transfers/` from the same run together. The renderer joins those records using the issuing task and PE and the run's timestamps.

```bash
view="${run}-view"
python -m "$module.memory_replay" --run "$run" --output "$view"
realpath "$view/memory-replay.html" "$view/$(basename "$run")-communication.json"
```

- Open `memory-replay.html` in a browser. Play from **Host initial state** to follow weight and KV uploads. Use **Jump to** to inspect a **Down BF16 carry** write or an **FFN input gather** read. Select **Every record** to step through individual transfers and see the issuing Core / PE, direction, source and destination offset ranges, and transferred bytes in **Current record**.
- Open the companion `*-communication.json` in Perfetto. It aligns the transfer intervals with the issuing PE's kernel interval. Animation steps follow copy completion order, and copies can overlap on the original timeline. Keep both output files together and return their absolute paths.
- Use completed-copy payload bytes for the model's traffic totals. The totals cover the copies captured by the example. Use instruction-level capture to inspect individual memory operands.
- To compare two captures with the same input, run `python -m "$module.communication_report" --before "$baseline" --after "$run" --output "$view"`.

## Capture scalar and Tile accesses

For a supported workload on Linux AArch64, follow the [DynamoRIO build, capture and report commands](../../../src/wse/docs/sram.md#trace-application-memory-in-wsesim). Launch the workload through `memory_capture --mode all` so it compiles the WSE Tile probes and records Host, local, remote and Global accesses on the same clock as the swimlane. The documented SS and Group example has a 36-byte remote read and a 36-byte remote write for checking the capture.

Run `memory_report` on that capture. Open `wse_memory_report.html` for the animation and `merged_swimlane.json` in Perfetto. The decoded records are in `memory_accesses.json`.
