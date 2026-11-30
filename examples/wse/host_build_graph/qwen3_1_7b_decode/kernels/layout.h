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
#include <type_traits>

namespace qwen {
constexpr unsigned CORES = 36;
constexpr unsigned PES = 4;
constexpr unsigned LAYERS = 28;
constexpr unsigned HIDDEN = 2048;
constexpr unsigned HEAD = 128;
constexpr unsigned CONTEXT = 512;
constexpr unsigned MAX_FFN = 192;
constexpr unsigned INTERMEDIATE = 6144;
constexpr unsigned MAX_VOCAB = 4224;
constexpr unsigned SYNC_READY_OFFSET = 0;
constexpr unsigned SYNC_ROLES = 13;
constexpr unsigned SYNC_BYTES = SYNC_READY_OFFSET + LAYERS * SYNC_ROLES * CORES * PES * sizeof(uint32_t);
constexpr unsigned METADATA_BYTES = 8192;
constexpr uint64_t SCRATCH_OFFSET = 96ULL << 20;
constexpr unsigned QKV_CORES = 32;
constexpr unsigned KV_HEADS = QKV_CORES / PES;
constexpr unsigned OUTPUT_ROWS_PER_PE = 32;
constexpr unsigned OUTPUT_ROWS_PER_CORE = PES * OUTPUT_ROWS_PER_PE;
constexpr unsigned OUTPUT_RANK_STRIDE = QKV_CORES / (HIDDEN / OUTPUT_ROWS_PER_CORE);
constexpr unsigned ARCHIVE_BYTES_PER_BLOCK = 49;
constexpr unsigned CONTEXT_ARCHIVE_BYTES_PER_BLOCK = 53;
constexpr unsigned FFN_ARCHIVE_BYTES_PER_BLOCK = 57;
constexpr unsigned HIDDEN_ARCHIVE_RANK = 5;
constexpr unsigned FFN_COLLECTOR_WIDTH = CORES / PES;
constexpr unsigned FFN_SHARD_READY = 11;
constexpr unsigned FFN_INPUT_READY = 12;

inline bool owns_output_rows(unsigned rank) { return rank < QKV_CORES && rank % OUTPUT_RANK_STRIDE == 0; }
inline bool owns_down_rows(unsigned rank) { return rank < QKV_CORES && rank % OUTPUT_RANK_STRIDE == 1; }

enum Phase : uint32_t { EMBED, QKV, ATTENTION, O_PROJECT, FFN, DOWN_PROJECT, VOCAB, LOCAL_BEST, GREEDY, PHASE_COUNT };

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
    BF16 ffn[MAX_FFN], ffn_input[INTERMEDIATE];
    float scores[2][CONTEXT], weighted[PES][2][HEAD];
    BF16 kv_page[PES][2][16][HEAD];
    float logits[MAX_VOCAB];
    struct Candidate {
        float score;
        int32_t id;
    } candidate[PES], best;
    float rms_partial[PES];
    alignas(64) float gemv_store[PES][32];
    uint32_t ffn_tiles[LAYERS][PES];
    struct alignas(64) Panel {
        BF16 weights[32][128];
        BF16 input[128][16];
    } panel[PES][2];
    uint8_t hidden_packet[PES][FFN_COLLECTOR_WIDTH * MAX_FFN / OUTPUT_ROWS_PER_PE * FFN_ARCHIVE_BYTES_PER_BLOCK];
    uint8_t ffn_archive[INTERMEDIATE / OUTPUT_ROWS_PER_PE][FFN_ARCHIVE_BYTES_PER_BLOCK];
    uint8_t context_archive[2 * HEAD / OUTPUT_ROWS_PER_PE][CONTEXT_ARCHIVE_BYTES_PER_BLOCK];
    uint8_t attention_archive[HIDDEN / OUTPUT_ROWS_PER_PE][ARCHIVE_BYTES_PER_BLOCK];
    BF16 attention_fallback[HIDDEN];
    uint8_t hidden_archive[LAYERS][HIDDEN / OUTPUT_ROWS_PER_PE][ARCHIVE_BYTES_PER_BLOCK];
    BF16 hidden_fallback[LAYERS][HIDDEN];
};
static_assert(std::is_standard_layout_v<Scratch>);
static_assert(SCRATCH_OFFSET + sizeof(Scratch) < (100ULL << 20) - (256ULL << 10));
}  // namespace qwen
