/*
 * Copyright (c) PyPTO Contributors.
 * This program is free software, you can redistribute it and/or modify it under the terms and conditions of
 * CANN Open Software License Agreement Version 2.0 (the "License").
 * Please refer to the License for details. You may not use this file except in compliance with the License.
 * THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
 * INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
 * See LICENSE in the root of the software repository for the full text of the License.
 * -----------------------------------------------------------------------------------------------------------
 */
#include "layout.h"
#include "orchestration_api.h"
#include <array>
#include <memory>
#include <stdexcept>

namespace {
using namespace qwen;

bool assigned(unsigned phase, unsigned core, unsigned root, unsigned token, unsigned head) {
    const unsigned rank = (core + CORES - root) % CORES;
    switch (phase) {
    case EMBED: {
        constexpr unsigned vocab_tiles = 151936 / 32;
        return token / 32 >= vocab_tiles * core / CORES && token / 32 < vocab_tiles * (core + 1) / CORES;
    }
    case QKV:
        return rank / PES == head;
    case O_PROJECT:
        return owns_output_rows(rank);
    case ATTENTION:
        return rank == head * PES;
    case DISTRIBUTE_O:
    case REDUCE_DOWN:
    case GREEDY:
        return core == root;
    case FFN:
    case DOWN_PROJECT:
    case VOCAB:
    case LOCAL_BEST:
        return true;
    default:
        throw std::invalid_argument("unknown Qwen stage");
    }
}

TaskId submit_phase(
    const ChipTaskArgs &a, unsigned layer, unsigned phase, unsigned head, const TaskId *predecessors,
    unsigned predecessor_count
) {
    const unsigned root = (4 * layer + layer % 4) % CORES;
    const unsigned token = a.scalar(3);
    WseLaunchSpec launch;
    launch.thread_num = phase == LOCAL_BEST || phase == GREEDY ? 1 : PES;
    for (unsigned core = 0; core < CORES; ++core)
        if (assigned(phase, core, root, token, head)) launch.placement.emplace_back(core);
    auto blocks = std::make_unique<CoreTaskArgs[]>(launch.placement.size());

    // The caller supplies both static memory windows. Explicit edges order each
    // producer and consumer, including the next layer's QKV.
    for (size_t i = 0; i < launch.placement.size(); ++i) {
        const auto core = launch.placement[i].core_id;
        auto &block = blocks[i];
        block.add_scalar(a.scalar(0));
        block.add_scalar(a.scalar(7 + core));
        block.add_scalar(layer);
        block.add_scalar(phase);
        block.add_scalar(2);
        block.add_scalar(token);
        block.add_scalar(a.scalar(4));
        launch.block_args.push_back(&block);
    }
    CoreTaskArgs group;
    group.launch_spec.set_block_num(launch.placement.size());
    if (predecessor_count != 0) group.set_dependencies(predecessors, predecessor_count);
    return rt_submit_wse_task(0, group, launch).task_id();
}
}  // namespace

extern "C" OrchestrationConfig aicpu_orchestration_config(const ChipTaskArgs &) {
    return {.expected_arg_count = 1 + 6 + qwen::CORES};
}

extern "C" void aicpu_orchestration_entry(const ChipTaskArgs &a) {
    using namespace qwen;
    const auto start_layer = a.scalar<int64_t>(1), end_layer = a.scalar<int64_t>(2);
    const auto first = a.scalar<int64_t>(5), stop = a.scalar<int64_t>(6);
    if (rt_available_core_count() < CORES || start_layer < 0 || end_layer > LAYERS || start_layer >= end_layer ||
        first < 0 || stop > PHASE_COUNT || (end_layer == start_layer + 1 && first >= stop))
        throw std::invalid_argument("invalid Qwen TP36 placement or stage range");
    std::array<TaskId, KV_HEADS> previous{};
    unsigned predecessor_count = 0;
    for (int64_t layer = start_layer; layer < end_layer; ++layer) {
        const int64_t begin = layer == start_layer ? first : QKV;
        const int64_t end = layer == end_layer - 1 ? stop : REDUCE_DOWN + 1;
        for (int64_t phase = begin; phase < end; ++phase) {
            std::array<TaskId, KV_HEADS> submitted{};
            if (phase == QKV || phase == ATTENTION) {
                const bool match_head = phase == ATTENTION && predecessor_count == KV_HEADS;
                for (unsigned head = 0; head < KV_HEADS; ++head) {
                    const TaskId *waits = previous.data() + (match_head ? head : 0);
                    submitted[head] = submit_phase(a, layer, phase, head, waits, match_head ? 1 : predecessor_count);
                }
                predecessor_count = KV_HEADS;
            } else {
                submitted[0] = submit_phase(a, layer, phase, 0, previous.data(), predecessor_count);
                predecessor_count = 1;
            }
            previous = submitted;
        }
    }
}
