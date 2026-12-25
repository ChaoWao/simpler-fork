# 父 Worker 如何并行调度多个 L3

**应用只向根 Worker 提交。独立子树应能先完成，同一子树应能按序提前入队。** 两个目标都可以沿父编排的定向派发实现。当前 [执行契约](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/docs/execution-model.md#L41-L56) 允许串行或重叠，以下目标属于性能与调度设计建议。

2026-12-25 核对 [main `afb44fdd4`](https://github.com/hw-native-sys/simpler/commit/afb44fdd4b06223bfc2fd798c8602bec2160339e)。实测范围为单机 A2/A3 CPU 模拟器、Host Build Graph、Local Mailbox 与 Direct MPI。双机、真卡、同域双卡和吞吐仍需单独验收。

## 1. 应用接口和资源归属

| 问题 | 当前主线 | 建议 |
| ---- | -------- | ---- |
| 谁接收请求 | [根 Worker 提交，子节点限定注册范围](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/docs/zh-cn/design/callable-identity-registration.md#L109-L115) | 保留一个根入口。父编排通过 [submit_next_level](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/python/simpler/orchestrator.py#L440-L459) 选择直接子节点，允许只跑 Decode。 |
| 谁管理长期资源 | [WorkerRef](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/python/simpler/_registration_scope.py#L31-L63) 支持选节点和注册。[建域](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/python/simpler/worker.py#L11965-L11978) 仍要求进入编排回调。 | 在初始化后调用 `decode.allocate_domain(...)`，由 Decode 实际持有资源。跨 Prefill 和 Decode 的域放到 L4。API 使用逻辑节点，底层按部署转发。 |
| 谁保护资源 | [主线按 Run 记录 retained 域的使用](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/python/simpler/worker.py#L12272-L12292) | `orch.allocate_domain()` 随本轮及子任务退出。Worker 资源跨轮复用。任务被接收前自动取得引用，覆盖子任务、异步引擎和回写。释放先停止接纳新使用，再等最后一次已接纳使用完成。常规路径无需 `retain_after_run` 或 `domain.request()`。 |
| 谁保证数据正确 | [用户契约](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/python/simpler/worker.py#L17640-L17656) | 应用保证输入稳定、输出与别名独占及跨卡窗口安全。复用槽位前等最后一个消费者与外部拷贝结束，或使用不同槽。需要前轮成功才开始时显式指定依赖。 |

单任务回执 [TaskCompletion](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/docs/orchestrator.md#L114-L125) 可以在父编排返回前交付，任务错误仍[记入父 Run](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/src/common/hierarchical/orchestrator.cpp#L1411-L1414)。[RunHandle.result()](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/python/simpler/worker.py#L5975-L6087) 覆盖整轮终态和清理。调度不应把这两种交付互换。

## 2. 把阻塞放进模拟 L2 内核

树为 L4 → Prefill、Decode 两个 L3，每个 L3 各带一个模拟 L2。L3 的逻辑 ID 为 25、7。每次使用独立的输入与输出，未创建通信域，未指定成功前驱。沿用 [64 × 64 浮点计算](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/examples/workers/l2/framework_kernel/kernels/aiv/value_arguments.cpp#L24-L49) 的 ABI。在临时测试内核中，第一项进入 AIV 后发出信号，等父进程放行。第二项正常计算。以信号、派发事件和结果为判据，超时只用于避免挂死。

| 父级提交 | 两个计算目标 | 第一项仍在模拟 AIV 内时，两种传输的共同观察 |
| -------- | ------------ | ------------------------------------------- |
| 同一 L4 Run | Prefill → Decode | Decode 的回调、L2 计算与任务回执全部完成。此时 Prefill 未完成。 |
| 两个 L4 Run | Prefill → Decode | 第二个提交已返回句柄。首轮 `_run_accepted` 为假，后轮 `_run_activation_authorized` 为假。首轮完成事件后才派发 Decode。 |
| 同一 L4 Run | Decode → Decode | 第二项能排进父图。随后派往 Prefill 的对照任务先返回。第二次 Decode 回调等第一次完成后才进入。 |
| 两个 L4 Run | Decode → Decode | 与跨子树的两轮观察相同。第一轮退出前，第二项还未进入 L3 回调。 |

两种传输各四组。全部放行后，两项各 4096 个输出均符合预期的 34 和 28。拆成两轮时先等后轮结果，再等前轮结果，说明前轮无需应用主动取结果才能继续。另有 [根和子节点复用编排](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/tests/ut/py/test_root_programs.py#L234-L286) 和 [子树授权](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/tests/ut/py/test_task_handles.py#L124-L168) 两组主线测试，两种传输共四例通过。

**读数含义。** 根 `submit()` 返回表示父级构图和提交已完成。调度器看到的 [ACCEPT](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/src/common/hierarchical/orchestrator.cpp#L116-L121) 表示派发已被端点确认。首轮已经进内核时，父级仍可能没有这份确认。对未提前上报的端点，运行时在[收到确定终态后补记](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/src/common/hierarchical/worker_manager.cpp#L1261-L1273)。这解释了首轮实际已执行、父级仍显示未确认的现象。

## 3. 不同子树为何跨轮等待

1. **能否派发。** [Scheduler](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/src/common/hierarchical/scheduler.cpp#L554-L596) 的普通派发以当前父 Run 为单位。后轮须走提前准备。[本地子 L3](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/python/simpler/worker.py#L10930-L10943) 使用[默认单槽](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/python/bindings/worker_bind.h#L713-L723)，[多槽才支持提前准备](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/src/common/hierarchical/worker_manager.cpp#L390-L395)。[MPI](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/src/common/hierarchical/remote_endpoint.cpp#L256-L269) 仅为远端 L2 启用这条路径。即使另一个 L3 空闲，后轮也用不上它。
2. **允许启动。** [连续前缀检查](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/src/common/hierarchical/orchestrator.cpp#L998-L1027) 要求所有更早的 Run 已结束构图、派发均被确认且无错误。它没有按子树区分本例中两个请求。
3. **能否先返回。** [普通成功终态](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/src/common/hierarchical/orchestrator.cpp#L471-L488) 要求进入 EXECUTING。当前由 [FIFO 队首晋升](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/src/common/hierarchical/orchestrator.cpp#L540-L572) 设置，晋升看[物理执行退出](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/src/common/hierarchical/orchestrator.cpp#L1416-L1432)。只放行派发仍可能挡住结果。

**建议先做这一项。** 利用现有父级调度器与每个子节点的普通执行通道。首版仅允许已经结束构图、只向一个可用子节点派发的后轮，在与所有在途前轮的目标互不相交时独立执行、交付并归还自身执行容量。同一目标保持派发顺序。保留成功依赖、直接控制、跨子树协作、Group 和有序清理约束。目标或影响范围不明时保持现有顺序。共享资源的引用保活与用户负责的数据依赖分别处理。

验收时保持 Prefill 在内核内，要求 `root.wait_any([hP, hD])` 返回 hD，`hD.result()` 成功且输出正确。继续提交多轮 Decode，检查容量归还与共享存储回收有界。另测显式前驱、失败、取消和两个目标需共同参与的任务。不得把单任务先完成计作整轮独立交付。

## 4. 同一个 Decode 为何还需要第二步

- **父级端点。** [普通通道占用时不再接收](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/src/common/hierarchical/worker_manager.cpp#L1013-L1025)，同一个父 Run 也会遇到该限制。
- **子级接收。** [本地 L3](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/python/simpler/worker.py#L5082-L5089) 在派发后[等待子 Run](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/python/simpler/worker.py#L17755-L17759)。[MPI L3](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/python/simpler/remote_l3_session.py#L2449-L2465) 同样同步执行，程序借用、调用上下文和[父取消](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/python/simpler/_parent_cancel.py#L93-L171) 都需随每次调用独立管理。
- **L3 到 L2。** [嵌套 MPI 调度](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/src/common/hierarchical/scheduler.cpp#L589-L596) 有单独分支。[现有优化](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/src/common/hierarchical/orchestrator.cpp#L906-L915) 要求当前仅一轮且已结束构图，并限于[满足条件的普通 L2 单任务](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/src/common/hierarchical/worker_manager.cpp#L974-L1009)。[同域 MPI 提前启动](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/python/simpler/worker.py#L12182-L12214) 另有限制，包括控制根为 L3。

建议每次父派发对应一个子 Run，按请求编号跟踪接收、启动、回写与终态。构图仍串行，前一轮设备执行时允许构建和准备下一轮。首版以两个在途请求为验收，实际数量服从可用资源，只有一个槽时按序执行。不能用收到请求代替 L2 已入队，或将未确认退出视作可以释放。

验收分两道门。第一道扣住第 16 轮设备完成，要求第 17 轮已进入 Decode 回调、两张卡都报告原生入队。第二道只放行 16，保持 17 阻塞，要求 16 可独立交付。分别测普通参数、同域双槽、逐卡与 Group/SPMD，加入一槽、显式前驱、失败、单轮取消、在途申请释放与失联清理对照。

## 5. 现有工作与近期选择

- [#3830](https://github.com/hw-native-sys/simpler/issues/3830) 规定根发起、逐层派发。当前服务可以在[一个常驻父编排里按请求派发并观察单任务](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/examples/workers/l4/direct_mpi_tasks/main.py#L124-L166)。同一父 Run 共享出错范围，持续接收请求应走应用队列。父回调未返回时，另一线程的提交仍受[构图互斥](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/python/simpler/worker.py#L17880-L17903)约束。
- [#3181](https://github.com/hw-native-sys/simpler/issues/3181) 的 PD 任务需要区分独立请求与同一请求的 KV 就绪依赖。前者适合独立执行，后者保留显式就绪条件。
- [#3772](https://github.com/hw-native-sys/simpler/pull/3772) 覆盖[一个嵌套 L3 Run 内的连续 L2 单任务](https://github.com/hw-native-sys/simpler/blob/afb44fdd4b06223bfc2fd798c8602bec2160339e/docs/direct-mpi/protocol.md#L405-L417)。目标为 main 的 [#3977](https://github.com/hw-native-sys/simpler/pull/3977) 在 [357d7a515](https://github.com/hw-native-sys/simpler/blob/357d7a515c9a18d314bed3d178dd8a01af528e9c/tests/st/worker/test_a5_direct_mpi.py#L67-L132) 将这一能力扩到 A5。嵌套用例每次 L4 提交向 L3 交付一批四个 L2 任务，本批结果返回后才继续。它的[协议](https://github.com/hw-native-sys/simpler/blob/357d7a515c9a18d314bed3d178dd8a01af528e9c/docs/direct-mpi/protocol.md#L405-L417)仍是一次处理一个父请求。
- 目标为 main 的 [#3944](https://github.com/hw-native-sys/simpler/pull/3944) 在 [e507db10e](https://github.com/hw-native-sys/simpler/blob/e507db10e0b9f56da1abd6736e0e85673bfc27be/python/simpler/worker.py#L11804-L11865) 提供 Worker 持有的 L3–L2 通信区复用。验收看分配、借用与释放，另用上面两组门控判断执行并行性。
