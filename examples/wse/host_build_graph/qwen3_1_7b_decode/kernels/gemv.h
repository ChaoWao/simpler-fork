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
#include "layout.h"
#include <pto/pto-inst.hpp>
#include <algorithm>
#include <cstring>
namespace qwen::gemv {
constexpr unsigned TILE_COUNT = 7;
constexpr unsigned L1_BYTES = 2 * (32 * 128 + 128 * 16) * sizeof(BF16);
constexpr unsigned LEFT_BYTES = 32 * 128 * sizeof(BF16);
constexpr unsigned RIGHT_BYTES = 128 * 16 * sizeof(BF16);
constexpr unsigned ACC_BYTES = 32 * 16 * sizeof(float);
static_assert(PES * TILE_COUNT <= 256 && PES * (L1_BYTES + LEFT_BYTES + RIGHT_BYTES + ACC_BYTES) <= 2 * (1 << 20));
static_assert(L1_BYTES <= 512 * 1024 && LEFT_BYTES <= 64 * 1024 && RIGHT_BYTES <= 64 * 1024 && ACC_BYTES <= 256 * 1024);
using Acc = pto::TileAcc<float, 32, 16, 32, 1>;

inline void update(
    Scratch::Panel &panel, const BF16 *w, const BF16 *x, unsigned leading, unsigned k, unsigned index, bool fresh,
    Acc &acc
) {
    using namespace pto;
    using B = bfloat16_t;
    static_assert(!std::is_same_v<B, _Float16>, "The WSE Qwen kernel requires native BF16 in PTO CPU simulation");
    using W = Tile<TileType::Mat, B, 32, 128, BLayout::ColMajor, 32, DYNAMIC, SLayout::RowMajor, 512>;
    using X = Tile<TileType::Mat, B, 128, 16, BLayout::ColMajor, DYNAMIC, 1, SLayout::RowMajor, 512>;
    using Left = TileLeft<B, 32, 128, 32, DYNAMIC>;
    using Right = TileRight<B, 128, 16, DYNAMIC, 1>;
    using WS = Shape<1, 1, 1, 32, DYNAMIC>;
    using XS = Shape<1, 1, 1, DYNAMIC, 1>;
    using WSrc = GlobalTensor<B, WS, Stride<32 * 128, 32 * 128, 32 * 128, 128, 1>>;
    using XSrc = GlobalTensor<B, XS, Stride<128 * 16, 128 * 16, 128 * 16, 16, 1>>;
    // Each input row is copied only through its live extent. The column vector is
    // physically aligned to 16 BF16 lanes and has exactly one valid column.
    for (unsigned row = 0; row < 32; ++row)
        std::memcpy(panel.weights[row], w + row * leading, k * sizeof(BF16));
    for (unsigned j = 0; j < k; ++j)
        panel.input[j][0] = x[j];
    WSrc source_w(reinterpret_cast<B *>(panel.weights), WS(k));
    XSrc source_x(reinterpret_cast<B *>(panel.input), XS(k));
    W wm(k);
    X xm(k);
    Left left(k);
    Right right(k);
    const unsigned slot = index % 2;
    TASSIGN(wm, slot * 8192);
    TASSIGN(xm, 16384 + slot * 4096);
    TASSIGN(left, 0);
    TASSIGN(right, 0);
    TLOAD(wm, source_w);
    TLOAD(xm, source_x);
    TMOV(left, wm);
    TMOV(right, xm);
    if (fresh) TMATMUL(acc, left, right);
    else TMATMUL_ACC(acc, acc, left, right);
}

struct Projection {
    const BF16 *weights, *input;
    unsigned columns;
    Scratch::Panel (&stage)[2];
    const unsigned *boundaries;
    Acc acc;
    unsigned index{};

    Projection(const BF16 *w, const BF16 *x, unsigned k, Scratch::Panel (&panels)[2], const unsigned *cuts) :
        weights(w),
        input(x),
        columns(k),
        stage(panels),
        boundaries(cuts) {
        pto::TASSIGN(acc, 0);
    }

    // A K block reduces its shards in column order into an independent FP32 sum.
    void accumulate(unsigned begin, unsigned end, unsigned &next_boundary, float *sum) {
        while (boundaries && boundaries[next_boundary] <= begin)
            ++next_boundary;
        for (unsigned first_column = begin; first_column < end;) {
            const unsigned last_column = boundaries ? std::min(end, boundaries[next_boundary]) : end;
            for (unsigned offset = first_column; offset < last_column; offset += 128, ++index)
                update(
                    stage[index % 2], weights + offset, input + offset, columns, std::min(128u, last_column - offset),
                    index, offset == first_column, acc
                );
            for (unsigned n = 0; n < 32; ++n)
                sum[n] += acc.GetElement(n, 0);
            if (boundaries && last_column == boundaries[next_boundary]) ++next_boundary;
            first_column = last_column;
        }
    }

    template <typename Round>
    void finish(unsigned step, Round round, float *result, const float *prepared = nullptr, unsigned prepared_col = 0) {
        unsigned next_boundary = 1;
        float prior[32]{};
        for (unsigned begin = 0; begin < columns; begin += step) {
            float sum[32]{};
            if (prepared && begin == prepared_col) std::copy_n(prepared, 32, sum);
            else accumulate(begin, std::min(columns, begin + step), next_boundary, sum);
            for (unsigned n = 0; n < 32; ++n) {
                prior[n] = round(prior[n] + sum[n]);
                acc.SetElement(n, 0, prior[n]);
            }
        }
        pto::GlobalTensor<float, pto::Shape<1, 1, 1, 32, 1>, pto::Stride<32, 32, 32, 1, 1>> dst(result);
        pto::TSTORE(dst, acc);
    }
};

template <typename Round>
inline void project(
    const BF16 *weights, const BF16 *x, unsigned k, unsigned first, Scratch::Panel (&stage)[2], float *result,
    unsigned step, Round round, const float *prepared = nullptr, unsigned prepared_col = 0
) {
    Projection(weights + first * k, x, k, stage, nullptr).finish(step, round, result, prepared, prepared_col);
}
}  // namespace qwen::gemv
