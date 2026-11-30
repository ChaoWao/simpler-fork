# Copyright (c) PyPTO Contributors.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------
"""Static Gate/up row ownership and residual intervals for Qwen TP36."""

GATE_COLUMN_SPLIT = 888
GATE_PART_DONE = 27
GATE_CARRY_READY = 28
FFN_NORM_READY = 4
CORES = 36
PES = 4
HIDDEN = 2048
LANE_ROWS = HIDDEN // PES
FFN_SPILL_BYTES = 12 * 65
FFN_SPILL_TAG = 1 << 31


def ffn_widths(layer):
    return [192 if (c - 12 * layer) % CORES < 12 else 160 for c in range(CORES)]


def ffn_row_bounds(layer):
    boundaries = [0]
    for width in ffn_widths(layer):
        boundaries.append(boundaries[-1] + width)
    return boundaries


def down_lane_core(layer, lane):
    root = (4 * layer + layer % 4) % CORES
    return (root + 25 + 2 * lane) % CORES


def gate_partners(layer):
    # Each nine-core band contains one rotating singleton and four contiguous pairs.
    layout = ((0, 3, 1), (3, 4, 0), (1, 4, 1), (3, 1, 1))
    owners = [down_lane_core(layer, lane) for lane in range(PES)]
    first_lanes = (GATE_COLUMN_SPLIT + LANE_ROWS // 2) // LANE_ROWS
    first_owners, last_owners = owners[:first_lanes], owners[first_lanes:]
    partners = [0] * CORES
    for band, (shift, step, direction) in enumerate(layout):
        start = band * 9
        singleton = start + 2 * ((shift + step * layer) % 5)
        pairs = [core for core in range(start, start + 9) if core != singleton]
        for a, b in zip(pairs[::2], pairs[1::2], strict=True):
            if a in first_owners or b in last_owners:
                low, high = a, b
            elif b in first_owners or a in last_owners:
                low, high = b, a
            else:
                low, high = (a, b) if layer % 2 == direction else (b, a)
            partners[low] = high + 1
            partners[high] = -(low + 1)
    return partners


def gate_columns(partner, cut):
    return (cut if partner < 0 else 0, cut if partner > 0 else HIDDEN)


def gate_input_span(partner, cut, lane):
    first, stop = gate_columns(partner, cut)
    low = max(first, lane * LANE_ROWS)
    high = min(stop, (lane + 1) * LANE_ROWS)
    return (low, high) if low < high else None


def down_residual_refetches(layer, partners, cut, lane):
    """Missing raw residual intervals keyed by the final Down issuer."""
    core = down_lane_core(layer, lane)
    partner = partners[core]
    if not partner:
        return {}
    low, high = gate_columns(partner, cut)
    rows = LANE_ROWS // PES
    result = {}
    for pe in range(PES):
        first = lane * LANE_ROWS + pe * rows
        stop = first + rows
        begin, end = (max(first, high), stop) if partner > 0 else (first, min(stop, low))
        if begin < end:
            result[core, pe] = begin, end
    return result


def gate_carry_rows(layer, source, target):
    boundaries = ffn_row_bounds(layer)
    return boundaries[max(source, target) + 1] - boundaries[min(source, target)]


def gate_carry_raw_sizes(rows):
    blocks = rows // 32
    return tuple(((blocks + PES - 1 - pe) // PES) * 128 for pe in range(PES))


def gate_carry_fragments(word, rows, packed):
    raw = gate_carry_raw_sizes(rows)
    if not packed:
        return raw if word == 1 else ()
    if word >> (7 * PES) != 1:
        return ()
    minima = (2 + size * 11 // 16 for size in raw)
    sizes = tuple(minimum + ((word >> (7 * pe)) & 0x7F) for pe, minimum in enumerate(minima))
    return sizes if all(size <= limit for size, limit in zip(sizes, raw, strict=True)) else ()


def down_group_cores(layer, group):
    root = (4 * layer + layer % 4) % CORES
    return [(root + 2 * (group * PES + lane) + 1) % CORES for lane in range(PES)]


def prefer_local_gate_publishers(layer, partners, attention_owners):
    pinned = set(attention_owners) | {down_lane_core(layer, lane) for lane in range(PES)}
    widths = ffn_widths(layer)
    band_width = CORES // PES
    for band, collector in enumerate(down_collectors(layer, partners)):
        start, stop = band * band_width, (band + 1) * band_width
        retained = sum(
            widths[core]
            for core in range(start, stop)
            if (partners[core] - 1 if partners[core] > 0 else core) == collector
        )
        best = None
        for core in down_group_cores(layer, band):
            if core in pinned or not start <= core < stop or partners[core] <= 0:
                continue
            peer = partners[core] - 1
            if peer not in pinned and widths[core] + widths[peer] > retained:
                retained = widths[core] + widths[peer]
                best = core, peer
        if best is not None:
            core, peer = best
            partners[core] *= -1
            partners[peer] *= -1


def down_collectors(layer, partners):
    width = CORES // PES
    result = []
    widths = ffn_widths(layer)
    for group in range(PES):
        cores = down_group_cores(layer, group)
        current = min((core for core in cores if core // width == group), default=cores[0])
        local = dict.fromkeys(cores, 0)
        for logical in range(group * width, (group + 1) * width):
            owner = partners[logical] - 1 if partners[logical] > 0 else logical
            if owner in local:
                local[owner] += widths[logical]
        result.append(max(cores, key=lambda core: (local[core], core == current)))
    return result


def ffn_packet_spans(partners, first, stop):
    logical = first
    while logical < stop:
        count = 2 if partners[logical] else 1
        yield logical, count
        logical += count


def direct_ffn_packet(layer, cuts, partners, band, group):
    if band == group:
        return None
    width = CORES // PES
    bounds = ffn_row_bounds(layer)
    first = max(bounds[band * width], cuts[group])
    stop = min(bounds[(band + 1) * width], cuts[group + 1])
    if first >= stop:
        return None
    first, stop = first // 32 * 32, (stop + 31) // 32 * 32
    for logical, count in ffn_packet_spans(partners, band * width, (band + 1) * width):
        if bounds[logical] <= first and stop <= bounds[logical + count]:
            return logical
    return None


def decode_ffn_spill(word):
    if not word & FFN_SPILL_TAG:
        return None
    source, offset = divmod((word & ~FFN_SPILL_TAG) >> 12, 1 << 10)
    return source, offset, word & ((1 << 12) - 1)
