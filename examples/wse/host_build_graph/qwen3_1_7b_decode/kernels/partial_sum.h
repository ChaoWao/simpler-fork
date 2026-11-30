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
#include <cstring>

namespace qwen::partial_sum {
constexpr unsigned ROWS = 32;
constexpr unsigned BLOCKS_PER_PE = 16;
constexpr unsigned MAX_WIRE_BYTES = BLOCKS_PER_PE * (1 + ROWS * sizeof(float));

inline uint32_t bits(float x) {
    uint32_t out;
    std::memcpy(&out, &x, sizeof(out));
    return out;
}

// Keep all 24 sign/fraction bits and encode the 32 exponents as bit planes.
// A wide exponent spread uses an uncompressed block, including IEEE specials.
inline unsigned encode(const float *src, uint8_t *out) {
    unsigned lower = 255, upper = 0;
    for (unsigned j = 0; j < ROWS; ++j) {
        const auto exponent = (bits(src[j]) >> 23) & 255;
        lower = std::min(lower, exponent);
        upper = std::max(upper, exponent);
    }
    unsigned planes = 0;
    for (unsigned range = upper - lower; range; range >>= 1)
        ++planes;
    out[0] = planes;
    if (planes == 8) {
        std::memcpy(out + 1, src, ROWS * sizeof(float));
        return 1 + ROWS * sizeof(float);
    }
    out[1] = lower;
    uint32_t plane[7]{};
    for (unsigned j = 0; j < ROWS; ++j) {
        const uint32_t word = bits(src[j]);
        const uint32_t payload = ((word >> 8) & 0x800000) | (word & 0x7fffff);
        out[2 + 3 * j] = payload;
        out[3 + 3 * j] = payload >> 8;
        out[4 + 3 * j] = payload >> 16;
        const unsigned delta = ((word >> 23) & 255) - lower;
        for (unsigned k = 0; k < planes; ++k)
            plane[k] |= ((delta >> k) & 1u) << j;
    }
    std::memcpy(out + 2 + 3 * ROWS, plane, planes * sizeof(uint32_t));
    return 2 + 3 * ROWS + planes * sizeof(uint32_t);
}

inline unsigned decode(const uint8_t *src, float *out) {
    const unsigned planes = src[0];
    if (planes == 8) {
        std::memcpy(out, src + 1, ROWS * sizeof(float));
        return 1 + ROWS * sizeof(float);
    }
    uint32_t plane[7]{};
    std::memcpy(plane, src + 2 + 3 * ROWS, planes * sizeof(uint32_t));
    for (unsigned j = 0; j < ROWS; ++j) {
        const uint32_t payload = src[2 + 3 * j] | (uint32_t(src[3 + 3 * j]) << 8) | (uint32_t(src[4 + 3 * j]) << 16);
        unsigned delta = 0;
        for (unsigned k = 0; k < planes; ++k)
            delta |= ((plane[k] >> j) & 1u) << k;
        const uint32_t word = ((payload & 0x800000) << 8) | ((src[1] + delta) << 23) | (payload & 0x7fffff);
        std::memcpy(out + j, &word, sizeof(word));
    }
    return 2 + 3 * ROWS + planes * sizeof(uint32_t);
}
// A BF16 lane is 16 blocks of 32 elements. A four-bit exponent delta leaves
// one byte per sign/fraction and half a byte per exponent. Other blocks are raw.
inline unsigned encode_hidden(const uint16_t *src, uint8_t *out) {
    unsigned cursor = 0;
    for (unsigned block = 0; block < BLOCKS_PER_PE; ++block, src += ROWS) {
        unsigned low = 255, high = 0;
        for (unsigned j = 0; j < ROWS; ++j) {
            unsigned exp = (src[j] >> 7) & 255u;
            low = std::min(low, exp);
            high = std::max(high, exp);
        }
        if (high - low > 15 || low == 255) {
            out[cursor++] = 255;
            std::memcpy(out + cursor, src, ROWS * sizeof(uint16_t));
            cursor += ROWS * sizeof(uint16_t);
            continue;
        }
        out[cursor++] = low;
        for (unsigned j = 0; j < ROWS; ++j)
            out[cursor + j] = ((src[j] >> 8) & 0x80) | (src[j] & 0x7f);
        cursor += ROWS;
        for (unsigned j = 0; j < ROWS; j += 2)
            out[cursor++] = (((src[j] >> 7) & 255u) - low) | ((((src[j + 1] >> 7) & 255u) - low) << 4);
    }
    return cursor;
}
inline void decode_hidden(const uint8_t *src, uint16_t *out) {
    for (unsigned block = 0; block < BLOCKS_PER_PE; ++block, out += ROWS) {
        unsigned low = *src++;
        if (low == 255) {
            std::memcpy(out, src, ROWS * sizeof(uint16_t));
            src += ROWS * sizeof(uint16_t);
            continue;
        }
        for (unsigned j = 0; j < ROWS; ++j) {
            unsigned sign_frac = src[j];
            unsigned exp = low + ((src[ROWS + j / 2] >> (4 * (j % 2))) & 15u);
            out[j] = ((sign_frac & 0x80) << 8) | (exp << 7) | (sign_frac & 0x7f);
        }
        src += ROWS + ROWS / 2;
    }
}
}  // namespace qwen::partial_sum
