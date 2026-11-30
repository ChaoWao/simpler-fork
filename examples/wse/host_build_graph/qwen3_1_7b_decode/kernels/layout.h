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
#pragma once

#include <cstdint>
#include "partial_sum.h"
#include <type_traits>

namespace qwen {
constexpr unsigned CORES = 36;
constexpr unsigned PES = 4;
constexpr unsigned LAYERS = 28;
constexpr unsigned HIDDEN = 2048;
constexpr unsigned HEAD = 128;
constexpr unsigned CONTEXT = 512;
constexpr unsigned MAX_FFN = 192;
constexpr unsigned MAX_VOCAB = 4224;
constexpr unsigned SYNC_READY_OFFSET = 0;
constexpr unsigned SYNC_ROLES = 11;
constexpr unsigned SYNC_BYTES = SYNC_READY_OFFSET + LAYERS * SYNC_ROLES * CORES * PES * sizeof(uint32_t);
constexpr unsigned METADATA_BYTES = 8192;
constexpr uint64_t SCRATCH_OFFSET = 96ULL << 20;
constexpr unsigned QKV_CORES = 32;
constexpr unsigned KV_HEADS = QKV_CORES / PES;
constexpr unsigned OUTPUT_ROWS_PER_PE = 32;
constexpr unsigned OUTPUT_ROWS_PER_CORE = PES * OUTPUT_ROWS_PER_PE;
constexpr unsigned OUTPUT_RANK_STRIDE = QKV_CORES / (HIDDEN / OUTPUT_ROWS_PER_CORE);

inline bool owns_output_rows(unsigned rank) { return rank < QKV_CORES && rank % OUTPUT_RANK_STRIDE == 0; }

enum Phase : uint32_t {
    EMBED,
    QKV,
    ATTENTION,
    O_PROJECT,
    DISTRIBUTE_O,
    FFN,
    DOWN_PROJECT,
    REDUCE_DOWN,
    VOCAB,
    LOCAL_BEST,
    GREEDY,
    PHASE_COUNT
};

// All offsets are bytes relative to the owning Core's local window.
struct LayerWeights {
    uint64_t pre_norm, post_norm, q0, q1, k, v, output, q_norm, k_norm, gate, up, down, ffn_width;
};

struct Metadata {
    uint64_t local_base[CORES];
    uint64_t vocab_offset, vocab_first, vocab_count, final_norm;
    LayerWeights layers[LAYERS];
    uint64_t initial_layer;
};
static_assert(sizeof(Metadata) <= METADATA_BYTES);

using BF16 = uint16_t;

// Fields persist through their final consumer. PE-private KV pages occupy disjoint slots.
struct alignas(64) Scratch {
    BF16 hidden[HIDDEN], normalized[HIDDEN], after_attention[HIDDEN];
    BF16 qkv_fragment[4][32], gathered[4][HEAD], prepared[4][HEAD], context[2][HEAD];
    BF16 output_input[HIDDEN], output_shard[OUTPUT_ROWS_PER_CORE];
    BF16 ffn[MAX_FFN];
    float projection[HIDDEN], scores[2][CONTEXT], weighted[PES][2][HEAD];
    BF16 kv_page[PES][2][16][HEAD];
    float logits[MAX_VOCAB];
    struct Candidate {
        float score;
        int32_t id;
    } candidate[PES], best;
    float rms_partial[PES];
    alignas(64) float gemv_store[PES][32];
    uint8_t packed_projection[2][PES][partial_sum::MAX_WIRE_BYTES];
    uint32_t ffn_tiles[LAYERS][PES];
    float second_projection[HIDDEN];
    struct alignas(64) Panel {
        BF16 weights[32][128];
        BF16 input[128][16];
    } panel[PES][2];
    uint8_t hidden_packet[PES][16 * 65];
    BF16 layer_hidden[LAYERS][HIDDEN];
    // O needs 46 peer K-block fragments; down needs at most 52 across the model.
    uint8_t reduction_inbox[52][PES][partial_sum::MAX_WIRE_BYTES];
};
static_assert(std::is_standard_layout_v<Scratch>);
static_assert(SCRATCH_OFFSET + sizeof(Scratch) < (100ULL << 20) - (256ULL << 10));
}  // namespace qwen
