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

// The high bit selects the four-bit format with four absolute exponents.
// Both formats occupy 53 bytes, so each collector range is a contiguous copy.
constexpr unsigned FFN_OUTLIERS = 4;
constexpr unsigned FFN_BYTES = 1 + ROWS + ROWS / 2 + FFN_OUTLIERS;
constexpr unsigned FFN_ESCAPE = 15;
constexpr unsigned FFN_ESCAPE_FORMAT = 128;
static_assert(FFN_BYTES == 1 + ROWS + ROWS * 5 / 8);

inline unsigned exponent(uint16_t value) { return (value >> 7) & 255u; }

template <unsigned Outliers, bool Tagged = false>
inline bool encode_escape_archive(const uint16_t *src, uint8_t *out) {
    unsigned highs[Outliers + 1]{};
    for (unsigned j = 0; j < ROWS; ++j) {
        unsigned e = exponent(src[j]);
        for (auto &high : highs) {
            if (e <= high) continue;
            const unsigned previous = high;
            high = e;
            e = previous;
        }
    }
    constexpr unsigned span = FFN_ESCAPE - 2;
    unsigned low = 255;
    for (unsigned high : highs) {
        const unsigned first = high - std::min(span, high);
        if (Tagged && first >= FFN_ESCAPE_FORMAT - 1) continue;
        unsigned outside = 0;
        for (unsigned j = 0; j < ROWS; ++j) {
            if ((src[j] & 0x7fffu) != 0 && exponent(src[j]) - first > span && ++outside > Outliers) break;
        }
        if (outside <= Outliers) {
            low = first;
            break;
        }
    }
    out[0] = low | (Tagged ? FFN_ESCAPE_FORMAT : 0);
    std::fill_n(out + 1, ROWS + ROWS / 2 + Outliers, 0);
    if (low == 255) return false;
    unsigned exceptions = 0;
    for (unsigned j = 0; j < ROWS; ++j) {
        out[1 + j] = ((src[j] >> 8) & 0x80) | (src[j] & 0x7f);
        if ((src[j] & 0x7fffu) == 0) continue;
        const unsigned exp = exponent(src[j]);
        unsigned delta = exp - low;
        if (delta > span) {
            delta = FFN_ESCAPE - 1;
            out[1 + ROWS + ROWS / 2 + exceptions++] = exp;
        }
        out[1 + ROWS + j / 2] |= (delta + 1) << (4 * (j % 2));
    }
    return true;
}

template <bool Tagged = false>
inline bool decode_escape_archive(const uint8_t *src, uint16_t *out) {
    if (src[0] == 255) return false;
    const unsigned base = Tagged ? src[0] & (FFN_ESCAPE_FORMAT - 1) : src[0];
    unsigned exceptions = 0;
    for (unsigned j = 0; j < ROWS; ++j) {
        const unsigned delta = (src[1 + ROWS + j / 2] >> (4 * (j % 2))) & 15u;
        unsigned exp = delta ? base + delta - 1 : 0;
        if (delta == FFN_ESCAPE) exp = src[1 + ROWS + ROWS / 2 + exceptions++];
        const unsigned sign_frac = src[1 + j];
        out[j] = ((sign_frac & 0x80) << 8) | (exp << 7) | (sign_frac & 0x7f);
    }
    return true;
}

inline bool encode_ffn_archive(const uint16_t *src, uint8_t *out) {
    if (encode_archive<5>(src, out) && out[0] < FFN_ESCAPE_FORMAT) return true;
    return encode_escape_archive<FFN_OUTLIERS, true>(src, out);
}

inline bool decode_ffn_archive(const uint8_t *src, uint16_t *out) {
    if (src[0] < FFN_ESCAPE_FORMAT) return decode_archive<5>(src, out);
    return decode_escape_archive<true>(src, out);
}
}  // namespace qwen::hidden_packet
