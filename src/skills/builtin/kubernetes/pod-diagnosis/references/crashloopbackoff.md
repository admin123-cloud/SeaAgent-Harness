# CrashLoopBackOff 与容器反复重启排查手册

## 1. 现象特征

- Pod 列表（`pods_list_in_namespace`）显示状态为 `CrashLoopBackOff`、`Error` 或 `Running` 但长期 `0/1 Ready`，且 `restarts` 持续增长。
- Kubernetes 每次容器退出后会按指数退避策略（10s、20s、40s……上限 5 分钟）拉起新容器。

## 2. 常见退出码速查

| 退出码 (`exitCode`) | 常见含义 | 优先排查方向 |
| :--- | :--- | :--- |
| `0` | 进程正常退出但主进程提前结束 | 启动命令是否误为一次性命令或后台守护退出 |
| `1` / `2` | 应用未捕获异常、配置错误、命令行参数错误 | 优先查看容器日志（`pods_log`） |
| `126` | 命令存在但无执行权限 | 检查启动脚本权限或镜像构建变更 |
| `127` | 找不到启动命令或可执行文件 | 核对 `command`/`args` 与镜像内路径 |
| `137` | 收到 `SIGKILL` | 转查 [oomkilled.md](oomkilled.md) 或排查探针/优雅退出超时 |
| `143` | 收到 `SIGTERM` | 排查 liveness 探针失败重启、滚动更新或缩容驱逐 |

## 3. 只读排查步骤

1. **缩小范围（`pods_list_in_namespace`）**
   - 对比同工作负载其他副本：单副本异常偏向实例级数据/节点/依赖连接问题；全副本异常偏向配置、镜像、共享依赖或近期发布问题。

2. **查看容器状态与探针配置（`pods_get`）**
   - 重点检查：
     - `lastState.terminated.exitCode`、`reason`、`message`、`finishedAt`；
     - `initContainers` 状态（Init 容器失败会导致业务容器一直无法启动）；
     - `livenessProbe` / `readinessProbe` / `startupProbe` 的端口、路径与超时参数。

3. **关联事件（`events_list`）**
   - 重点识别：
     - `Unhealthy`（Liveness/Readiness/Startup 探针连续失败）；
     - `BackOff`（Back-off restarting failed container）；
     - `Failed` / `FailedMount`（ConfigMap/Secret/PVC 缺失或挂载失败，**注意：严禁读取或回显 Secret 明文**）。

4. **读取限定范围日志（`pods_log`）**
   - 读取容器日志尾部，聚焦启动最早出现的致命错误（不要只看最后一行泛化的退出信息）：
     - 配置校验失败（缺环境变量、YAML 格式错误、未知配置项）；
     - 依赖不可达（DB/Redis/MQ 连接超时、DNS 解析失败、认证失败）；
     - 端口被占用或启动耗时超过探针容忍窗口。
   - 若无法获取上一实例（`previous`）日志，明确标记「上一实例日志不可用（证据缺口）」。

## 4. 探针误杀常见判断

- 若事件频繁出现 `Liveness probe failed` 且随后 `Killing container`，而容器日志并无明显崩溃堆栈，优先怀疑：
  1. 应用启动慢但未配置 `startupProbe`，被 `livenessProbe` 过早杀死；
  2. 依赖抖动或 GC 停顿导致 `timeoutSeconds` 过短触发级联重启。

## 5. 输出边界

- 只读诊断不执行重启、回滚或修改探针操作。
- 涉及外部数据库、配置中心或发布系统变更记录时，若无对应只读工具，统一列为「未验证项」并给出人工核查命令/方向。
- 验证成功的判据：容器稳定进入 `Running` 且 `Ready=True`，观察周期内 `restartCount` 保持稳定，无新增 `BackOff`/`Unhealthy` 事件。
