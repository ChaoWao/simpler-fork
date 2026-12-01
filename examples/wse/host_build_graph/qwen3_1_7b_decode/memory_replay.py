# Copyright (c) PyPTO Contributors.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------
"""Render Host deployment and measured Qwen memory copies as an offline animation."""

import argparse
import json
import re
from html import escape
from pathlib import Path

from .communication_report import Communication, read_json
from .output_projection import output_carry_pes

GLOBAL, HOST, SYNC = -1, -2, -3


def endpoint(label):
    return GLOBAL if label == "Global" else int(label.removeprefix("Core "))


def transfer_semantic(args):
    semantic = [args["layer"], args["stage"]]
    if "encoding" in args and "fragment_bytes" in args:
        semantic.append([args["encoding"], args["fragment_bytes"]])
    if args["category"] == "Embedding broadcast" and "raw_bytes" in args:
        semantic.append(
            [
                args["encoding"],
                args["raw_bytes"],
                args.get("embedding_lanes"),
                args.get("embedding_columns"),
            ]
        )
    if "kv_operand" in args:
        semantic.append(
            [
                args["kv_operand"],
                args.get("prefetched", False),
                args.get("started_before_softmax_ready", False),
                args.get("kv_tokens"),
                args.get("before_queries_ready", False),
                args.get("started_before_all_scores_ready", False),
                args.get("before_qkv_carry_wait", False),
                args.get("hidden_rms_overlap_ns"),
            ]
        )
    if "residual_bytes" in args:
        semantic.append([args["residual_columns"], args["residual_bytes"]])
    if "logical_shards" in args:
        semantic.append([args["logical_shards"], args["activation_rows"], args.get("collector_rows")])
    if "local_ffn_rows" in args:
        semantic.append([args["local_ffn_rows"], args["local_ffn_bytes"], args.get("ffn_collector_first_row")])
    if args.get("direct_ffn_spill"):
        semantic.append("producer")
    return semantic


def replay_data(run, trace, core_count):
    layout = read_json(run / "layout.json")
    plan = read_json(run / "phase_names.json")
    origin = trace["metadata"]["timeline_origin_ns"]
    categories = []
    records = []

    def append(begin, end, task, category, path, issuer, offsets, size, op, semantic=None):
        if category not in categories:
            categories.append(category)
        records.append([end, begin, task, categories.index(category), *path, *issuer, *offsets, size, op, semantic])

    windows = [(item["core_id"], item) for item in layout["cores"]]
    windows.append((GLOBAL, layout["global_kv"]))
    for dst, window in windows:
        upload = window["host_copy"]
        append(
            upload["begin_ns"] - origin,
            upload["end_ns"] - origin,
            -1,
            "Host upload",
            (HOST, dst),
            (HOST, -1),
            (None, upload["offset"]),
            upload["bytes"],
            "upload",
        )

    for copy in layout.get("logits_readbacks", ()):
        append(
            copy["begin_ns"] - origin,
            copy["end_ns"] - origin,
            -1,
            "Logits readback",
            (copy["core_id"], HOST),
            (HOST, -1),
            (copy["offset"], None),
            copy["bytes"],
            "readback",
            [copy["token_begin"], copy["token_end"]],
        )

    lanes = {}
    starts = {}
    inline_starts = {}
    for event in trace["traceEvents"]:
        args = event.get("args", {})
        category = event.get("cat")
        start = round(event.get("ts", 0) * 1000)
        if event["name"] == "thread_name":
            lanes[event["tid"]] = tuple(map(int, re.findall(r"\d+", args["name"])))
        if category == "wse.kernel":
            task = args["task_id"]
            first = (start, args["core_id"], args["pe_id"])
            starts[task] = min(first, starts.get(task, first))
        elif category == "qwen.stage" and event["name"].endswith(" · QKV"):
            layer = args["layer"]
            first = (start, args["task_id"], args["core_id"], args["pe_id"])
            inline_starts[layer] = min(first, inline_starts.get(layer, first))
        elif category == "qwen.transfer":
            semantic = transfer_semantic(args)
            append(
                start,
                start + round(event["dur"] * 1000),
                args["task_id"],
                args["category"],
                (endpoint(args["source"]), endpoint(args["destination"])),
                (args["core_id"], args["pe_id"]),
                (args["source_offset"], args["destination_offset"]),
                args["payload_bytes"],
                args["operation"],
                semantic,
            )
        elif category == "wse.calendar.sync":
            core, pe = lanes[event["tid"]]
            publish = args["role"] == "completion"
            source, destination = (core, SYNC) if publish else (SYNC, core)
            offset = args["sync_offset"]
            append(
                start,
                start,
                args["task_id"],
                args["role"],
                (source, destination),
                (core, pe),
                (None, offset) if publish else (offset, None),
                4,
                "sync",
            )
    if set(starts) != {row["task_id"] for row in plan}:
        raise ValueError("The run calendar and trace must contain the same tasks")
    for task, (start, core, pe) in starts.items():
        append(start, start, task, "Kernel begin", (core, core), (core, pe), (None, None), 0, "kernel")
    for layer, (start, task, core, pe) in inline_starts.items():
        append(start, start, task, "QKV begins", (core, core), (core, pe), (None, None), 0, "kernel", [layer, "QKV"])

    cores = [None] * core_count
    for core in layout["cores"]:
        cores[core["core_id"]] = {name: core[name] for name in ("capacity", "weight_bytes")}
    return {
        "rows": sorted(records, key=lambda row: (row[0], row[1])),
        "categories": categories,
        "plan": plan,
        "cores": cores,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True, help="Complete, single-launch decode directory")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    swimlane = args.output / f"{args.run.name}-communication.json"
    report = Communication(args.run).result(swimlane)
    data = replay_data(args.run, read_json(swimlane), report["timing"]["cores"])
    data["head_owned_qkv"] = report["manifest"].get("head_owned_qkv", False)
    data["qkv_column_cuts"] = report["manifest"].get("qkv_column_cuts", ())
    data["paired_context"] = report["manifest"].get("paired_context", False)
    data["output_column_cuts"] = report["manifest"].get("output_column_cuts", ())
    data["output_context_slices"] = report["manifest"].get("output_context_slices", False)
    data["output_carry_pes"] = output_carry_pes(report["manifest"], 4)
    data["packed_residual"] = report["manifest"].get("packed_residual", False)
    data["shared_hidden_rms"] = report["manifest"].get("shared_hidden_rms", False)
    data["shared_attention_rms"] = report["manifest"].get("shared_attention_rms", False)
    data["down_column_groups"] = report["manifest"].get("down_column_groups", False)
    template = Path(__file__).with_suffix(".html").read_text()
    payload = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    output = args.output / "memory-replay.html"
    output.write_text(template.replace("__DATA__", payload).replace("__TRACE_URL__", escape(swimlane.name, quote=True)))
    print(output.resolve())


if __name__ == "__main__":
    main()
