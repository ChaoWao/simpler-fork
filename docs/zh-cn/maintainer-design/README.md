# simpler 核心设计快照

[父 Worker 如何并行调度多个 L3](review/parent-worker-dispatch.md) · 2026-12-25，main `afb44fdd4`。单机模拟对照独立子树的结果交付与同一个 Decode 的连续两轮调用。

[通信路线图与 DAG](roadmap.html) · 2026-12-27。先核对 [#3623](https://github.com/hw-native-sys/simpler/issues/3623) 的已有 KV 交接。[PyPTO #4109](https://github.com/hw-native-sys/pypto/pull/4109) 已合入，固定的运行时仍需同步 [#4048](https://github.com/hw-native-sys/simpler/pull/4048)、[#4050](https://github.com/hw-native-sys/simpler/pull/4050)。并行核查完成故障、跨轮事件隔离与根操作权限。

[父级派发与资源管理](communication-architecture.zh.html#worker-dispatch) · [两个验收场景](managing-complexity.zh.html#dispatch-review) · [任务归属](review/issue-map-2716.zh.html#dispatch-owners)。[跨层传参](communication-architecture.zh.html#worker-references)区分数据视图、域和内核。此前复现的 [#3701](https://github.com/hw-native-sys/simpler/issues/3701) 已由 [#3809](https://github.com/hw-native-sys/simpler/pull/3809) 修复，见[注册与注销](communication-architecture.zh.html#registration-check)。

[应用开发者怎样写通信程序](communication-architecture.zh.html#application-api) 对照 L3 两种执行路径与 L4 跨 L3 用法，附[可运行的双成员 AllReduce](communication-architecture.zh.html#app-demo)、[评审问题](managing-complexity.zh.html#app-review)和[验收归属](review/issue-map-2716.zh.html#app-owners)。2026-12-17 核对 main `bba6078293474ea1ccfc3258b3eafa79912010f0`。本机验证覆盖 5 个 Direct MPI 模拟场景，单元测试 677 项通过、2 项跳过。范围与退出告警见[核验证据](communication-architecture.zh.html#app-evidence)。

[一次跨卡读取的三层接口](communication-architecture.zh.html#caller-interfaces) 从应用和设备内核出发，说明 Runtime 与 Platform 如何分工。另见 [PR 评审问题](managing-complexity.zh.html#caller-review)和[验收分工](review/issue-map-2716.zh.html#interface-owners)。2026-12-17 对照 main `bba6078293474ea1ccfc3258b3eafa79912010f0` 运行定向测试，143 个 Python 和 390 个 C++ 用例通过。附双成员模拟和 CPU 队列对照，本次未做实卡或双机验收。

[部署范围与远端 L2](communication-architecture.zh.html#deployment-matrix) 以持卡主机为当前基线，计算和通信栈配套提供。L3 可以不绑定本地设备，远端 L2 的 Host 代码运行在持卡主机上。独立 CPU 集群是未来设想。2026-12-17 对照 main `89868b03aac28c692656c52987a324ecc180ae54` 核对 MPI 启动和设备初始化。

2026-12-16 的公共接口讨论以 main `eba871485dc4ef71f3d55b351a04e6c35461142b` 为基线。76 个接口与生命周期测试、16 个驱动替身测试通过。A3 单卡 Worker 运行的映射与拷贝路径各通过三轮，计数器直访对设备绑定和区间分配顺序敏感。实测范围限于该配置。核对至 main 的下一提交 `d4f074651`，其变更限于 HCOMM 兼容性检查、测试与 CI 文档。

2026-12-15 的通信域、拷贝与部署讨论以 main `96a7e26f4cb78c8c7b199b4aa6369119e59a3b9e` 为基线。后端资源归属另核对了 pto-isa `b226bae3f`。当前部署约定和资源寿命见第五章。验证包括 50 个通信域与共享相关测试，以及此前的 33 个拷贝相关测试和 L2 模拟器双向拷贝。这组验证未覆盖实卡、多机及整套独立部署。

## 阅读入口

- [A3 计数器顺序对照](communication-architecture.zh.html#binding-order) 给出主线时序与延后绑定的实际读数。[域与 Region](communication-architecture.zh.html#domain-region) 对照寻址、复用和归还。
- [CPU 进程的装载记录](communication-architecture.zh.html#host-runtime-evidence) 覆盖本机 CPU 子进程、关闭原生 MPI 的单独绑定与 Direct MPI 回环。另附 [打包实验](communication-architecture.zh.html#host-package) 和 [持卡端依赖诊断](communication-architecture.zh.html#load-tests)，仅供参考。
- [公共对象](communication-architecture.zh.html#public-objects) 说明何时持有域或 Region，何时只传引用与范围。[切换成员顺序](communication-architecture.zh.html#rank-example) 比较域内 rank 与 Worker ID。
- [实卡与接口保证](communication-architecture.zh.html#hardware-contract) 对照 A3 的 Worker 握手与独立双进程探针。[窗口寻址](communication-architecture.zh.html#window-routes) 区分映射与注册。
- [Platform 职责图](communication-architecture.zh.html#comm-boundary) 对照本机共享、两端传输与有序成员协作。[引擎资源](communication-architecture.zh.html#engine-boundary) 解释 A5 URMA 与 RDMA 的注册、队列和清理证据。
- [域与引擎的评审问题](managing-complexity.zh.html#domain-review) 和 [#3315 与 #3623 的验收分工](review/issue-map-2716.zh.html#domain-owners) 分别用于审查资源寿命和区分已有存储与新窗口。
- [通信架构与访问能力](communication-architecture.zh.html) 解释映射、建域和搬运引擎的分工。可从[拷贝接口](communication-architecture.zh.html#copy-contract)、[部署矩阵](communication-architecture.zh.html#deployment-matrix)或[异步完成](communication-architecture.zh.html#s6-2)进入。
- [如何评审拷贝路径](managing-complexity.zh.html#copy-review) 用单卡与跨卡 SDMA 说明访问条件、依赖和失败后的资源寿命。
- [通信规划与 Issue 归属](review/issue-map-2716.zh.html) 保留 #2716 的实际父链。可按[拷贝验收分工](review/issue-map-2716.zh.html#copy-owners)查看建议与待定事项。
- [跟踪树与合同交接](roadmap.html#dag) 的主线基线为 [`b7c4a3c9f`](https://github.com/hw-native-sys/simpler/commit/b7c4a3c9fb6c73cda7ef470198b24c1f8994fb8e)。
- [目标与验收索引](work-items.md) · [来源清单](goal-sources.json) · [覆盖口径](goal-coverage.md)。
- [L3+ 设计原则](l3plus-design.md) · [公共用户面](worker-memory-model/user-surface.md) · [退休合同](worker-memory-model/access-retirement-contract.md)。
- [#2714 具名复审](review/pr-2714.md)：保留 reviewed head、测试边界与合入回执。

## 能力与场景

| 能力 | 验收时要问的问题 | 跟踪方向 |
| ---- | ---------------- | -------- |
| 执行与部署 | 本地和远端是否按同一拓扑注册、派发、取消与退出？ | #2721、#2724 |
| 内存资源与访问 | 能否导入目标存储，最后一次消费后谁回收？ | #2721、#2722 |
| 链路与引擎 | 谁提交，谁搬运，谁判断完成，失败后如何复用设备？ | #2722 |

单次 L2 Run 常驻查 #2723，PD 分离查 #3181 与 #3623，双机 EP 查 #3320。每项分别记录所需能力、已有证据与下一步。

模型应用、跨仓性能与通用 Kernel/capture 不进入当前进展、下一步或依赖图。历史交接资料保留供追溯，不继续维护其业务进度。L3+ 必需的 L2 通信、资源和后端接入仍属四方向。

## 快照范围

- 2026-12-27 北京时间 09:49，路线图基线 [main `1e9754536`](https://github.com/hw-native-sys/simpler/commit/1e9754536b44b32e649f08639aabe5f744b7ec3f)。源码、模拟和实机证据分别标明适用版本。

- 通信架构前三章以 `d805d5a6`、第 4.1 至 4.4 节以 `96a7e26f4`、第 4.5 至 4.7 节和第 5.4 节回环以 `eba871485`、第 5.1 节以 `28df3a087` 为基线。复杂度文章原案例保留 `1eb879dd7`。各节单列的测试版本和候选版本仍按原记录。
- [任务归属](review/issue-map-2716.zh.html) 收录 97 个树内节点与 161 个树外开放问题，共 258 个去重 Issue。三类能力是维护建议，GitHub 按四个方向跟踪。
- 本地 16 项文档守卫通过。开放登记 326 / 326，包含 200 个 Issue 与 126 个目标为 main 的 PR。合入区间 927 个提交，对应 920 / 920 个已登记 PR。
- #2716 原生树 97 节点、96 条归属边，另核 24 个相关 Issue。路线图核对 150 个相关 main PR，128 个合入版本均在基线历史内。13 个交接节点、11 条关系与 7 条资源迁移合同关系独立于父链。
- 各项状态和硬件结论保留各自的观察日期。父子归属与执行先后分别记录。
- 2026-11-14 快照的 16 项文档守卫通过；桌面 1500 与窄屏 390 的五个视图及交互通过。模型节点回流、模型下一步回流、遗漏四方向的三项负对照均被拒绝。
- 历史目标继续保留原归属，不恢复 RA / DS / EX 本地实施轨。全仓元数据登记只防遗漏，不扩大当前维护范围。
- `.docs` 保持单一、gitignored；本目录是导出备份。来源和发布哈希见 [清单](SOURCE-MANIFEST.json)。

## 历史材料阅读规则

旧“独立 daemon”“需要 SHMEM 库”“数据面全未通”、公共额外读写权限与 COW 策略不能自动成为当前待办。mpirun、原生 CANN ACL Runtime/PTO、Buffer 存储 / Tensor 几何 / Worker 逻辑部署的边界按现行设计解释。映射、数据就绪与最后使用分别验证，旧验收不外推所有平台、拓扑或故障组合。

## 全部材料

- [communication-architecture.zh.html](communication-architecture.zh.html)
- [cpu-npu-shared-memory.md](cpu-npu-shared-memory.md)
- [cpu-npu-shared-memory/domain-member-vs-attachment.md](cpu-npu-shared-memory/domain-member-vs-attachment.md)
- [cpu-npu-shared-memory/domain-membership.md](cpu-npu-shared-memory/domain-membership.md)
- [cpu-npu-shared-memory/hardware-constraints.md](cpu-npu-shared-memory/hardware-constraints.md)
- [cpu-npu-shared-memory/w2-w5-inversion.md](cpu-npu-shared-memory/w2-w5-inversion.md)
- [cpu-npu-shared-memory/work-breakdown.md](cpu-npu-shared-memory/work-breakdown.md)
- [feature_roadmap.md](feature_roadmap.md)
- [goal-coverage.md](goal-coverage.md)
- [l3l4.md](l3l4.md)
- [l3l4/cluster-comm.md](l3l4/cluster-comm.md)
- [l3l4/inventory.md](l3l4/inventory.md)
- [l3l4/lazy-init.md](l3l4/lazy-init.md)
- [l3l4/memory-kinds.md](l3l4/memory-kinds.md)
- [l3l4/remote-startup.md](l3l4/remote-startup.md)
- [l3l4/scheduling.md](l3l4/scheduling.md)
- [logical-physical-separation.md](logical-physical-separation.md)
- [managing-complexity.zh.html](managing-complexity.zh.html)
- [roadmap.html](roadmap.html)
- [track-boundaries.md](track-boundaries.md)
- [work-items.md](work-items.md)
- [worker-memory-model.md](worker-memory-model.md)
- [worker-memory-model/access-retirement-contract.md](worker-memory-model/access-retirement-contract.md)
- [worker-memory-model/backend-matrix.md](worker-memory-model/backend-matrix.md)
- [worker-memory-model/bufferhandle-abi.md](worker-memory-model/bufferhandle-abi.md)
- [worker-memory-model/graph-execution-contract.md](worker-memory-model/graph-execution-contract.md)
- [worker-memory-model/p1b-corrected-design.md](worker-memory-model/p1b-corrected-design.md)
- [worker-memory-model/p1b-review-findings.md](worker-memory-model/p1b-review-findings.md)
- [worker-memory-model/user-surface.md](worker-memory-model/user-surface.md)
- [review/2026-09-28-cross-plan-lessons.md](review/2026-09-28-cross-plan-lessons.md)
- [review/pr-2096.md](review/pr-2096.md)
- [w2-p1b-endpoint-convergence.md](w2-p1b-endpoint-convergence.md)
- [review/pr-2635.md](review/pr-2635.md)
- [l3plus-design.md](l3plus-design.md)
- [review/parent-worker-dispatch.md](review/parent-worker-dispatch.md)
- [review/track-2716.md](review/track-2716.md)
- [review/issue-map-2716.zh.html](review/issue-map-2716.zh.html)
- [goal-sources.json](goal-sources.json)
- [review/ra-handoff.md](review/ra-handoff.md)
- [review/qwen-handoff.md](review/qwen-handoff.md)
- [review/ds-handoff.md](review/ds-handoff.md)
- [review/ex-handoff.md](review/ex-handoff.md)
- [review/pr-2714.md](review/pr-2714.md)
