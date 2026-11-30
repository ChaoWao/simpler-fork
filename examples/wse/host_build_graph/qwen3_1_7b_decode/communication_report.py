# Copyright (c) PyPTO Contributors.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------
"""Compare completed Qwen decode transfers and their issuing PE's measured execution intervals."""

import argparse
import csv
import json
from collections import Counter, defaultdict
from html import escape
from pathlib import Path
from string import Template

PRIVATE = 2**64 - 1


def read_json(path):
    return json.loads(path.read_text())


def write_json(path, data):
    with path.open("w") as stream:
        json.dump(data, stream, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def events(run, kind):
    files = sorted((run / "transfers").glob(kind + "-core*-pe*.tsv"))
    if not files:
        raise ValueError(f"missing measured {kind} files in {run}")
    for f in files:
        with f.open() as stream:
            for row in csv.reader(stream, delimiter="\t"):
                yield tuple(map(int, row))


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def owner(core):
    return "Global" if core == -1 else f"Core {core}"


def merge_intervals(intervals):
    spans = []
    for start, end in sorted(intervals):
        if spans and start <= spans[-1][1]:
            spans[-1][1] = max(spans[-1][1], end)
        else:
            spans.append([start, end])
    return spans


def elapsed(spans):
    return sum(e - s for s, e in spans)


def captures(run):
    paths = (
        [run]
        if (run / "chip_swimlane_records.json").exists()
        else sorted(path.parent for path in run.glob("*/chip_swimlane_records.json"))
    )
    require(paths, "Missing chip swimlane")
    for path in paths:
        table = read_json(path / "phase_names.json")
        fallback = int(path.name.split("-")[1]) if path.name.startswith("layer-") else None
        names = {t["task_id"]: (t.get("layer", fallback), t["stage"], t["name"]) for t in table}
        require(
            len(names) == len(table) and all(type(layer) is int and 0 <= layer < 28 for layer, _, _ in names.values()),
            "Each launch must identify every task's actual layer",
        )
        yield path, names, read_json(path / "chip_swimlane_records.json")


def category(stage, src, dst, issuer, mode, attention_rows=False, ffn_rows=False):
    if src == -1:
        return "KV read"
    if dst == -1:
        return "KV append"
    if stage == "ATTENTION":
        return "QKV gather" if issuer == dst else "Context scatter"
    if stage in ("GATHER", "SCATTER_CONTEXT"):
        return "QKV gather" if stage == "GATHER" else "Context scatter"
    if stage == "EMBED":
        return "Embedding broadcast"
    if attention_rows and stage == "O_PROJECT":
        return "Context gather" if issuer == dst else "Attention output shard"
    if ffn_rows and stage == "FFN":
        require(issuer == src, "The FFN shard owner must write the collector")
        return "FFN activation shard"
    if ffn_rows and stage == "DOWN_PROJECT":
        return "FFN input gather" if issuer == dst else "FFN output shard"
    if mode == "compact" and stage in ("O_PROJECT", "DOWN_PROJECT"):
        require(issuer == src, "Expected producer to push its partial sum")
        return "O reduction" if stage == "O_PROJECT" else "Down reduction"
    if mode == "compact" and stage in ("REDUCE_O", "REDUCE_DOWN"):
        require(issuer == src, "Compact reduction root should read partial sums locally")
    if mode in ("placed", "compact") and stage in ("REDUCE_O", "REDUCE_DOWN") and issuer == src:
        return "Attention residual broadcast" if stage == "REDUCE_O" else "Hidden broadcast"
    if stage in ("REDUCE_O", "REDUCE_DOWN"):
        return "O reduction" if stage == "REDUCE_O" else "Down reduction"
    if stage in ("DISTRIBUTE_O", "DISTRIBUTE_DOWN"):
        return "Attention residual broadcast" if stage == "DISTRIBUTE_O" else "Hidden broadcast"
    if stage == "GREEDY":
        return "Candidate gather"
    raise ValueError(f"Unclassified completed transfer in {stage}: {src} → {dst} issued by {issuer}")


class Communication:
    def __init__(self, run):
        self.run = run
        self.manifest = read_json(run / "manifest.json")
        require(
            self.manifest["layers"] == list(range(28)) and self.manifest["layer_input"] == "device",
            "Full device decode required",
        )
        layout = read_json(run / "layout.json")
        self.placement = layout["cores"]
        self.deployed_cores = len(layout["cores"])
        self.cap = {c["core_id"]: c["application_bytes"] for c in layout["cores"]}
        self.cap[-1] = layout["global_kv"]["window_bytes"]
        self.records = []
        self.origin = None
        self.windows = {}
        self.execution_cores = defaultdict(set)
        self.scratch = {r["name"]: r for r in layout["scratch"]}
        self.mailboxes = defaultdict(list)
        self.root_bounds = {}
        self.mailbox_writes = Counter()
        self.layer_spans = defaultdict(list)
        self.launch_spans = []
        self.stats = defaultdict(Counter)
        self.samples = {}
        self.sync = Counter()
        self.links = Counter()
        self.flows = 0

    def add(self, when, core, pe, name, kind, args, phase="i", **kwargs):
        # Keep integer ns until serialization with a single origin across the entire run.
        self.records.append(
            {
                "ph": phase,
                "name": name,
                "cat": kind,
                "pid": 1,
                "tid": 1 + core * self.pes + pe,
                "ts": (when - self.origin) / 1000,
                "args": args,
                **({"s": "t"} if phase == "i" else {}),
                **kwargs,
            }
        )

    def edge(self, source, dest, name):
        # The source and destination carry actual issuer identities and timestamps.
        if source[0] > dest[0]:
            self.sync["timestamp_inversions_without_edge"] += 1
            return
        self.flows += 1
        for point, phase in ((source, "s"), (dest, "f")):
            t, core, pe, args = point
            self.add(
                t,
                core,
                pe,
                name,
                "qwen.dependency",
                args,
                phase,
                id=self.flows,
                **({"bp": "e"} if phase == "f" else {}),
            )

    def calendars(self):
        for path, names, raw in captures(self.run):
            self.pes = raw["metadata"]["pes_per_core"]
            self.cores = raw["metadata"]["core_count"]
            require(raw["metadata"]["device_clock_domain"] == "host_monotonic_ns", "Unrecognized timestamp domain")
            times = [r["monotonic_ns"] for r in raw["pe_records"]]
            if self.origin is None:
                self.origin = min(times)
            bounds = {}
            for r in raw["pe_records"]:
                if r["kind"] not in ("KERNEL_BEGIN", "KERNEL_END"):
                    continue
                layer, stage, name = names[r["task_id"]]
                core, pe = r["core_id"], r["pe_id"]
                require(0 <= core < self.cores and 0 <= pe < self.pes, "Unexpected issuing PE")
                key = (layer, stage, core, pe)
                pair = bounds.setdefault(key, [None, None, r["task_id"], name])
                i = int(r["kind"] == "KERNEL_END")
                require(pair[i] is None, "Duplicate kernel boundary")
                pair[i] = r["monotonic_ns"]
            for key, (start, end, task, name) in bounds.items():
                layer, stage, core, pe = key
                require(
                    start is not None and end is not None and start <= end and key not in self.windows,
                    f"Unpaired or duplicated PE invocation: {key}",
                )
                self.layer_spans[layer].append((start, end))
                self.windows[key] = (start, end, task, name)
                self.execution_cores[layer, name].add(core)
                if name in ("DISTRIBUTE_O", "DISTRIBUTE_DOWN", "REDUCE_O", "REDUCE_DOWN"):
                    self.root_bounds[layer, name, core, pe] = (start, end)
                self.add(
                    start,
                    core,
                    pe,
                    f"L{layer:02} · {name}",
                    "wse.kernel",
                    {"layer": layer, "stage": stage, "task_id": task, "core_id": core, "pe_id": pe},
                    "X",
                    dur=(end - start) / 1000,
                )
            self.launch_spans.append(
                {
                    "directory": path.name,
                    "start_ns": min(x[0] for x in bounds.values()),
                    "end_ns": max(x[1] for x in bounds.values()),
                    "tasks": len(names),
                }
            )
            self.predecessors(raw, names)
        require(set(self.layer_spans) == set(range(28)), "Missing a decoder layer")

    def predecessors(self, raw, names):
        # For readability show one witnessed consumer per declared predecessor relationship.
        # Every successful check is counted; a declared dependency alone never creates an arrow.
        words = raw.get("calendar_sync", [])
        publishers = {}
        for r in words:
            if r["role"] == "completion" and r["operation"] == "add" and r["previous"] < r["target"] == r["value"]:
                key = (r["offset"], r["target"])
                require(key not in publishers, "Ambiguous calendar release")
                publishers[key] = r
        waits = {t["task_id"]: t["waits"] for t in raw["tasks"]}
        seen = set()
        for r in sorted(words, key=lambda item: item["monotonic_ns"]):
            if r["role"] != "predecessor" or r["operation"] != "load" or r["value"] != r["target"]:
                continue
            self.sync["calendar_successful_checks"] += 1
            pub = publishers.get((r["offset"], r["target"]))
            if pub is None:
                continue
            src = pub["task_id"]
            dst = r["task_id"]
            require(src in waits[dst], "Observed predecessor word differs from dependency list")
            if (src, dst) in seen or pub["monotonic_ns"] > r["monotonic_ns"]:
                continue
            seen.add((src, dst))
            points = []
            for row, role in ((pub, "Calendar completed"), (r, "Predecessor observed")):
                layer, stage, name = names[row["task_id"]]
                args = {
                    "layer": layer,
                    "stage": name,
                    "task_id": row["task_id"],
                    "sync_offset": row["offset"],
                    "target": row["target"],
                    "value": row["value"],
                    "role": row["role"],
                    "seq": row["seq"],
                }
                point = (row["monotonic_ns"], row["core_id"], row["pe_id"], args)
                self.add(*point[:3], role, "wse.calendar.sync", args)
                points.append(point)
            self.edge(*points, "Calendar predecessor")
        self.sync["calendar_edges"] += len(seen)

    def window(self, beg, end, layer, stage, core, pe):
        a, b, task, name = self.windows[layer, stage, core, pe]
        require(a <= beg <= end <= b, f"Access outside PE kernel: L{layer} {name} C{core} PE{pe}")
        return task, name

    def check_mailbox(self, layer, stage, core, pe, dst, offset, size, beg, end):
        layout = self.scratch["reduction_inbox"]
        slot_bytes, rest = divmod(layout["bytes"], 52 * self.pes)
        require(rest == 0 and slot_bytes == 2064, "Unexpected compact reduction inbox geometry")
        slot, misalignment = divmod(offset - layout["offset"], slot_bytes)
        require(
            misalignment == 0 and 0 <= slot < 52 * self.pes and slot % self.pes == pe and 0 < size <= slot_bytes,
            "Partial sum crosses its assigned inbox slot",
        )
        consumer = "REDUCE_O" if stage == "O_PROJECT" else "REDUCE_DOWN"
        require(self.execution_cores[layer, consumer] == {dst}, "Partial sum missed the actual reduction core")
        consumer_begin, consumer_end = self.root_bounds[layer, consumer, dst, pe]
        require(end <= consumer_begin, "Reduction PE started before inbox push completed")
        self.mailboxes[dst, slot].append((beg, consumer_end, layer, stage, core))
        self.mailbox_writes[layer, stage] += 1

    def ffn_weight_shards(self):
        shards = {}
        rows = {}
        for placement in self.placement:
            core = placement["core_id"]
            for weight in placement["weights"]:
                names = weight["name"].split(".")
                if len(names) != 6 or names[3] != "mlp":
                    continue
                target = {"gate_proj": shards, "down_proj": rows}.get(names[4])
                if target is not None:
                    target[int(names[2]), core] = weight["low"], weight["high"]
        return shards, rows

    def ffn_payload(self, low, high, pe, gather):
        if "ffn_archive" in self.scratch:
            archive = self.scratch["ffn_archive"]
            raw = self.scratch["ffn_input"]
            recs = raw["bytes"] // 64
            record = archive["bytes"] // recs
            offset = archive["offset"] + low // 32 * record
            packet = self.scratch["hidden_packet"]
            staging = packet["offset"] + pe * (packet["bytes"] // self.pes)
            size = (high - low) // 32 * record
            return (offset, staging, size) if gather else (staging, offset, size)
        offset = self.scratch["ffn_input"]["offset"] + low * 2
        source = offset if gather else self.scratch["ffn"]["offset"]
        return source, offset, (high - low) * 2

    def ffn_paths(self):
        shards, rows = self.ffn_weight_shards()
        kernel_begins = {}
        for (layer, _, _, _), (start, _, _, name) in self.windows.items():
            key = layer, name
            kernel_begins[key] = min(start, kernel_begins.get(key, start))

        collector_width = self.deployed_cores // self.pes
        output = self.scratch["output_shard"]
        lane_bytes = output["bytes"] // self.pes
        archive = self.scratch.get("hidden_archive")
        hidden = self.scratch["hidden"]
        packet = self.scratch["hidden_packet"]
        layer_count = len(self.manifest["layers"])
        expected = {}
        for layer in self.manifest["layers"]:
            down_start = kernel_begins[layer, "DOWN_PROJECT"]
            groups = list(range(0, self.deployed_cores, collector_width))
            collectors = groups
            if "hidden_archive_cores" in self.manifest:
                owners = self.execution_cores[layer, "DOWN_PROJECT"]
                collectors = [min(c for c in owners if begin <= c < begin + collector_width) for begin in groups]
            if archive:
                archive_owners = self.manifest.get("hidden_archive_cores")
                sink = archive_owners[layer] if archive_owners else (4 * layer + layer % 4) % self.deployed_cores
                next_layer, next_stage = (layer + 1, "QKV") if layer + 1 < layer_count else (layer, "VOCAB")
                assembly_start = kernel_begins[next_layer, next_stage]
                layer_bytes = archive["bytes"] // layer_count
                bytes_per_lane = layer_bytes // self.pes
                bytes_per_shard = layer_bytes // (hidden["bytes"] // lane_bytes)
                archive_start = archive["offset"] + layer * layer_bytes
                for c in self.execution_cores[next_layer, next_stage] - {sink}:
                    for pe in range(self.pes):
                        expected[
                            next_layer,
                            "Hidden archive read",
                            sink,
                            c,
                            pe,
                            archive_start + pe * bytes_per_lane,
                            packet["offset"] + pe * (packet["bytes"] // self.pes),
                            bytes_per_lane,
                        ] = 2**64 - 1
            else:
                assembly_start = kernel_begins[layer, "DISTRIBUTE_DOWN"]
                (sink,) = self.execution_cores[layer, "DISTRIBUTE_DOWN"]
            for src in range(self.deployed_cores):
                collector = collectors[src // collector_width]
                if src != collector:
                    low, high = shards[layer, src]
                    pe = (src + layer) % self.pes
                    expected[
                        (
                            layer,
                            "FFN activation shard",
                            src,
                            collector,
                            pe,
                            *self.ffn_payload(low, high, pe, gather=False),
                        )
                    ] = down_start

            for core in self.execution_cores[layer, "DOWN_PROJECT"]:
                low, high = rows[layer, core]
                require((high - low) * 2 == output["bytes"], "Unexpected down-projection shard width")
                for pe in range(self.pes):
                    collector = collectors[pe]
                    if collector != core:
                        begin = shards[layer, groups[pe]][0]
                        end = shards[layer, groups[pe] + collector_width - 1][1]
                        expected[
                            (
                                layer,
                                "FFN input gather",
                                collector,
                                core,
                                pe,
                                *self.ffn_payload(begin, end, pe, gather=True),
                            )
                        ] = assembly_start
                    if core != sink:
                        offset = pe * lane_bytes
                        if archive:
                            row = low * 2 + offset
                            expected[
                                layer,
                                "FFN output shard",
                                core,
                                sink,
                                pe,
                                packet["offset"] + pe * (packet["bytes"] // self.pes),
                                archive_start + row // lane_bytes * bytes_per_shard,
                                bytes_per_shard,
                            ] = assembly_start
                            continue
                        expected[
                            layer,
                            "FFN output shard",
                            core,
                            sink,
                            pe,
                            output["offset"] + offset,
                            hidden["offset"] + low * 2 + offset,
                            lane_bytes,
                        ] = assembly_start
        return expected

    def contains(self, field, offset, size):
        window = self.scratch[field]
        return window["offset"] <= offset and offset + size <= window["offset"] + window["bytes"]

    def attention_archive_paths(self, archive):
        packet = self.scratch["hidden_packet"]
        lanes = archive["bytes"] // self.pes
        rows_per_lane = self.scratch["after_attention"]["bytes"] // self.pes
        bytes_per_shard = self.scratch["output_shard"]["bytes"] // self.pes
        record = lanes // (rows_per_lane // bytes_per_shard)
        gate_begin = {}
        for (layer, _, _, _), (start, _, _, phase) in self.windows.items():
            if phase == "FFN":
                gate_begin[layer] = min(start, gate_begin.get(layer, start))

        expected = {}
        for layer in self.manifest["layers"]:
            root = (4 * layer + layer % 4) % self.deployed_cores
            for core in self.execution_cores[layer, "O_PROJECT"] - {root}:
                rank = (core - root) % self.deployed_cores
                for pe in range(self.pes):
                    row = rank // 2 * self.pes + pe
                    expected[
                        layer,
                        "Attention archive shard",
                        core,
                        root,
                        pe,
                        packet["offset"] + pe * (packet["bytes"] // self.pes),
                        archive["offset"] + row * record,
                        record,
                    ] = gate_begin[layer]
            for core in self.execution_cores[layer, "FFN"] - {root}:
                for pe in range(self.pes):
                    expected[
                        layer,
                        "Attention archive read",
                        root,
                        core,
                        pe,
                        archive["offset"] + pe * lanes,
                        packet["offset"] + pe * (packet["bytes"] // self.pes),
                        lanes,
                    ] = 2**64 - 1
        return expected

    def transfer_category(self, stage, src, dst, core, source_offset, destination_offset, size):
        if "attention_archive" in self.scratch:
            if stage == "FFN" and core == dst:
                if self.contains("attention_archive", source_offset, size):
                    return "Attention archive read"
                require(self.contains("attention_fallback", source_offset, size), "Invalid attention archive source")
                return "Attention fallback read"
            if stage == "O_PROJECT" and core == src:
                if self.contains("attention_archive", destination_offset, size):
                    return "Attention archive shard"
                require(
                    self.contains("attention_fallback", destination_offset, size), "Invalid attention archive target"
                )
                return "Attention output fallback"
        if "ffn_archive" in self.scratch:
            if stage == "FFN" and core == src and self.contains("ffn_input", destination_offset, size):
                return "FFN activation fallback"
            if stage == "DOWN_PROJECT" and core == dst and self.contains("ffn_input", source_offset, size):
                return "FFN input fallback read"
        if "hidden_fallback" in self.scratch:
            if stage in ("QKV", "VOCAB"):
                return (
                    "Hidden fallback read"
                    if self.contains("hidden_fallback", source_offset, size)
                    else "Hidden archive read"
                )
            if stage == "DOWN_PROJECT" and dst != core and self.contains("hidden_fallback", destination_offset, size):
                return "FFN output fallback"
        return category(
            stage,
            src,
            dst,
            core,
            self.manifest["mode"],
            self.manifest.get("attention_output") == "row_sharded",
            self.manifest.get("ffn_output") == "row_sharded",
        )

    def transfers(self):
        mode = self.manifest["mode"]
        attention_rows = self.manifest.get("attention_output") == "row_sharded"
        ffn_rows = self.manifest.get("ffn_output") == "row_sharded"
        ffn_paths = self.ffn_paths() if ffn_rows else {}
        attention_archive = self.scratch.get("attention_archive")
        if attention_archive:
            ffn_paths.update(self.attention_archive_paths(attention_archive))
        for beg, end, layer, stage, core, pe, src, so, dst, do, n in events(self.run, "transfer"):
            task, name = self.window(beg, end, layer, stage, core, pe)
            require(n > 0 and src != dst and core in (src, dst), "Transfer endpoints or issuer")
            for cid, offset in ((src, so), (dst, do)):
                require(
                    cid in self.cap and (offset == PRIVATE and cid == core or 0 <= offset <= self.cap[cid] - n),
                    "Transfer crosses an application window",
                )
            group = self.transfer_category(name, src, dst, core, so, do, n)
            if mode == "compact" and group in ("O reduction", "Down reduction"):
                self.check_mailbox(layer, name, core, pe, dst, do, n, beg, end)
            if group in (
                "FFN activation shard",
                "FFN input gather",
                "FFN output shard",
                "Hidden archive read",
                "Attention archive shard",
                "Attention archive read",
            ):
                deadline = ffn_paths.pop((layer, group, src, dst, pe, so, do, n), None)
                require(deadline is not None and end <= deadline, f"Invalid or late {group} at layer {layer}")
            if group == "Attention output shard":
                layout = self.scratch["after_attention"]
                sink = "DISTRIBUTE_O" if (layer, "DISTRIBUTE_O") in self.execution_cores else "REDUCE_O"
                require(
                    layout["offset"] <= do <= layout["offset"] + layout["bytes"] - n,
                    "Output shard misses the residual allocation",
                )
                require(self.execution_cores[layer, sink] == {dst}, "Output shard missed the assembly core")
                require(
                    end <= self.root_bounds[layer, sink, dst, pe][0],
                    "Residual distribution started before the output shard arrived",
                )
            operation = "read" if core == dst else "write"
            access = ("global " if -1 in (src, dst) else "remote ") + operation
            totals = self.stats[layer, group, access]
            totals["bytes"] += n
            totals["count"] += 1
            self.links[group, src, dst] += n
            args = {
                "category": group,
                "operation": access,
                "layer": layer,
                "stage": name,
                "task_id": task,
                "source": owner(src),
                "destination": owner(dst),
                "core_id": core,
                "pe_id": pe,
                "payload_bytes": n,
                "source_offset": None if so == PRIVATE else so,
                "destination_offset": None if do == PRIVATE else do,
                "destination_space": "PE temporary" if do == PRIVATE else owner(dst),
            }
            if layer == 0 and n > self.samples.get(group, {}).get("payload_bytes", 0):
                self.samples[group] = {**args, "start_ns": beg, "end_ns": end}
            self.add(
                beg,
                core,
                pe,
                f"{group} · {owner(src)} → {owner(dst)} · {n:,} B",
                "qwen.transfer",
                args,
                "X",
                dur=(end - beg) / 1000,
            )

        for key, lifetimes in self.mailboxes.items():
            previous_end = 0
            for begin, consumer_end, layer, stage, core in sorted(lifetimes):
                require(
                    previous_end <= begin,
                    f"Inbox slot {key} overwritten before consumption in L{layer} {stage} Core {core}",
                )
                previous_end = consumer_end
        if mode == "compact":
            expected = 28 * (2 - attention_rows - ffn_rows)
            require(len(self.mailbox_writes) == expected, "Missing projection inbox pushes in a decoder layer")
        require(not ffn_paths, "Missing completed projection shard transfers")

    def kernel_sync(self):
        # Software instrumentation provides the actual store or successful polling interval.
        # Match a nonzero value only if exactly one same-run publication can explain it.
        roles = ["QKV RMS partial", "FFN RMS partial", "Vocabulary RMS partial"]
        placed = self.manifest["mode"] in ("placed", "compact")
        if placed:
            roles += [
                "QKV norm ready",
                "FFN norm ready",
                "Vocabulary norm ready",
                "QKV input ready",
                "Rotary and KV ready",
                "Scores ready",
                "Weighted value ready",
            ]
        if self.manifest.get("attention_output") == "row_sharded":
            roles.append("Context ready on output core")
        if self.manifest.get("ffn_output") == "row_sharded":
            roles.extend(("Gate/up shard ready for collector", "Down input ready on output core"))
        total = read_json(self.run / "layout.json")["sync"]["bytes"]
        signals = defaultdict(list)
        released = 0
        for beg, end, layer, stage, core, pe, offset, store, value in events(self.run, "sync"):
            task, name = self.window(beg, end, layer, stage, core, pe)
            require(offset % 4 == 0 and 0 <= offset <= total - 4 and store in (0, 1), "Outside kernel sync allocation")
            word = offset // 4
            region, wcore = divmod(word // self.pes, self.deployed_cores)
            wlayer, role = divmod(region, len(roles))
            clears_finished_phase = (
                store
                and value == 0
                and (
                    (name == "O_PROJECT" and role in (0, 3))
                    or (name in ("DISTRIBUTE_O", "REDUCE_O") and role == 10)
                    or (name == "DISTRIBUTE_DOWN" and role == 12)
                )
            )
            require(
                wlayer == layer and (wcore == core or clears_finished_phase),
                "Synchronization issuer differs from application word owner",
            )
            if store and value != 0:
                require(word % self.pes == pe, "Publisher PE differs from allocated word")
            op = "clear" if store and value == 0 else "publish" if store else "acquire"
            self.sync["kernel_" + op] += 1
            if value != 0:
                signals[layer, offset, value].append((beg, end, core, pe, op, name, task, roles[role]))
        for (layer, off, value), rows in signals.items():
            pubs = [r for r in rows if r[4] == "publish"]
            loads = [r for r in rows if r[4] == "acquire"]
            if len(pubs) != 1:
                self.sync["ambiguous_kernel_words"] += 1
                continue
            pub = pubs[0]
            # The trace remains readable with one witnessed cross-PE reader per address.
            consumers = [r for r in loads if r[2:4] != pub[2:4] and pub[1] <= r[1]]
            if not consumers:
                self.sync["kernel_words_without_ordered_cross_pe_consumer"] += 1
                continue
            consumer = min(consumers, key=lambda r: r[1])
            points = []
            for r in (pub, consumer):
                beg, end, core, pe, op, stage, task, role = r
                args = {
                    "layer": layer,
                    "stage": stage,
                    "task_id": task,
                    "sync_offset": off,
                    "value": value,
                    "semantic": role,
                    "operation": op,
                    "interval_start_ns": beg,
                    "interval_end_ns": end,
                }
                self.add(end, core, pe, f"{role} · {op}", "qwen.kernel.sync", args)
                points.append((end, core, pe, args))
            self.edge(*points, "Kernel sync word")
            released += 1
        self.sync["kernel_edges"] = released

    def result(self, trace_path):
        self.calendars()
        self.transfers()
        self.kernel_sync()
        per_layer = {layer: merge_intervals(spans) for layer, spans in self.layer_spans.items()}
        all_spans = merge_intervals(s for spans in per_layer.values() for s in spans)
        start, end = all_spans[0][0], all_spans[-1][1]
        wall = end - start
        union = elapsed(all_spans)
        layer_envelopes = merge_intervals((spans[0][0], spans[-1][1]) for spans in per_layer.values())
        pe_time = sum(elapsed(spans) for spans in self.layer_spans.values())
        qkv, attention = defaultdict(list), defaultdict(list)
        for (layer, _, _, _), (begin, end_ns, _, name) in self.windows.items():
            if name == "QKV":
                qkv[layer].append((begin, end_ns))
            if name == "ATTENTION":
                attention[layer].append((begin, end_ns))
        overlaps = {}
        for layer in qkv.keys() & attention.keys():
            projection_ns = elapsed(merge_intervals(qkv[layer]))
            attention_ns = elapsed(merge_intervals(attention[layer]))
            union_ns = elapsed(merge_intervals(qkv[layer] + attention[layer]))
            overlaps[layer] = projection_ns + attention_ns - union_ns
        timing = {
            "first_kernel_ns": start,
            "last_kernel_ns": end,
            "elapsed_ns": wall,
            "any_kernel_ns": union,
            "no_kernel_ns": wall - union,
            "between_layer_envelopes_ns": wall - elapsed(layer_envelopes),
            "inside_layer_envelopes_without_kernel_ns": elapsed(layer_envelopes) - union,
            "occupied_pe_ns": pe_time,
            "available_pe_ns": wall * self.cores * self.pes,
            "calls": len(self.windows),
            "cores": self.cores,
            "pes_per_core": self.pes,
            "qkv_attention_overlap_ns": sum(overlaps.values()),
            "layers_with_qkv_attention_overlap": sum(overlap > 0 for overlap in overlaps.values()),
            "per_layer": [
                {"layer": layer, "first_ns": spans[0][0], "last_ns": spans[-1][1], "any_kernel_ns": elapsed(spans)}
                for layer, spans in sorted(per_layer.items())
            ],
        }
        tracks = [
            {
                "ph": "M",
                "pid": 1,
                "name": "process_name",
                "args": {"name": self.run.name + " · PE execution and communication"},
            }
        ]
        for c in range(self.cores):
            for p in range(self.pes):
                tid = c * self.pes + p + 1
                tracks.extend(
                    [
                        {
                            "ph": "M",
                            "pid": 1,
                            "tid": tid,
                            "name": "thread_name",
                            "args": {"name": f"Core {c} / PE {p}"},
                        },
                        {"ph": "M", "pid": 1, "tid": tid, "name": "thread_sort_index", "args": {"sort_index": tid}},
                    ]
                )
        write_json(
            trace_path,
            {
                "traceEvents": tracks + self.records,
                "displayTimeUnit": "ns",
                "metadata": {
                    "clock": "CLOCK_MONOTONIC",
                    "timeline_origin_ns": self.origin,
                    "run": self.run.name,
                    "payload": "completed software copies",
                },
            },
        )
        rows = [
            {"layer": layer, "category": cat, "operation": op, **v}
            for (layer, cat, op), v in sorted(self.stats.items())
        ]
        by_cat = defaultdict(Counter)
        for (layer, cat, op), v in self.stats.items():
            by_cat[cat].update(v)
        return {
            "directory": self.run.name,
            "manifest": self.manifest,
            "timing": timing,
            "launches": self.launch_spans,
            "trace": trace_path.name,
            "layer0_examples": self.samples,
            "reduction_inbox": {
                "verified_writes": sum(self.mailbox_writes.values()),
                "physical_slots_touched": len(self.mailboxes),
                "by_layer_stage": [
                    {"layer": layer, "stage": stage, "writes": n}
                    for (layer, stage), n in sorted(self.mailbox_writes.items())
                ],
            },
            "by_category": dict(by_cat),
            "by_layer_category": rows,
            "sync": dict(self.sync),
            "links": [
                {"category": g, "source": s, "destination": d, "bytes": n}
                for (g, s, d), n in sorted(self.links.items())
            ],
        }


def summary(before, after):
    def n(x):
        return f"{x:,}"

    def diff(x):
        return f"{x:+,}"

    def seconds(x):
        return f"{x / 1e9:.6f} s"

    def rows(values):
        return "".join("<tr>" + "".join(f"<td>{escape(str(v))}</td>" for v in row) + "</tr>" for row in values)

    def table(headers, data):
        return (
            "<table><thead><tr>"
            + "".join(f"<th>{escape(h)}</th>" for h in headers)
            + "</tr></thead><tbody>"
            + rows(data)
            + "</tbody></table>"
        )

    def totals(run, layer=None, remote=False):
        result = Counter()
        for r in run["by_layer_category"]:
            if (layer is None or r["layer"] == layer) and (not remote or r["operation"].startswith("remote")):
                result.update({k: r[k] for k in ("count", "bytes")})
        return result

    groups = sorted(set(before["by_category"]) | set(after["by_category"]))
    categories = []
    for g in groups:
        a = before["by_category"].get(g, Counter())
        b = after["by_category"].get(g, Counter())
        categories.append(
            (g, n(a["bytes"]), n(b["bytes"]), diff(b["bytes"] - a["bytes"]), n(a["count"]), n(b["count"]))
        )

    def metric(label, a, b):
        return label, seconds(a), seconds(b)

    times = [
        metric(label, before["timing"][key], after["timing"][key])
        for label, key in [
            ("First kernel start to last kernel end", "elapsed_ns"),
            ("At least one PE in a kernel", "any_kernel_ns"),
            ("All PEs outside kernels", "no_kernel_ns"),
            ("Gaps between layer envelopes", "between_layer_envelopes_ns"),
            ("Gaps inside layer envelopes", "inside_layer_envelopes_without_kernel_ns"),
            ("Overlap of QKV and attention", "qkv_attention_overlap_ns"),
        ]
    ]

    def occupancy(run):
        return f"{run['timing']['occupied_pe_ns'] / run['timing']['available_pe_ns']:.2%}"

    times.append(("Percent of all PE time spent inside kernels", occupancy(before), occupancy(after)))
    times.append(
        (
            "Layers with QKV and attention overlap",
            n(before["timing"]["layers_with_qkv_attention_overlap"]),
            n(after["timing"]["layers_with_qkv_attention_overlap"]),
        )
    )
    times.append(("Device launches", n(len(before["launches"])), n(len(after["launches"]))))
    times.append(("PE kernel calls", n(before["timing"]["calls"]), n(after["timing"]["calls"])))
    layers = []
    for i in range(28):
        a, b = [totals(x, i, True) for x in (before, after)]
        layers.append((i, n(a["bytes"]), n(b["bytes"]), diff(b["bytes"] - a["bytes"]), n(a["count"]), n(b["count"])))
    example = max(
        groups,
        key=lambda g: abs(
            before["by_category"].get(g, Counter())["bytes"] - after["by_category"].get(g, Counter())["bytes"]
        ),
    )
    a, b = (totals(x, remote=True) for x in (before, after))
    change = b["bytes"] - a["bytes"]
    hdr = ("Transfer category", "Before (B)", "After (B)", "Delta (B)", "Before (copies)", "After (copies)")

    def row_detail(i):
        def val(x, g):
            r = [v for v in x["by_layer_category"] if v["layer"] == i and v["category"] == g]
            return (sum(v["bytes"] for v in r), sum(v["count"] for v in r))

        raw = []
        for g in groups:
            ab, ac = val(before, g)
            bb, bc = val(after, g)
            if ac or bc:
                raw.append((g, n(ab), n(bb), diff(bb - ab), n(ac), n(bc)))
        return f"<details><summary>Layer {i} transfer categories</summary>{table(hdr, raw)}</details>"

    def witness(x):
        sync = x["sync"]
        return (
            x["directory"],
            n(sync.get("calendar_successful_checks", 0)),
            n(sync.get("calendar_edges", 0)),
            n(sync.get("kernel_publish", 0)),
            n(sync.get("kernel_acquire", 0)),
            n(sync.get("kernel_clear", 0)),
            n(sync.get("kernel_edges", 0)),
        )

    def concrete_examples(run):
        out = []
        for group in (
            "QKV gather",
            "Context scatter",
            "Context gather",
            "O reduction",
            "Attention output shard",
            "Attention residual broadcast",
            "FFN activation shard",
            "FFN input gather",
            "FFN output shard",
            "Hidden archive read",
        ):
            record = run["layer0_examples"].get(group)
            if record:
                out.append(
                    (
                        group,
                        record["stage"],
                        f"Core {record['core_id']} / PE {record['pe_id']}",
                        record["operation"],
                        f"{record['source']} → {record['destination']}",
                        n(record["payload_bytes"]),
                    )
                )
        return out

    template = Template(Path(__file__).with_suffix(".html").read_text())
    return template.substitute(
        before_bytes=n(a["bytes"]),
        after_bytes=n(b["bytes"]),
        change=diff(change),
        before_count=n(a["count"]),
        after_count=n(b["count"]),
        largest_change=escape(example),
        before_trace=before["trace"],
        after_trace=after["trace"],
        categories=table(hdr, categories),
        inbox_note=(
            f"Verified {n(after['reduction_inbox']['verified_writes'])} partial-sum writes. "
            "Each write reached the assigned slot before reduction. Slots were reused after the consumer finished."
            if after["reduction_inbox"]["verified_writes"]
            else ""
        ),
        examples=table(("Transfer category", "Task", "Issuer", "Access", "Path", "B"), concrete_examples(after)),
        times=table(("Elapsed time", "Before", "After"), times),
        sync=table(
            (
                "Run",
                "Calendar checks",
                "Dependency flows",
                "Kernel publications",
                "Kernel acquires",
                "Kernel clears",
                "Kernel sync flows",
            ),
            [witness(before), witness(after)],
        ),
        layers=table(("Layer", "Before (B)", "After (B)", "Delta (B)", "Before (copies)", "After (copies)"), layers),
        details="".join(row_detail(i) for i in range(28)),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", type=Path, required=True)
    parser.add_argument("--after", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    options = parser.parse_args()
    options.output.mkdir(parents=True, exist_ok=True)
    a, b = [
        Communication(run).result(options.output / f"{run.name}-communication.json")
        for run in (options.before, options.after)
    ]
    for field in ("model", "case", "token_id", "position", "layers", "greedy"):
        require(a["manifest"][field] == b["manifest"][field], f"Cannot compare different {field}")
    write_json(options.output / "communication.json", {"before": a, "after": b})
    (options.output / "communication.html").write_text(summary(a, b))


if __name__ == "__main__":
    main()
