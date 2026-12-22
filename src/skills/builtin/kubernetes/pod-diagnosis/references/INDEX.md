# Kubernetes Pod 排障参考手册索引

本目录供 SreAgent 通过文件型知识库只读工具（`kb_glob` / `kb_grep` / `kb_read`）按需检索。
使用原则：**先查索引定位手册，再用 `kb_read` 按行区间分页读取，避免一次性加载全部文档撑爆上下文。**

## 症状快速导航

| 常见症状 / 退出码 | 对应手册 | 核心检索词（供 `kb_grep`） | 优先级 |
| :--- | :--- | :--- | :--- |
| 容器反复重启、`OOMKilled`、`exitCode: 137` | [oomkilled.md](oomkilled.md) | `OOMKilled`、`137`、`memory limit` | P0 |
| `CrashLoopBackOff`、`Error`、启动即退出、`exitCode: 1` / `143` | [crashloopbackoff.md](crashloopbackoff.md) | `CrashLoopBackOff`、`previous`、`探针` | P0 |
| `ImagePullBackOff`、`ErrImagePull`、`Pending`、无法调度 | [imagepull-and-pending.md](imagepull-and-pending.md) | `ImagePullBackOff`、`FailedScheduling`、`Pending` | P1 |

## 推荐排障与只读工具映射

执行实时诊断时，工具名必须以当前请求的 `available_tools` 为准（当前 K8s 只读 MCP 候选工具如下；若未注册或权限受限，必须标为「未验证项」，不得猜想结果）：

| 排查动作 | 推荐只读工具 | 备注 |
| :--- | :--- | :--- |
| 查看命名空间内 Pod 列表与状态摘要 | `pods_list_in_namespace` | 确认 `phase`、`ready`、`restarts` |
| 查看单个 Pod 详情（容器退出码/资源限制/条件） | `pods_get` | 核对 `state`、`lastState`、`resources` |
| 查看 Pod 近期事件 | `events_list` | 定位调度失败、拉镜像失败、OOM、探针失败 |
| 查看异常容器日志尾部 | `pods_log` | 关注启动报错与退出前最后堆栈 |

## 安全与脱敏红线

- 本目录手册仅指导**只读诊断**，不包含删除 Pod、修改 Deployment、扩容、删除 PVC 或移除 finalizer 等写操作指令。
- 诊断结论与引用日志中，严禁回显 API Key、Token、kubeconfig、Secret 值或未脱敏环境变量。
