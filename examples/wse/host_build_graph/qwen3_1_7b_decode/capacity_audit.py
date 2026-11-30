# Copyright (c) PyPTO Contributors.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------
"""Audit the actual 28-layer WSE deployment against the checkpoint, kernel ABI and simulator spec."""

import argparse
import ctypes
import hashlib
import json
import math
import re
import struct
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

from simpler_setup.kernel_compiler import KernelCompiler


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_text())


def intervals(rows, low, high, label):
    previous = low
    for start, end, item in sorted(rows):
        require(previous <= start < end <= high, f"{label}: overlap or out of bounds at {item} [{start},{end})")
        previous = end
    return previous


def header(path):
    with path.open("rb") as handle:
        size = struct.unpack("<Q", handle.read(8))[0]
        return 8 + size, json.loads(handle.read(size))


def digest(path, offset=0, size=None):
    with path.open("rb") as handle:
        handle.seek(offset)
        size = path.stat().st_size - offset if size is None else size
        result = hashlib.sha256()
        while size:
            block = handle.read(min(size, 8 << 20))
            require(block, f"Truncated input {path.name}")
            size -= len(block)
            result.update(block)
    return result.hexdigest()


def checkpoint(root, reference, layout):
    index = read(root / "model.safetensors.index.json")["weight_map"]
    manifest = read(reference / "manifest.json")
    tensors = {}
    for file in sorted(set(index.values())):
        base, metadata = header(root / file)
        require(digest(root / file) == manifest["checkpoint_sha256"][file], f"Checkpoint hash mismatch: {file}")
        for key, t in metadata.items():
            if key == "__metadata__":
                continue
            lo, hi = t["data_offsets"]
            require(t["dtype"] == "BF16" and hi - lo == 2 * math.prod(t["shape"]), f"{key} storage")
            tensors[key] = (t["shape"], root / file, base + lo, hi - lo)
    names = defaultdict(list)
    for core in layout["cores"]:
        for shard in core["weights"]:
            names[shard["name"]].append((core["core_id"], shard))
    require(set(tensors) == set(index) == set(names) | {"lm_head.weight"}, "Incomplete checkpoint deployment")
    embed = tensors["model.embed_tokens.weight"]
    head = tensors["lm_head.weight"]
    require(embed[0] == head[0] and digest(*embed[1:]) == digest(*head[1:]), "Tied output weight differs")
    for name, shards in names.items():
        shape, _, _, size = tensors[name]
        axes = {s["axis"] for _, s in shards}
        require(len(axes) == 1, f"{name} inconsistent split axis")
        axis = axes.pop()
        if axis is None:
            copies = 8 if name.endswith(("q_norm.weight", "k_norm.weight")) else len(layout["cores"])
            require(len({c for c, _ in shards}) == len(shards) == copies, f"{name} duplicate or missing replica")
            require(all(s["bytes"] == size for _, s in shards), f"{name} short replica")
            continue
        cursor = 0
        for _, s in sorted(shards, key=lambda row: row[1]["low"]):
            start, end = s["low"], s["high"]
            require(start == cursor < end <= shape[axis], f"{name} incomplete or duplicate checkpoint shard")
            require(s["bytes"] * shape[axis] == size * (end - start), f"{name} shard size")
            cursor = end
        require(cursor == shape[axis], f"{name} missing tail")
    prefix = reference / "prefix.safetensors"
    base, data = header(prefix)
    ids = data["input_ids"]
    lo, hi = ids["data_offsets"]
    require(ids["shape"] == [511] and ids["dtype"] == "I64", "Prefix IDs")
    require(digest(prefix, base + lo, hi - lo) == manifest["input_ids_sha256"], "Prefix ID hash")
    history = 0
    for name in ("key", "value"):
        t = data[name]
        lo, hi = t["data_offsets"]
        require(t["shape"] == [28, 511, 8, 128] and t["dtype"] == "BF16", f"Prefix {name}")
        require(hi - lo == 2 * math.prod(t["shape"]) and base + hi <= prefix.stat().st_size, "Prefix storage")
        history += hi - lo
    return {
        "files_sha256": manifest["checkpoint_sha256"],
        "tensors_in_checkpoint": len(tensors),
        "deployed_tensor_names": len(names),
        "tied_head_equals_embedding": True,
        "shards_and_replicas": sum(map(len, names.values())),
        "prefix_ids_sha256": manifest["input_ids_sha256"],
        "prefix_tokens": 511,
        "prefix_kv_bytes": history,
        "append_kv_bytes": 2 * 28 * 8 * 128 * 2,
    }


def kernel_layout(layout):
    kernels = Path(__file__).parent / "kernels"
    fields = [f["name"] for f in layout["scratch"] if not f["name"].endswith("_alignment")]
    require(all(re.fullmatch(r"[a-z_][a-z_0-9]*", f) for f in fields), "Unexpected scratch field")
    expressions = {
        "scratch_bytes": "sizeof(Scratch)",
        "metadata_bytes": "sizeof(Metadata)",
        "scratch_offset": "SCRATCH_OFFSET",
        "sync_bytes": "SYNC_BYTES",
        "pes": "PES",
        "tile_count": "gemv::TILE_COUNT",
        "Mat": "gemv::L1_BYTES",
        "Left": "gemv::LEFT_BYTES",
        "Right": "gemv::RIGHT_BYTES",
        "Acc": "gemv::ACC_BYTES",
    }
    # Compile the addresses used by the case's actual TASSIGN calls for both ping-pong slots.
    # Unrecognized addressing expressions fail the audit instead of using an estimated offset.
    assignments = re.findall(r"\bTASSIGN\(\s*(\w+)\s*,\s*([^;)]+)\);", (kernels / "gemv.h").read_text())
    require(
        len(assignments) == 5 and {tile for tile, _ in assignments} == {"wm", "xm", "left", "right", "acc"},
        "Unexpected GEMV Tile assignments",
    )
    for tile, expression in assignments:
        require(re.fullmatch(r"(?:slot|[+*0-9\s])+", expression), "Unknown Tile addressing expression")
        slots = range(2) if tile in ("wm", "xm") else range(1)
        for slot in slots:
            expressions[f"{tile}{slot}"] = re.sub(r"\bslot\b", str(slot), expression)
    expressions["w_bytes"] = "sizeof(Scratch::Panel::weights)"
    expressions["x_bytes"] = "sizeof(Scratch::Panel::input)"
    for name in fields:
        expressions[name + "_offset"] = f"offsetof(Scratch, {name}) + SCRATCH_OFFSET"
        expressions[name + "_bytes"] = f"sizeof(Scratch::{name})"
    code = "\n".join(f"out[{i}] = {expr};" for i, expr in enumerate(expressions.values()))
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp)
        cpp = path / "resources.cpp"
        cpp.write_text(
            '#include "gemv.h"\n#include <cstddef>\nusing namespace qwen;\n'
            'extern "C" void qwen_resources(uint64_t *out) {\n' + code + "\n}\n"
        )
        image = KernelCompiler("wsesim").compile_incore(str(cpp), core_type="", extra_include_dirs=[str(kernels)])
        elf = path / "resources.so"
        elf.write_bytes(image)
        values = (ctypes.c_uint64 * len(expressions))()
        ctypes.CDLL(str(elf)).qwen_resources(values)
    abi = dict(zip(expressions, values))
    for f in layout["scratch"]:
        name = f["name"]
        if name in fields:
            require((f["offset"], f["bytes"]) == (abi[name + "_offset"], abi[name + "_bytes"]), f"Kernel ABI: {name}")
    require(layout["scratch_offset"] == abi["scratch_offset"], "Scratch base differs from kernel")
    require(layout["sync"] == {"offset": 0, "bytes": abi["sync_bytes"]}, "Kernel sync ABI")

    def span(address, width, name):
        return (abi[address], abi[address] + abi[width], name)

    banks = {
        "Mat": [
            span("wm0", "w_bytes", "W0"),
            span("wm1", "w_bytes", "W1"),
            span("xm0", "x_bytes", "X0"),
            span("xm1", "x_bytes", "X1"),
        ],
        "Left": [span("left0", "Left", "A")],
        "Right": [span("right0", "Right", "B")],
        "Acc": [span("acc0", "Acc", "C")],
    }
    for bank, spans in banks.items():
        require(intervals(spans, 0, abi[bank], bank) == abi[bank], f"PTO bank use: {bank}")
    count = sum(map(len, banks.values()))
    total = sum(abi[b] for b in banks)
    require(count == abi["tile_count"], "PTO tile count")
    pes = abi["pes"]
    return abi, {
        "banks_per_pe": banks,
        "slots_per_pe": count,
        "bytes_per_pe": total,
        "slots_per_core": count * pes,
        "bytes_per_core": total * pes,
        "slot_limit_per_core": 256,
        "byte_limit_per_core": 2 << 20,
        "gemv_header_sha256": digest(kernels / "gemv.h"),
    }


def core_placement(layout, abi, hw, reserve):
    cores = []
    capacity = hw["sram_bytes_per_core"]
    app = capacity - reserve
    fields = [(f["offset"], f["offset"] + f["bytes"], f["name"]) for f in layout["scratch"]]
    scratch = abi["scratch_offset"]
    scratch_end = scratch + abi["scratch_bytes"]
    intervals(fields, scratch, scratch_end, "operator scratch")
    require(0 < len(layout["cores"]) <= hw["core_count"], "Core count")
    for cid, c in enumerate(layout["cores"]):
        require(
            (c["core_id"], c["capacity"], c["reserve"], c["application_bytes"]) == (cid, capacity, reserve, app),
            f"Core {cid} capacity",
        )
        require(
            (c["metadata_bytes"], c["scratch_offset"], c["scratch_bytes"])
            == (abi["metadata_bytes"], scratch, abi["scratch_bytes"]),
            f"Core {cid} layout ABI",
        )
        weights = [(w["offset"], w["offset"] + w["bytes"], w["name"]) for w in c["weights"]]
        require(all(s % 64 == 0 for s, _, _ in weights), f"Core {cid} weight alignment")
        weight_end = intervals(weights, abi["metadata_bytes"], scratch, f"Core {cid} weights")
        weight_bytes = sum(e - s for s, e, _ in weights)
        require(
            (weight_end, weight_bytes, len(weights)) == (c["weight_end"], c["weight_bytes"], c["weight_shards"]),
            f"Core {cid} upload totals",
        )
        require((c["host_copy"]["offset"], c["host_copy"]["bytes"]) == (0, weight_end), f"Core {cid} initial image")
        require(scratch_end <= app, f"Core {cid} scratch overlaps reserve")
        cores.append(
            {
                "core_id": cid,
                "weight_shards": len(weights),
                "weight_bytes": weight_bytes,
                "weights_end": weight_end,
                "gap_before_scratch": scratch - weight_end,
                "scratch_end": scratch_end,
                "gap_before_reserve": app - scratch_end,
                "peak_runtime_used": 0,
            }
        )
    return cores


def calendars(run, cores, layout, hw, reserve):
    counts = Counter()
    words_used = set()
    task_layers = {row["task_id"]: row["layer"] for row in read(run / "phase_names.json")}
    layer_rows = Counter()
    sram = read(run / "wse_sram.json")
    cal = read(run / "calendar.json")
    sync = sram["sync_memory"]
    start = hw["kernel_sync_sram_bytes"]
    end = start + hw["calendar_sync_sram_bytes"]
    require(
        (sync["kernel_bytes"], sync["calendar_offset"], sync["bytes"], sync["calendar_bytes"])
        == (start, start, end, end - start),
        "Decode sync SRAM boundary",
    )
    gw = layout["global_kv"]
    require(sram["global_memory"] == {"base": gw["base"], "bytes": gw["window_bytes"]}, "Decode global window")
    words = sync["words"]
    require(words == cal["sync_words"], "Decode calendar descriptor mismatch")
    by_offset = {word["offset"]: word for word in words}
    spans = []
    for word in words:
        pos = word["offset"]
        require(
            pos % 4 == 0 and word["bytes"] == 4 and word["target"] > word["initial"] == 0,
            "Decode calendar word",
        )
        spans.append((pos, pos + 4, word["role"]))
    high = intervals(spans, start, end, "Decode calendar words")
    words_used.update(by_offset)
    by_core = defaultdict(list)
    for section in sram["sections"]:
        cid = section["owner"]
        require(0 <= cid < hw["core_count"], "Decode section owner")
        by_core[cid].append((section["address"], section["address"] + section["bytes"], section["name"]))
        counts[section["name"]] += 1
    require(len(sram["cores"]) == len(cal["pes"]) == hw["core_count"], "Decode physical cores")
    require(all(not rows for core in cal["pes"][len(cores) :] for rows in core), "Decode scheduled an unused core")
    pe_rows = 0
    for cid, c in enumerate(sram["cores"]):
        top = c["base"] + hw["sram_bytes_per_core"]
        require(
            (c["owner"], c["reserve"], c["capacity"], c["runtime_base"])
            == (cid, reserve, hw["sram_bytes_per_core"], top - reserve),
            f"Decode core {cid} reserve",
        )
        used = c["runtime_used"]
        require(0 < used <= reserve, "Decode core {cid} high water")
        intervals(by_core[cid], top - used, top, "Decode Core {cid} runtime")
        require(
            any(s == c["control_address"] and name == "core_control" for s, _, name in by_core[cid]),
            "Control location",
        )
        if cid < len(cores):
            require(c["base"] == layout["cores"][cid]["base"], f"Decode core {cid} base")
            cores[cid]["peak_runtime_used"] = used
        require(len(cal["pes"][cid]) == hw["pe_per_core"], "Calendar PE count")
        for pid, rows in enumerate(cal["pes"][cid]):
            for row in rows:
                require((row["core_id"], row["pe_id"]) == (cid, pid), "Calendar issuer")
                require(all(by_offset.get(w["offset"]) == w for w in row["sync_waits"]), "Undeclared calendar wait")
                layer_rows[task_layers[row["task"]]] += 1
            pe_rows += len(rows)
    require(set(layer_rows) == set(range(28)), "Expected calendar rows for 28 layers")
    return {
        "layers": [{"layer": layer, "pe_calendar_rows": rows} for layer, rows in sorted(layer_rows.items())],
        "submissions": 1,
        "calendar_word_count": len(words),
        "calendar_end_offset": high,
        "pe_calendar_rows": pe_rows,
        "reserve_section_count": len(sram["sections"]),
        "reserve_sections_by_kind": dict(counts),
        "distinct_calendar_word_offsets": len(words_used),
    }


def kernel_sync(run, capacity, archive_pull=False):
    counts = Counter()
    slots = defaultdict(list)
    per_layer = Counter()
    layer_count, core_count, pe_count, width = 28, 36, 4, 4
    roles, remainder = divmod(capacity, layer_count * core_count * pe_count * width)
    require(roles > 0 and not remainder, "Invalid static kernel synchronization layout")
    files = sorted((run / "transfers").glob("sync-core*-pe*.tsv"))
    require(files, "Kernel sync records missing")
    for path in files:
        for line in path.read_text().splitlines():
            beg, end, layer, stage, core, pe, offset, write, value = map(int, line.split())
            require(beg <= end and 0 <= pe < pe_count, "Invalid PE synchronization scope")
            require(path.name == f"sync-core{core}-pe{pe}.tsv", "Kernel sync file and issuer differ")
            require(0 <= offset < capacity and offset % width == 0, "Kernel synchronization offset out of bounds")
            core_group, author = divmod(offset // width, pe_count)
            layer_role, owner = divmod(core_group, core_count)
            role = layer_role % roles
            clears_finished_phase = (
                roles >= 11
                and write
                and value == 0
                and ((stage == 3 and role in (0, 3)) or (stage == 4 and role == 10) or (stage == 7 and role == 12))
            )
            require(
                layer_role // roles == layer and (owner == core or clears_finished_phase),
                "Kernel word accessed by wrong layer or Core",
            )
            require(write in (0, 1) and value in (0, 1) and (write or value), "Unexpected synchronization value")
            if write and value:
                require(author == pe, "Ready word published by wrong PE")
            slots[offset].append((beg, end, pe, write, value))
            per_layer[layer] += 1
            counts["publish" if write and value else "clear" if write else "successful_acquire"] += 1
    require(set(per_layer) == set(range(layer_count)), "Missing kernel sync layer")
    for offset, events in slots.items():
        layer_role, owner = divmod(offset // (width * pe_count), core_count)
        publish = [a for a, _, _, write, val in events if write and val]
        clear = [a for a, _, _, write, val in events if write and not val]
        reads = [(end, pe) for _, end, pe, write, _ in events if not write]
        require(len(publish) == len(clear) == 1, f"Invalid ready/clear lifetime at +{offset:#x}")
        readers = {(owner + layer_role // roles) % pe_count} if layer_role % roles == 11 else set(range(pe_count))
        require(len(reads) == len(readers) and {pe for _, pe in reads} == readers, "Missing or duplicated consumer")
        if archive_pull and layer_role % roles == 12:
            require(
                clear[0] <= publish[0] <= min(end for end, _ in reads),
                "The down-input word must reset before its next publication",
            )
        else:
            require(all(publish[0] <= end <= clear[0] for end, _ in reads), "Kernel word reused before all consumers")
    return {
        "range": [0, capacity],
        "observed_distinct_words": len(slots),
        "observed_max_end": max(slots) + 4,
        "completed_operations": dict(counts),
        "operations_per_layer": dict(sorted(per_layer.items())),
    }


def audit(run, model, reference, spec):
    layout = read(run / "layout.json")
    manifest = read(run / "manifest.json")
    require(
        manifest["layers"] == list(range(28)) and manifest["layer_input"] == "device" and manifest["position"] == 511,
        "Requires a complete 28-layer contiguous device run",
    )
    config = read(spec)
    hw = config["hardware"]
    reserve = config["runtime"]["sram_reserve_bytes_per_core"]
    abi, tiles = kernel_layout(layout)
    cores = core_placement(layout, abi, hw, reserve)
    prove = checkpoint(model, reference, layout)
    kv = layout["global_kv"]
    require(
        kv["offset"] == 0
        and kv["bytes"] == prove["prefix_kv_bytes"] + prove["append_kv_bytes"] <= hw["global_memory_bytes"]
        and kv["window_bytes"] == hw["global_memory_bytes"]
        and kv["host_copy"]["bytes"] == kv["bytes"],
        "Global KV coverage",
    )
    require(kv["axes"] == ["layer", "head", "key_or_value", "time", "dim"], "Global KV layout")
    calendar = calendars(run, cores, layout, hw, reserve)
    sync = kernel_sync(run, abi["sync_bytes"], manifest.get("hidden_input") == "compact_archive_pull")
    require(sync["range"][1] <= hw["kernel_sync_sram_bytes"], "Application and calendar sync overlap")
    return {
        "passed": True,
        "run": run.name,
        "spec": config,
        "checkpoint": prove,
        "kv": {"bytes": kv["bytes"], "capacity": kv["window_bytes"], "axes": kv["axes"]},
        "local_sram": {
            "core_count": len(cores),
            "metadata_bytes": abi["metadata_bytes"],
            "weight_bytes_all_cores": sum(c["weight_bytes"] for c in cores),
            "scratch_offset": abi["scratch_offset"],
            "scratch_bytes": abi["scratch_bytes"],
            "scratch_fields": layout["scratch"],
            "reserve": reserve,
            "cores": cores,
        },
        "calendar": calendar,
        "kernel_sync": sync,
        "pto_tiles": tiles,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--spec", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = audit(args.run, args.model, args.reference, args.spec)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(f"Verified {result['local_sram']['core_count']} cores and {len(result['calendar']['layers'])} calendars")


if __name__ == "__main__":
    main()
