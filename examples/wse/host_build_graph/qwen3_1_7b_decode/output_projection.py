# Copyright (c) PyPTO Contributors.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Static owners of Qwen output projection tiles and context packets."""

OUTPUT_COLUMN_CUTS = (0, 592, 1184, 1776, 2048)
CONTEXT_HEAD_COLUMNS = 256


def output_core(root, cores, group, lane, pes):
    return (root + 2 * (group * pes + lane)) % cores


def attention_lane_core(root, cores, lane, pes, column_cuts):
    return output_core(root, cores, len(column_cuts) - 2, lane, pes) if column_cuts else (root + lane * 8) % cores


def context_readers(cuts, head, root, cores, pes):
    width = CONTEXT_HEAD_COLUMNS
    return {
        (output_core(root, cores, group, lane, pes), head - begin // width)
        for group, (begin, end) in enumerate(zip(cuts, cuts[1:]))
        if begin < (head + 1) * width and end > head * width
        for lane in range(pes)
    }
