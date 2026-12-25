# Copyright (c) PyPTO Contributors.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------
"""Shared CPU storage snapshots at the serialized local SubWorker boundary."""

import gc
import os
import weakref

import pytest
from simpler import Worker, WorkerSpec
from simpler.task_interface import TaskArgs
from simpler.worker import _load_py_callable_from_payload

torch = pytest.importorskip("torch")


@pytest.mark.parametrize("sharing_strategy", ["file_descriptor", "file_system"])
def test_mailbox_capture_retains_storage_snapshot_until_close(sharing_strategy):
    previous = torch.multiprocessing.get_sharing_strategy()
    torch.multiprocessing.set_sharing_strategy(sharing_strategy)
    try:
        shared = torch.zeros(12, dtype=torch.int32).share_memory_()
    finally:
        torch.multiprocessing.set_sharing_strategy(previous)
    original_pointer = shared.data_ptr()
    storage_ref = weakref.ref(shared.untyped_storage())
    ordinary = torch.zeros(1, dtype=torch.int32)
    captured = {"view": shared[2:10:2], "ordinary": ordinary}

    def callback(args):
        rank = args.scalar(0)
        captured["view"][rank] = rank + 7
        assert not captured["ordinary"].is_shared()
        captured["ordinary"].fill_(99)

    worker = Worker(
        WorkerSpec(3, children=[WorkerSpec(kind="sub", worker_id=rank) for rank in range(2)]),
        transport="mailbox",
        platform="a2a3sim",
    )
    try:
        first = worker.register(callback, kind="sub")
        second = worker.register(callback, kind="sub")
        assert shared.data_ptr() == original_pointer
        captured["view"] = torch.zeros(4, dtype=torch.int32)
        del shared
        gc.collect()
        assert storage_ref() is not None, "the serialized shared storage lost its parent owner"
        worker.init()

        def dispatch(orch, _args, _config):
            for rank in range(2):
                args = TaskArgs()
                args.add_scalar(rank)
                orch.submit_sub(first, args, worker=rank)
                orch.submit_sub(second, args, worker=rank)

        worker.run(worker.register(dispatch, kind="orch"))
        storage = storage_ref()
        assert storage is not None
        view = torch.empty(0, dtype=torch.int32).set_(storage)
        assert view.tolist() == [0, 0, 7, 0, 8, 0, 0, 0, 0, 0, 0, 0]
        assert view.data_ptr() == original_pointer
        assert ordinary.item() == 0 and not ordinary.is_shared()
        del storage, view
    finally:
        worker.close()
    gc.collect()
    assert storage_ref() is None, "successful close retained a serialized storage snapshot"


def test_live_mailbox_registration_keeps_value_copy_semantics():
    shared = torch.zeros(1, dtype=torch.int32).share_memory_()

    def callback(_args):
        shared.fill_(9)

    worker = Worker(WorkerSpec(3, children=[WorkerSpec(kind="sub")]), transport="mailbox", platform="a2a3sim")
    try:
        worker.init()
        sub = worker.register(callback, kind="sub")

        def dispatch(orch, _args, _config):
            orch.submit_sub(sub)

        worker.run(worker.register(dispatch, kind="orch"))
        assert shared.item() == 0
    finally:
        worker.close()


@pytest.mark.parametrize("requires_grad", [False, True])
def test_shared_tensor_keeps_default_pickle_metadata(requires_grad):
    shared = torch.arange(12, dtype=torch.float32).share_memory_()
    shared.requires_grad_(requires_grad)
    view = shared[2:10:2]
    view.label = "shared callback view"
    original_pointer = shared.data_ptr()

    def callback(_args):
        assert view.label == "shared callback view"
        assert view.requires_grad is requires_grad
        with torch.no_grad():
            view.add_(1)

    worker = Worker(WorkerSpec(3, children=[WorkerSpec(kind="sub")]), transport="mailbox", platform="a2a3sim")
    try:
        sub = worker.register(callback, kind="sub")
        worker.init()

        def dispatch(orch, _args, _config):
            orch.submit_sub(sub)

        worker.run(worker.register(dispatch, kind="orch"))
        assert shared.tolist() == [0, 1, 3, 3, 5, 5, 7, 7, 9, 9, 10, 11]
        assert shared.data_ptr() == original_pointer
    finally:
        worker.close()


def test_shared_conjugate_capture_keeps_logical_values():
    shared = torch.tensor([1 + 2j, 3 - 4j]).share_memory_()
    view = shared.conj()

    def callback(_args):
        assert view.tolist() == [1 - 2j, 3 + 4j]
        view.add_(1)

    worker = Worker(WorkerSpec(3, children=[WorkerSpec(kind="sub")]), transport="mailbox", platform="a2a3sim")
    try:
        sub = worker.register(callback, kind="sub")
        worker.init()

        def dispatch(orch, _args, _config):
            orch.submit_sub(sub)

        worker.run(worker.register(dispatch, kind="orch"))
        assert shared.tolist() == [2 + 2j, 4 - 4j]
    finally:
        worker.close()


@pytest.mark.parametrize("transport", ["mpi", "auto"])
@pytest.mark.direct_mpi
def test_mpi_registration_keeps_value_copy_semantics(transport, require_mpi):
    require_mpi(native=True, default_mpich=True)
    shared = torch.zeros(1, dtype=torch.int32).share_memory_()

    def callback(_args):
        shared.fill_(9)

    worker = Worker(
        WorkerSpec(3, children=[WorkerSpec(2, device_id=0), WorkerSpec(kind="sub")]),
        transport=transport,
        platform="a2a3sim",
    )
    try:
        if transport == "auto":
            assert worker._use_default_l3_mpi
        handle = worker.register(callback, kind="sub")
        payload = worker._registration_for(handle).program.payload
        _load_py_callable_from_payload(payload)(TaskArgs())
        assert shared.item() == 0
    finally:
        worker.close()


def test_shared_storage_fd_identity_mismatch_is_rejected(tmp_path):
    from simpler._callable_pickle import _rebuild_inherited_storage  # noqa: PLC0415

    source = tmp_path / "unrelated"
    source.write_bytes(bytes(64))
    fd = os.open(source, os.O_RDONLY)
    try:
        stat = os.fstat(fd)
        with pytest.raises(RuntimeError, match="FD identity differs"):
            _rebuild_inherited_storage(torch.UntypedStorage, fd, 64, (stat.st_dev, stat.st_ino + 1))
    finally:
        os.close(fd)


def _register_snapshot_without_caller_owner(worker):
    shared = torch.zeros(1, dtype=torch.int32).share_memory_()
    storage_ref = weakref.ref(shared.untyped_storage())
    captured = [shared]

    def callback(_args):
        captured[0].fill_(9)

    handle = worker.register(callback, kind="sub")
    captured.clear()
    return handle, storage_ref


def test_last_acknowledged_unregister_releases_shared_snapshot():
    worker = Worker(WorkerSpec(3, children=[WorkerSpec(kind="sub")]), transport="mailbox", platform="a2a3sim")
    shared = torch.zeros(1, dtype=torch.int32).share_memory_()
    storage_ref = weakref.ref(shared.untyped_storage())
    captured = [shared]

    def callback(_args):
        captured[0].fill_(9)

    try:
        first = worker.register(callback, kind="sub")
        second = worker.register(callback, kind="sub")
        assert first.hashid == second.hashid
        captured.clear()
        del shared
        gc.collect()
        assert storage_ref() is not None
        worker.init()
        worker.unregister(first)
        gc.collect()
        assert storage_ref() is not None
        worker.unregister(second)
        gc.collect()
        assert storage_ref() is None
    finally:
        worker.close()


def test_unconfirmed_unregister_keeps_snapshot_until_close(monkeypatch):
    from simpler._scoped_registration import Registration  # noqa: PLC0415

    worker = Worker(WorkerSpec(3, children=[WorkerSpec(kind="sub")]), transport="mailbox", platform="a2a3sim")
    handle, storage_ref = _register_snapshot_without_caller_owner(worker)
    original_control = Registration._control

    def lost_unregister(self, *args, install, **kwargs):
        if not install:
            raise TimeoutError("unregister acknowledgement lost")
        return original_control(self, *args, install=install, **kwargs)

    try:
        worker.init()
        with monkeypatch.context() as fault:
            fault.setattr(Registration, "_control", lost_unregister)
            worker.unregister(handle)
        gc.collect()
        assert storage_ref() is not None
    finally:
        worker.close()
    gc.collect()
    assert storage_ref() is None


def test_unconfirmed_teardown_keeps_snapshot_for_close_retry(monkeypatch):
    worker = Worker(WorkerSpec(3, children=[WorkerSpec(kind="sub")]), transport="mailbox", platform="a2a3sim")
    _handle, storage_ref = _register_snapshot_without_caller_owner(worker)
    original_gate = worker._check_workspace_live
    pending = True

    def unconfirmed_gate():
        nonlocal pending
        if pending:
            pending = False
            raise RuntimeError("pre-transport cleanup is unconfirmed")
        return original_gate()

    try:
        worker.init()
        with monkeypatch.context() as fault:
            fault.setattr(worker, "_check_workspace_live", unconfirmed_gate)
            with pytest.raises(RuntimeError, match="pre-transport cleanup is unconfirmed"):
                worker.close()
        gc.collect()
        assert storage_ref() is not None
    finally:
        worker.close()
    gc.collect()
    assert storage_ref() is None


def test_callback_serialization_can_read_child_topology():
    class Capture:
        def __init__(self, child):
            self.child = child

        def __getstate__(self):
            return {"rank": self.child.topology.worker_id}

        def __call__(self, _args):
            assert self.rank == 0

    spec = WorkerSpec(3, children=[WorkerSpec(name="cpu", kind="sub")])
    with Worker(spec, transport="mailbox", platform="a2a3sim") as worker:
        sub = worker.register(Capture(worker.child("cpu")), kind="sub")
        worker.init()

        def dispatch(orch, _args, _config):
            orch.submit_sub(sub)

        worker.run(worker.register(dispatch, kind="orch"))


@pytest.mark.parametrize("allocate_after_init", [False, True])
def test_registration_uses_value_copy_if_init_finishes_during_serialization(allocate_after_init):
    class Capture:
        def __init__(self, owner):
            self.owner = owner
            self.shared = None if allocate_after_init else torch.zeros(1, dtype=torch.int32).share_memory_()

        def __getstate__(self):
            if self.owner is not None:
                self.owner.init()
                self.owner = None
            if self.shared is None:
                self.shared = torch.zeros(1, dtype=torch.int32).share_memory_()
            return {"shared": self.shared}

        def __call__(self, _args):
            assert self.shared is not None
            self.shared.fill_(42)
            assert self.shared.item() == 42

    spec = WorkerSpec(3, children=[WorkerSpec(kind="sub")])
    with Worker(spec, transport="mailbox", platform="a2a3sim") as worker:
        capture = Capture(worker)
        sub = worker.register(capture, kind="sub")

        def dispatch(orch, _args, _config):
            orch.submit_sub(sub)

        worker.run(worker.register(dispatch, kind="orch"))
        assert capture.shared is not None and capture.shared.item() == 0
