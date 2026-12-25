# Copyright (c) PyPTO Contributors.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------
"""Replayable storage references in serialized, pre-fork local callbacks."""

from __future__ import annotations

import io
import os
import sys
from importlib import import_module
from typing import Any

import cloudpickle


def _rebuild_inherited_storage(storage_type, fd: int, nbytes: int, identity: tuple[int, int]):
    try:
        stat = os.fstat(fd)
    except OSError as error:
        raise RuntimeError("shared callback storage FD was not inherited by the local SubWorker") from error
    if (stat.st_dev, stat.st_ino) != identity:
        raise RuntimeError("shared callback storage FD identity differs from the registration snapshot")
    return storage_type._new_shared_fd_cpu(fd, nbytes)


def _rebuild_named_storage(storage_type, manager: bytes, name: bytes, nbytes: int):
    # Each mapping owns its reference. A registration payload can be installed
    # on several children, so there is no single-use transfer reference.
    return storage_type._new_shared_filename_cpu(manager, name, nbytes)


class _LocalCallbackPickler(cloudpickle.CloudPickler):
    def __init__(self, output: io.BytesIO) -> None:
        super().__init__(output)
        self.keepalives: dict[int, Any] = {}

    def reducer_override(self, obj):
        # Tensor integration is optional: importing the runtime never imports
        # Torch, and ordinary Python objects use cloudpickle's own reducers.
        torch = sys.modules.get("torch")
        if torch is None or not isinstance(obj, (torch.storage.TypedStorage, torch.UntypedStorage)):
            return super().reducer_override(obj)
        storage = obj._untyped_storage if isinstance(obj, torch.storage.TypedStorage) else obj
        if storage.device.type != "cpu" or not storage.is_shared():
            return super().reducer_override(obj)
        reductions = import_module("torch.multiprocessing.reductions")
        if isinstance(obj, torch.storage.TypedStorage):
            return reductions.reduce_typed_storage(obj)
        self.keepalives[id(obj)] = obj
        if obj.nbytes() == 0:
            return reductions.rebuild_storage_empty, (type(obj),)
        try:
            fd = obj._get_shared_fd()
        except RuntimeError:
            return _rebuild_named_storage, (type(obj), *obj._share_filename_cpu_())
        stat = os.fstat(fd)
        return _rebuild_inherited_storage, (type(obj), fd, obj.nbytes(), (stat.st_dev, stat.st_ino))


def dumps_local_callback(target) -> tuple[bytes, tuple[Any, ...]]:
    output = io.BytesIO()
    pickler = _LocalCallbackPickler(output)
    pickler.dump(target)
    return output.getvalue(), tuple(pickler.keepalives.values())
