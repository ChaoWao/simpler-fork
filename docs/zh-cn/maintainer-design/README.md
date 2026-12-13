# simpler 核心设计快照

复杂度管理设计稿以 2026-12-13 的 main `1eb879dd717595d685f0b8549407055feefdfa46` 为源码基线。文中的候选示例单独注明版本，设计建议不代表硬件验收结果。

通信架构讨论稿快照日期为 2026-12-13，硬件结论沿用已有验证，前三章的实现基线为 `d805d5a6`，第四、五章的代码核对基线为 `2a5089a6`。本次未重跑硬件。本地文档检查 11/16 通过，5 项既有问题涉及文档可达性、归属、GitHub 状态缓存和合入及开放项登记。其余材料沿用 2026-11-14 快照。当前 roadmap 仅维护 Worker L3+ 四方向：#2721 公共基础、#2722 通信与后端、#2723 L2 常驻执行、#2724 多级多机部署。当前进展、依赖与历史记录统一由 roadmap 提供；来源观察仍为 2026-11-13，main 基线 `3bcaf8d4ff86fa9d47a192d31c7fd7cb9221bc47`。

## 阅读入口

- [Simpler 如何管理复杂度](managing-complexity.zh.html) 通过四种可切换的场景、异步写入的失败分支和四方向评审清单，说明 L3+ 与 L2 通信的分工。下载后可用浏览器离线阅读。
- [通信架构讨论稿](communication-architecture.zh.html) 前三章说明平台拓扑、按链路划分的任务和组件的访问与触发关系。第四至第六章列出通信域生命周期、Platform 接口和 Runtime 调度中待完善的问题。
- [当前进展、下一步与依赖图](roadmap.html)：四方向总览、L3+、Host DDR、合同细化与责任树直接在同页交互；历史阶段和判断记录折叠阅读。
- [目标与验收索引](work-items.md) · [来源清单](goal-sources.json) · [覆盖口径](goal-coverage.md)。
- [L3+ 设计原则](l3plus-design.md) · [公共用户面](worker-memory-model/user-surface.md) · [退休合同](worker-memory-model/access-retirement-contract.md)。
- [#2714 具名复审](review/pr-2714.md)：保留 reviewed head、测试边界与合入回执。

## 四方向与下一步

| 方向 | 关注点与下一步 |
| ---- | -------------- |
| #2721 公共基础 | Buffer/Tensor/Worker、共享区间及资源寿命；收敛 #2460/#2720 及现有消费者迁移。 |
| #2722 通信与后端 | CCU 合同对齐、HBG URMA 后续、故障复发及 PCIe Host-source；Host DDR 两条路线分别验收。 |
| #2723 L2 常驻执行 | 同一 Run 的多轮 work/completion、背压、STOP/drain 与异常退出。 |
| #2724 多级多机部署 | #2791 部署迁移；结果、退出与资源释放分别确认。 |

模型应用、跨仓性能与通用 Kernel/capture 不进入当前进展、下一步或依赖图。历史交接资料保留供追溯，不继续维护其业务进度。L3+ 必需的 L2 通信、资源和后端接入仍属四方向。

## 快照范围

- #2716 原生树 43 节点 / 42 条归属边；当前保留 44 个相关 Issue、13 个交接节点 / 11 条关系及 7 条历史资源迁移合同关系。
- 当前图来源观察保留原日期；范围确认日期不能替代状态或硬件复验日期。父子归属不当作执行先后。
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
- [review/track-2716.md](review/track-2716.md)
- [goal-sources.json](goal-sources.json)
- [review/ra-handoff.md](review/ra-handoff.md)
- [review/qwen-handoff.md](review/qwen-handoff.md)
- [review/ds-handoff.md](review/ds-handoff.md)
- [review/ex-handoff.md](review/ex-handoff.md)
- [review/pr-2714.md](review/pr-2714.md)
