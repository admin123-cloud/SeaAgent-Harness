# ImagePullBackOff 与 Pending 调度受阻排查手册

## 1. ImagePullBackOff / ErrImagePull

### 1.1 现象特征
- Pod 长时间处于 `Pending` 或 `Waiting`，容器状态原因（`waiting.reason`）为 `ErrImagePull` 或 `ImagePullBackOff`。
- 容器尚未进入启动阶段，因此通常**没有应用日志**，核心证据在 `pods_get` 与 `events_list`。

### 1.2 只读排查步骤
1. **查看镜像引用（`pods_get`）**：核对容器镜像仓库地址、命名空间、标签或 digest 是否拼写错误或误用不存在的 tag。
2. **查看拉取事件（`events_list`）**：根据事件 message 区分失败类型：
   - `manifest unknown` / `not found`：镜像标签不存在或被清理，核对发布版本与 CI 产物；
   - `unauthorized` / `authentication required`：拉取凭据缺失、过期或无该仓库权限（**红线：禁止读取、打印或猜测 `imagePullSecrets` 明文**）；
   - `i/o timeout` / `TLS handshake timeout` / `connection refused`：节点到镜像仓库的网络、DNS 或代理异常。
3. **对比正常副本（`pods_list_in_namespace`）**：判断是新镜像本身问题还是特定节点的拉取缓存/网络异常。

---

## 2. Pod Pending（调度受阻）

### 2.1 现象特征
- Pod `phase` 为 `Pending`，`PodScheduled` 条件为 `False`，事件中常见 `FailedScheduling`。

### 2.2 常见原因与事件关键词

| 事件关键词 | 含义 | 只读排查要点 |
| :--- | :--- | :--- |
| `Insufficient cpu` / `Insufficient memory` | 集群节点可分配资源不足 | 查看 Pod `resources.requests` 是否过大（在 `pods_get` 中确认） |
| `node(s) had untolerated taint` | 节点存在污点且 Pod 无对应 toleration | 记录事件提到的 taint 键与 Pod 的 `tolerations` 配置差异 |
| `node(s) didn't match Pod's node affinity/selector` | 节点亲和性/标签选择器无匹配节点 | 记录 Pod `nodeSelector` 与亲和性约束 |
| `unbound immediate PersistentVolumeClaims` | PVC 未绑定或存储类异常 | 标记需 PVC/StorageClass 只读工具进一步验证 |
| `didn't have free ports` | `hostPort` 冲突 | 确认是否使用了宿主机端口映射 |

### 2.3 未验证项边界
- 当前只读工具集中若未提供 Node、PVC、StorageClass、Quota（`ResourceQuota`）查询能力，只能基于 Pod 与事件做定位，**必须将节点水位、PVC 状态与配额使用率列为未验证项**。
- 本手册不建议手工删除 Pod、强制驱逐或修改节点污点。
- 验证成功的判据：Pod 调度成功（`PodScheduled=True`），镜像拉取完成并进入 `Running` / `Ready=True`。
