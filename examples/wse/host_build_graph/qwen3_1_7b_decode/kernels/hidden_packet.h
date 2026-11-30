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
#include <algorithm>
#include <cstdint>

namespace qwen::hidden_packet {
constexpr unsigned ROWS = 32;

// Fixed-size exponent-delta blocks keep each PE's archive prefix contiguous.
// A sentinel requests the corresponding raw block from the fallback window.
template <unsigned Bits = 4>
inline bool encode_archive(const uint16_t *src, uint8_t *out) {
    unsigned low = 255;
    unsigned high = 0;
    for (unsigned j = 0; j < ROWS; ++j) {
        if ((src[j] & 0x7fff) == 0) continue;
        const unsigned exponent = (src[j] >> 7) & 255u;
        low = std::min(low, exponent);
        high = std::max(high, exponent);
    }
    if (low > high) low = high;
    if (low == 255 || high - low > ((1u << Bits) - 2)) {
        out[0] = 255;
        std::fill_n(out + 1, ROWS + ROWS * Bits / 8, 0);
        return false;
    }
    out[0] = static_cast<uint8_t>(low);
    auto delta = [low](uint16_t value) {
        return (value & 0x7fff) == 0 ? 0u : ((value >> 7) & 255u) - low + 1;
    };
    for (unsigned j = 0; j < ROWS; ++j)
        out[1 + j] = ((src[j] >> 8) & 0x80) | (src[j] & 0x7f);
    if constexpr (Bits == 4) {
        for (unsigned j = 0; j < ROWS; j += 2)
            out[1 + ROWS + j / 2] = delta(src[j]) | (delta(src[j + 1]) << 4);
    } else {
        for (unsigned block = 0; block < ROWS; block += 8) {
            uint64_t deltas = 0;
            for (unsigned j = 0; j < 8; ++j)
                deltas |= uint64_t(delta(src[block + j])) << (Bits * j);
            for (unsigned byte = 0; byte < Bits; ++byte)
                out[1 + ROWS + block / 8 * Bits + byte] = deltas >> (8 * byte);
        }
    }
    return true;
}
template <unsigned Bits = 4>
inline bool decode_archive(const uint8_t *src, uint16_t *out) {
    if (src[0] == 255) return false;
    auto restore = [src, out](unsigned j, unsigned delta) {
        const unsigned sign_frac = src[1 + j];
        const unsigned exponent = delta == 0 ? 0u : src[0] + delta - 1;
        out[j] = ((sign_frac & 0x80) << 8) | (exponent << 7) | (sign_frac & 0x7f);
    };
    if constexpr (Bits == 4) {
        for (unsigned j = 0; j < ROWS; ++j)
            restore(j, (src[1 + ROWS + j / 2] >> (4 * (j % 2))) & 15u);
    } else {
        for (unsigned block = 0; block < ROWS; block += 8) {
            uint64_t deltas = 0;
            for (unsigned byte = 0; byte < Bits; ++byte)
                deltas |= uint64_t(src[1 + ROWS + block / 8 * Bits + byte]) << (8 * byte);
            for (unsigned j = 0; j < 8; ++j)
                restore(block + j, (deltas >> (Bits * j)) & ((1u << Bits) - 1));
        }
    }
    return true;
}
}  // namespace qwen::hidden_packet
