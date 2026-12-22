# OOMKilled（退出码 137）排查手册

## 1. 现象特征

- Pod 内容器 `lastState.terminated.reason` 为 `OOMKilled`，`exitCode` 为 `137`（`128 + 9`，即 SIGKILL）。
- Pod 可能在 `Running` 与 `CrashLoopBackOff` 之间反复切换，重启次数持续增长。
- `events_list` 中可能出现 `OOMKilling` 或 `BackOff` 事件。

> 注意：退出码 `137` 不一定 100% 都是容器内存超限，也可能是节点级 OOM Killer、外部发送 `SIGKILL` 或优雅退出超时（`terminationGracePeriodSeconds` 到期）。必须结合 `reason == "OOMKilled"` 与事件确认。

## 2. 只读排查步骤

1. **确认容器状态与退出原因（`pods_get`）**
   - 检查目标容器的 `state`、`lastState.terminated.reason`、`exitCode`、`finishedAt` 与 `restartCount`。
   - 记录该容器的 `resources.requests.memory` 和 `resources.limits.memory`。
   - 若同一工作负载有多个副本，对比健康副本与异常副本的资源配置及启动时间，判断是单实例问题还是整体容量不足。

2. **核对事件时间线（`events_list`）**
   - 查看最近是否有 `OOMKilling`、`Evicted`、`MemoryPressure` 或频繁 `BackOff` 事件。
   - 对照事件时间与 `finishedAt`，确认是否为同一轮异常。

3. **检查退出前日志（`pods_log`）**
   - 读取异常容器退出前的日志尾部，关注：
     - JVM：`OutOfMemoryError: Java heap space` / `Metaspace` / `Direct buffer memory` / 堆外内存增长；
     - Python / Node.js：大批量数据一次性加载到内存、缓存无上限、并发任务堆积；
     - 请求突增导致的瞬时大对象分配或批处理任务触发。
   - 若当前工具不支持读取上一实例日志，必须显式标为「证据缺口」。

## 3. 常见根因分类（按证据排序）

| 根因类型 | 典型证据 | 核实方向 |
| :--- | :--- | :--- |
| `memory limit` 设置过小 | 刚启动或低流量即触发 `OOMKilled`，容器 limit 明显低于进程基线 | 对照应用基线内存需求与历史峰值 |
| 运行时参数与容器限额不匹配 | 如 JVM 未设置合理 `-XX:MaxRAMPercentage` 或堆外/Metaspace 未预留空间 | 核对启动参数与容器 limit 留白比例 |
| 内存泄漏或无界缓存 | 内存随运行时间单调上升，每次重启后经过相近时长再次被杀 | 需人工在隔离环境采集 heap/profile（只读工具无法执行） |
| 流量突增 / 大载荷请求 | 重启时间点与大查询、导出任务或批量重试高度重合 | 需人工结合业务监控与网关日志确认 |
| 节点级内存压力 | 事件含 `Evicted` / `MemoryPressure` 且同节点多 Pod 异常 | 标记需节点指标权限补充验证 |

## 4. 未验证项边界（防止幻觉）

在没有监控指标工具（如 Prometheus）和节点详情权限时，以下内容**必须列为未验证项**，禁止臆测数值：
- 容器历史内存使用曲线与真实峰值；
- 节点剩余可用内存与其他 Pod 的抢占情况；
- 调高 `memory limit` 的安全上限值。

## 5. 结论输出与人工建议模板

- **观察事实**：明确列出 `exitCode`、`reason`、`restartCount`、关键事件与日志报错行。
- **可能原因**：按证据强弱排序，标注对应证据引用。
- **建议的人工动作（非自动执行）**：
  - 短期止血：经变更审批后评估是否临时上调 `limits.memory` 或下调并发/批大小；
  - 根因确认：结合监控曲线判断是基线不足还是持续泄漏，必要时在预发复现并采集内存快照。
- **验证成功的判据**：容器稳定运行 ≥ 一个完整业务周期，`restartCount` 不再增长，且内存使用率处于安全阈值内。
