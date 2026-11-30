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
#include "gemv.h"
#include "intrinsic.h"
#include "qwen_trace.h"

#include <algorithm>
#include <array>
#include <cmath>
#include <cstring>
#include <limits>
#include <thread>

namespace qwen {
namespace {
float fp(BF16 value) {
    uint32_t bits = static_cast<uint32_t>(value) << 16;
    float result;
    std::memcpy(&result, &bits, sizeof(result));
    return result;
}

BF16 bf(float value) {
    uint32_t bits;
    std::memcpy(&bits, &value, sizeof(bits));
    return static_cast<BF16>((bits + 0x7fffu + ((bits >> 16) & 1u)) >> 16);
}

float dot(const BF16 *a, const BF16 *b, int n) {
    float lanes[8]{};
    for (int j = 0; j < n; j += 8)
        for (int i = 0; i < 8; ++i)
            lanes[i] = std::fma(fp(a[j + i]), fp(b[j + i]), lanes[i]);
    return ((lanes[0] + lanes[4]) + (lanes[1] + lanes[5])) + ((lanes[2] + lanes[6]) + (lanes[3] + lanes[7]));
}

void norm(const BF16 *input, const BF16 *gamma, BF16 *out, unsigned n, unsigned begin, unsigned end) {
    const float inv = 1.0f / std::sqrt(dot(input, input, n) / n + 1e-6f);
    for (unsigned j = begin; j < end; ++j)
        out[j] = bf(fp(bf(fp(input[j]) * inv)) * fp(gamma[j]));
}

bool better(Scratch::Candidate x, Scratch::Candidate y) {
    return x.score > y.score || (x.score == y.score && x.id < y.id);
}

struct Run {
    const Metadata &meta;
    BF16 *kv;
    uint32_t *sync_ready;
    unsigned layer, phase, mode, token, pos, core, pe;
    const LayerWeights &w;
    unsigned root, rank, group, quarter;

    uint8_t *base(unsigned c) const { return reinterpret_cast<uint8_t *>(meta.local_base[c]); }
    Scratch &scratch(unsigned c) const { return *reinterpret_cast<Scratch *>(base(c) + SCRATCH_OFFSET); }
    const BF16 *weight(uint64_t off) const { return reinterpret_cast<const BF16 *>(base(core) + off); }
    unsigned group_core(unsigned index) const { return (root + index) % CORES; }
    unsigned leader() const { return group_core(group * 4); }
    size_t offset(int owner, const void *address) const {
        auto origin = owner < 0 ? reinterpret_cast<uintptr_t>(kv) : reinterpret_cast<uintptr_t>(base(owner));
        return reinterpret_cast<uintptr_t>(address) - origin;
    }
    // Data-movement tracing uses the exact source and destination of each completed copy.
    void move(int from, const void *src, int to, void *dst, size_t bytes) const {
        if (src == dst) return;
        if (from == to) {
            std::memcpy(dst, src, bytes);
            return;
        }
        const auto t = qwen_trace::begin();
        std::memcpy(dst, src, bytes);
        qwen_trace::transfer(t, layer, phase, core, pe, from, offset(from, src), to, offset(to, dst), bytes);
    }
    void pull(int from, const void *src, void *private_buffer, size_t bytes) const {
        if (from == static_cast<int>(core)) {
            std::memcpy(private_buffer, src, bytes);
            return;
        }
        const auto t = qwen_trace::begin();
        std::memcpy(private_buffer, src, bytes);
        qwen_trace::transfer(t, layer, phase, core, pe, from, offset(from, src), core, UINT64_MAX, bytes);
    }
    BF16 *kv_row(bool value, unsigned index) const {
        return kv + ((((layer * 8 + group) * 2 + value) * CONTEXT + index) * HEAD);
    }
    void rendezvous(unsigned index) const {
        auto *ready = sync_ready + ((layer * SYNC_ROLES + index) * CORES + core) * PES;
        const auto sync_offset =
            SYNC_READY_OFFSET + ((layer * SYNC_ROLES + index) * CORES + core) * PES * sizeof(uint32_t);
        const auto publish = qwen_trace::begin();
        __atomic_store_n(ready + pe, 1u, __ATOMIC_RELEASE);
        qwen_trace::sync(publish, layer, phase, core, pe, sync_offset + pe * sizeof(uint32_t), true, 1);

        const auto start = qwen_trace::now_ns();
        for (unsigned p = 0; p < PES; ++p) {
            const auto wait = qwen_trace::begin();
            unsigned spins = 0;
            uint32_t observed;
            while ((observed = __atomic_load_n(ready + p, __ATOMIC_ACQUIRE)) != 1u) {
                if (++spins % 1024 == 0) {
                    if (qwen_trace::now_ns() - start > 60000000000ULL) {
                        throw std::runtime_error("Qwen PE synchronization timed out");
                    }
                    std::this_thread::yield();
                }
            }
            qwen_trace::sync(wait, layer, phase, core, pe, sync_offset + p * sizeof(uint32_t), false, observed);
        }
    }
    void parallel_norm(Scratch &s, const BF16 *input, uint64_t weight_offset, unsigned index) const {
        const unsigned first = pe * (HIDDEN / PES), count = HIDDEN / PES;
        s.rms_partial[pe] = dot(input + first, input + first, count);
        rendezvous(index);
        float sum = 0;
        for (float local : s.rms_partial)
            sum += local;
        const float inverse = 1.0f / std::sqrt(sum / HIDDEN + 1e-6f);
        const auto *gamma = weight(weight_offset);
        for (unsigned j = first; j < first + count; ++j)
            s.normalized[j] = bf(fp(bf(fp(input[j]) * inverse)) * fp(gamma[j]));
    }
    void embed() const {
        if (token < meta.vocab_first || token >= meta.vocab_first + meta.vocab_count) return;
        const BF16 *src = weight(meta.vocab_offset) + (token - meta.vocab_first) * HIDDEN + pe * 512;
        for (unsigned c = 0; c < CORES; ++c) {
            if (mode && (c + CORES - root) % CORES >= 32) continue;
            move(core, src, c, scratch(c).hidden + pe * 512, 512 * sizeof(BF16));
        }
    }
    void project_range(
        const BF16 *weights, const BF16 *x, unsigned stride, unsigned k, unsigned first, bool full_k, float (&out)[32]
    ) const {
        auto &s = scratch(core);
        gemv::project(weights, x, stride, k, first, s.panel[pe], s.gemv_store[pe], full_k, [](float x) {
            return fp(bf(x));
        });
        std::copy_n(s.gemv_store[pe], 32, out);
    }
    void project(const BF16 *weights, const BF16 *x, unsigned k, unsigned first, float (&out)[32]) const {
        project_range(weights, x, k, k, first, true, out);
    }
    void clear_consumed(unsigned owner, unsigned index, unsigned producer_pe) const {
        const unsigned slot = ((layer * SYNC_ROLES + index) * CORES + owner) * PES + producer_pe;
        const auto t = qwen_trace::begin();
        __atomic_store_n(sync_ready + slot, 0u, __ATOMIC_RELEASE);
        qwen_trace::sync(t, layer, phase, core, pe, SYNC_READY_OFFSET + slot * sizeof(uint32_t), true, 0);
    }
    void clear_consumed(unsigned index, unsigned producer_pe) const { clear_consumed(core, index, producer_pe); }
    void qkv(Scratch &s) const {
        const uint64_t offsets[] = {w.q0, w.q1, w.k, w.v};
        float block[32];
        project(weight(offsets[pe]), s.normalized, HIDDEN, 0, block);
        for (unsigned j = 0; j < 32; ++j)
            s.qkv_fragment[pe][j] = bf(block[j]);
    }
    void prepare(Scratch &s) const {
        unsigned from = group_core(group * 4 + pe);
        move(from, scratch(from).qkv_fragment, core, s.gathered[pe], sizeof(s.gathered[pe]));
        rendezvous(6);
        BF16 head[HEAD];
        for (unsigned j = 0; j < PES; ++j)
            std::copy_n(s.gathered[j] + pe * 32, 32, head + j * 32);
        if (pe < 3) {
            BF16 normalized[HEAD];
            norm(head, weight(pe == 2 ? w.k_norm : w.q_norm), normalized, HEAD, 0, HEAD);
            for (unsigned j = 0; j < HEAD / 2; ++j) {
                float angle = static_cast<float>(pos) / std::pow(1e6f, 2.0f * j / HEAD);
                float cosine = fp(bf(std::cos(angle))), sine = fp(bf(std::sin(angle)));
                float x = fp(normalized[j]), y = fp(normalized[j + HEAD / 2]);
                s.prepared[pe][j] = bf(fp(bf(x * cosine)) + fp(bf(-y * sine)));
                s.prepared[pe][j + HEAD / 2] = bf(fp(bf(y * cosine)) + fp(bf(x * sine)));
            }
        } else {
            std::copy_n(head, HEAD, s.prepared[3]);
        }
        if (pe >= 2) move(core, s.prepared[pe], -1, kv_row(pe == 3, pos), HEAD * sizeof(BF16));
    }
    void scores(Scratch &s) const {
        unsigned start = (pos + 1) * pe / PES, end = (pos + 1) * (pe + 1) / PES;
        for (unsigned i = start, page = 0; i < end; i += 16, ++page) {
            const unsigned count = std::min(16u, end - i);
            auto &data = s.kv_page[pe][page % 2];
            move(-1, kv_row(false, i), core, data, count * HEAD * sizeof(BF16));
            for (unsigned t = 0; t < count; ++t) {
                for (unsigned h = 0; h < 2; ++h)
                    s.scores[h][i + t] = fp(bf(fp(bf(dot(s.prepared[h], data[t], HEAD))) * (1.f / std::sqrt(128.f))));
            }
        }
    }
    void values(Scratch &s) const {
        const unsigned n = pos + 1, start = n * pe / PES, end = n * (pe + 1) / PES;
        float maximum[2], denominator[2]{};
        for (unsigned h = 0; h < 2; ++h) {
            maximum[h] = *std::max_element(s.scores[h], s.scores[h] + n);
            for (unsigned t = 0; t < n; ++t)
                denominator[h] += std::exp(s.scores[h][t] - maximum[h]);
            std::fill_n(s.weighted[pe][h], HEAD, 0.f);
        }
        for (unsigned i = start, page = 0; i < end; i += 16, ++page) {
            unsigned count = std::min(16u, end - i);
            auto &data = s.kv_page[pe][page % 2];
            move(-1, kv_row(true, i), core, data, count * HEAD * sizeof(BF16));
            for (unsigned t = 0; t < count; ++t) {
                for (unsigned h = 0; h < 2; ++h) {
                    const float p = fp(bf(std::exp(s.scores[h][i + t] - maximum[h]) / denominator[h]));
                    for (unsigned j = 0; j < HEAD; ++j)
                        s.weighted[pe][h][j] += p * fp(data[t][j]);
                }
            }
        }
    }
    void merge(Scratch &s) const {
        for (unsigned h = 0; h < 2; ++h) {
            for (unsigned j = pe * 32; j < (pe + 1) * 32; ++j) {
                float sum = 0;
                for (unsigned p = 0; p < PES; ++p)
                    sum += s.weighted[p][h][j];
                s.context[h][j] = bf(sum);
            }
        }
    }
    void attention(Scratch &s) const {
        prepare(s);
        rendezvous(7);
        scores(s);
        rendezvous(8);
        values(s);
        rendezvous(9);
        merge(s);
    }
    void output_project(Scratch &s) const {
        for (unsigned head = pe; head < KV_HEADS; head += PES) {
            const unsigned leader_core = group_core(head * PES);
            const auto &context = scratch(leader_core).context;
            move(leader_core, context, core, s.output_input + head * 2 * HEAD, sizeof(context));
        }
        rendezvous(10);

        const unsigned first = pe * OUTPUT_ROWS_PER_PE;
        const unsigned output_start = rank / OUTPUT_RANK_STRIDE * OUTPUT_ROWS_PER_CORE + first;
        auto *shard = s.output_shard + first;
        float block[OUTPUT_ROWS_PER_PE];
        project(weight(w.output), s.output_input, HIDDEN, first, block);
        for (unsigned j = 0; j < OUTPUT_ROWS_PER_PE; ++j)
            shard[j] = bf(fp(s.hidden[output_start + j]) + block[j]);
        move(core, shard, root, scratch(root).after_attention + output_start, OUTPUT_ROWS_PER_PE * sizeof(BF16));
    }
    struct Span {
        unsigned start, size;
    };
    unsigned ffn_width(unsigned c) const { return (c + CORES - (layer * 12) % CORES) % CORES < 12 ? 192 : 160; }
    Span span(unsigned c) const {
        unsigned start = 0;
        for (unsigned i = 0; i < c; ++i)
            start += ffn_width(i);
        return {start, ffn_width(c)};
    }
    static constexpr unsigned DOWN_BLOCK = 324;
    Span bins(unsigned c) const {
        const auto slice = span(c);
        auto begin = slice.start / DOWN_BLOCK, end = (slice.start + slice.size - 1) / DOWN_BLOCK;
        return {begin, end - begin + 1};
    }
    float *partial(Scratch &s, unsigned slot) const { return slot ? s.second_projection : s.projection; }
    unsigned inbox_index(unsigned from, unsigned slot) const {
        unsigned index = slot;
        for (unsigned c = 0; c < from; ++c)
            if (c != root) index += bins(c).size;
        if (index >= 52) throw std::logic_error("Qwen reduction inbox is too small");
        return index;
    }
    void down_project(Scratch &s) const {
        const auto chunks = bins(core);
        const auto slice = span(core);
        for (unsigned slot = 0; slot < chunks.size; ++slot) {
            const unsigned bin = chunks.start + slot;
            auto *output = partial(s, slot);
            const unsigned begin = std::max(slice.start, bin * DOWN_BLOCK);
            const unsigned end = std::min(slice.start + slice.size, (bin + 1) * DOWN_BLOCK);
            const unsigned skip = begin - slice.start;
            const auto *weights = weight(w.down) + skip;
            for (unsigned n = pe * 512; n < (pe + 1) * 512; n += 32) {
                float panel[32];
                project_range(weights, s.ffn + skip, slice.size, end - begin, n, false, panel);
                std::copy_n(panel, 32, output + n);
            }
            if (core != root) {
                unsigned used = 0;
                for (unsigned j = pe * 512; j < (pe + 1) * 512; j += 32)
                    used += partial_sum::encode(output + j, s.packed_projection[slot][pe] + used);
                const auto inbox = inbox_index(core, slot);
                move(core, s.packed_projection[slot][pe], root, scratch(root).reduction_inbox[inbox][pe], used);
            }
        }
    }
    void add_peer(float (&sum)[512], unsigned c, unsigned slot) const {
        auto &local = scratch(core);
        if (c == core) {
            const float *values = partial(local, slot) + pe * 512;
            for (unsigned j = 0; j < 512; ++j)
                sum[j] += values[j];
            return;
        }
        const auto &wire = local.reduction_inbox[inbox_index(c, slot)][pe];
        unsigned pos = 0;
        for (unsigned j = 0; j < 512; j += 32) {
            if (pos >= sizeof(wire) || wire[pos] > 8) throw std::logic_error("invalid Qwen partial sum header");
            const unsigned bytes = wire[pos] == 8 ? 129 : 98 + wire[pos] * 4;
            if (pos + bytes > sizeof(wire)) throw std::logic_error("Qwen partial sum exceeds its slot");
            float values[32];
            pos += partial_sum::decode(wire + pos, values);
            for (unsigned k = 0; k < 32; ++k)
                sum[j + k] += values[k];
        }
    }
    void reduce_down(Scratch &s) const {
        constexpr unsigned depth = 6144;
        float total[512]{};
        for (unsigned bin = 0; bin < (depth + DOWN_BLOCK - 1) / DOWN_BLOCK; ++bin) {
            float sum[512]{};
            for (unsigned c = 0; c < CORES; ++c) {
                const auto chunks = bins(c);
                if (bin >= chunks.start && bin < chunks.start + chunks.size) add_peer(sum, c, bin - chunks.start);
            }
            for (unsigned j = 0; j < 512; ++j)
                total[j] = fp(bf(total[j] + sum[j]));
        }
        for (unsigned j = 0; j < 512; ++j)
            s.hidden[pe * 512 + j] = bf(fp(s.after_attention[pe * 512 + j]) + total[j]);
    }
    unsigned layer_root(unsigned layer_id) const { return (4 * layer_id + layer_id % 4) % CORES; }
    void publish_hidden(Scratch &s, bool down) const {
        const BF16 *data = (down ? s.hidden : s.after_attention) + pe * 512;
        if (down) std::copy_n(data, 512, &s.layer_hidden[layer][pe * 512]);
        auto *packet = s.hidden_packet[pe];
        const unsigned bytes = partial_sum::encode_hidden(data, packet);
        for (unsigned target = 0; target < CORES; ++target) {
            if (target == core) continue;
            if (down && layer + 1 < LAYERS && (target + CORES - layer_root(layer + 1)) % CORES >= 32) continue;
            move(core, packet, target, scratch(target).hidden_packet[pe], bytes);
        }
    }
    void receive_hidden(Scratch &s, unsigned source, BF16 *out) const {
        if (core != source) partial_sum::decode_hidden(s.hidden_packet[pe], out + pe * 512);
    }
    void gate_up(Scratch &s) const {
        float gate[32], up[32];
        const unsigned first_block = (pe + PES - (core + layer) % PES) % PES;
        unsigned blocks = 0;
        for (unsigned first = first_block * 32; first < w.ffn_width; first += PES * 32) {
            project(weight(w.gate), s.normalized, HIDDEN, first, gate);
            project(weight(w.up), s.normalized, HIDDEN, first, up);
            for (unsigned j = 0; j < 32; ++j) {
                float g = fp(bf(gate[j])), u = fp(bf(up[j]));
                s.ffn[first + j] = bf(fp(bf(g / (1.f + std::exp(-g)))) * u);
            }
            ++blocks;
        }
        s.ffn_tiles[layer][pe] = blocks;
    }
    void vocab(Scratch &s) const {
        Scratch::Candidate best{-std::numeric_limits<float>::infinity(), INT32_MAX};
        for (unsigned first = pe * 32; first < meta.vocab_count; first += PES * 32) {
            float out[32];
            project(weight(meta.vocab_offset), s.normalized, HIDDEN, first, out);
            for (unsigned j = 0; j < 32; ++j) {
                float value = fp(bf(out[j]));
                s.logits[first + j] = value;
                Scratch::Candidate match{value, static_cast<int32_t>(meta.vocab_first + first + j)};
                if (better(match, best)) best = match;
            }
        }
        s.candidate[pe] = best;
    }
    void dispatch() const {
        auto &s = scratch(core);
        switch (phase) {
        case EMBED:
            embed();
            break;
        case QKV:
            if (layer != meta.initial_layer) receive_hidden(s, layer_root(layer - 1), s.hidden);
            parallel_norm(s, s.hidden, w.pre_norm, 0);
            rendezvous(3);
            qkv(s);
            break;
        case ATTENTION:
            attention(s);
            break;
        case O_PROJECT:
            for (unsigned offset = 0; offset < OUTPUT_RANK_STRIDE; ++offset) {
                clear_consumed(group_core(rank + offset), 0, pe);
                clear_consumed(group_core(rank + offset), 3, pe);
            }
            if (quarter == 0)
                for (unsigned role = 6; role < 10; ++role)
                    clear_consumed(role, pe);
            output_project(s);
            break;
        case DISTRIBUTE_O:
            for (unsigned r = 0; r < QKV_CORES; r += OUTPUT_RANK_STRIDE)
                clear_consumed(group_core(r), 10, pe);
            publish_hidden(s, false);
            break;
        case FFN:
            receive_hidden(s, root, s.after_attention);
            parallel_norm(s, s.after_attention, w.post_norm, 1);
            rendezvous(4);
            gate_up(s);
            break;
        case DOWN_PROJECT:
            clear_consumed(1, pe);
            clear_consumed(4, pe);
            down_project(s);
            break;
        case REDUCE_DOWN:
            reduce_down(s);
            publish_hidden(s, true);
            break;
        case VOCAB:
            receive_hidden(s, root, s.hidden);
            parallel_norm(s, s.hidden, meta.final_norm, 2);
            rendezvous(5);
            vocab(s);
            break;
        case LOCAL_BEST:
            if (pe == 0) {
                for (unsigned p = 0; p < PES; ++p) {
                    clear_consumed(2, p);
                    clear_consumed(5, p);
                }
                auto best = s.candidate[0];
                for (unsigned p = 1; p < PES; ++p)
                    if (better(s.candidate[p], best)) best = s.candidate[p];
                s.best = best;
            }
            break;
        case GREEDY:
            if (core == root && pe == 0) {
                auto best = s.best;
                for (unsigned c = 0; c < CORES; ++c) {
                    Scratch::Candidate candidate;
                    pull(c, &scratch(c).best, &candidate, sizeof(candidate));
                    if (better(candidate, best)) best = candidate;
                }
                s.best = best;
            }
            break;
        }
    }
};
}  // namespace
}  // namespace qwen

extern "C" void kernel_entry(int64_t *args) {
    using namespace qwen;
    auto &m = *reinterpret_cast<const Metadata *>(args[1]);
    const unsigned layer = args[2], core = get_core_id(args), pe = get_pe_id(args);
    const unsigned root = (4 * layer + layer % 4) % CORES, rank = (core + CORES - root) % CORES;
    auto sync = get_kernel_sync_region(args);
    const uint64_t ready = sync.at(SYNC_READY_OFFSET, SYNC_BYTES - SYNC_READY_OFFSET, alignof(uint32_t));
    Run{m,
        reinterpret_cast<BF16 *>(args[0]),
        reinterpret_cast<uint32_t *>(ready),
        layer,
        static_cast<unsigned>(args[3]),
        static_cast<unsigned>(args[4]),
        static_cast<unsigned>(args[5]),
        static_cast<unsigned>(args[6]),
        core,
        pe,
        m.layers[layer],
        root,
        rank,
        rank / 4,
        rank % 4}
        .dispatch();
}
