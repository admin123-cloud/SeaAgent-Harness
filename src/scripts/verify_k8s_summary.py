import asyncio
from pathlib import Path
from typing import Any

from bootstrap import build_deps
from model.models.tool_call import ToolCall
from tools.k8s_summary import (
    clamp_log_arguments,
    summarize_events,
    summarize_logs,
    summarize_pod,
)
from tools.redaction import OutputRedactor, RedactionConfig
from tools.registry import ToolRegistry, ToolSpec


def expect(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


async def run_checks() -> None:
    # 1. pods_get 摘要：保留 env_names、状态/退出码/resources，彻底剔除明文 env 值、annotations、重复 YAML
    secret_db_pwd = "SuperSecret_DB_Pwd_998877"
    pod_raw = {
        "structured_content": {
            "metadata": {
                "name": "orders-api-7f8b",
                "namespace": "sre-drill",
                "uid": "uid-should-not-appear",
                "annotations": {"kubectl.kubernetes.io/last-applied-configuration": "HUGE_BLOB"},
                "ownerReferences": [{"kind": "ReplicaSet", "name": "orders-api-7f8b", "uid": "owner-uid"}],
            },
            "spec": {
                "nodeName": "worker-01",
                "volumes": [{"name": "app-secret-vol", "secret": {"secretName": "db-creds"}}],
                "containers": [
                    {
                        "name": "app",
                        "image": "registry.internal/orders:v1.2.3",
                        "resources": {
                            "requests": {"memory": "256Mi", "cpu": "100m"},
                            "limits": {"memory": "512Mi", "cpu": "500m"},
                        },
                        "env": [
                            {"name": "APP_ENV", "value": "prod"},
                            {"name": "DB_PASSWORD", "value": secret_db_pwd},
                            {"name": "JWT_KEY", "valueFrom": {"secretKeyRef": {"name": "jwt", "key": "secret"}}},
                        ],
                    }
                ],
            },
            "status": {
                "phase": "Running",
                "conditions": [{"type": "Ready", "status": "False", "reason": "ContainersNotReady"}],
                "containerStatuses": [
                    {
                        "name": "app",
                        "ready": False,
                        "restartCount": 5,
                        "image": "registry.internal/orders:v1.2.3",
                        "state": {"waiting": {"reason": "CrashLoopBackOff", "message": "back-off 40s restarting"}},
                        "lastState": {"terminated": {"reason": "OOMKilled", "exitCode": 137}},
                    }
                ],
            },
        },
        # 模拟 kubernetes-mcp-server 同时返回一份带明文密码的 YAML 文本
        "content": [f"apiVersion: v1\nkind: Pod\nenv:\n  - name: DB_PASSWORD\n    value: {secret_db_pwd}"],
    }
    pod_summary = summarize_pod(pod_raw)
    pod_str = str(pod_summary)
    expect("DB_PASSWORD" in pod_summary["containers"][0]["env_names"], f"缺少 env_names: {pod_summary}")
    expect(secret_db_pwd not in pod_str, f"严重漏洞：pods_get 摘要泄露明文密码！{pod_summary}")
    expect("HUGE_BLOB" not in pod_str and "uid-should-not-appear" not in pod_str, f"未裁剪 annotations/uid: {pod_summary}")
    expect(pod_summary["container_statuses"][0]["last_state"]["exit_code"] == 137, f"缺失退出码 137: {pod_summary}")
    expect(pod_summary["container_statuses"][0]["last_state"]["reason"] == "OOMKilled", f"缺失 OOMKilled: {pod_summary}")

    # 2. events_list 摘要：Warning 优先 + 按时间倒序 + max_items 限流 + truncated=True
    events_raw = {
        "structured_content": {
            "items": [
                {"type": "Normal", "reason": "Scheduled", "count": 1, "lastTimestamp": "2026-12-31T10:05:00Z", "message": "Assigned"},
                {"type": "Normal", "reason": "Pulled", "count": 1, "lastTimestamp": "2026-12-31T10:06:00Z", "message": "Pulled image"},
                {"type": "Warning", "reason": "BackOff", "count": 4, "lastTimestamp": "2026-12-31T10:04:00Z", "message": "Back-off restarting"},
                {"type": "Warning", "reason": "OOMKilling", "count": 2, "lastTimestamp": "2026-12-31T10:07:00Z", "message": "Memory cgroup out of memory"},
            ]
        }
    }
    ev_summary = summarize_events(events_raw, max_items=3)
    expect(ev_summary["total"] == 4 and ev_summary["returned"] == 3 and ev_summary["truncated"] is True, f"events 截断计数错误: {ev_summary}")
    expect(ev_summary["events"][0]["reason"] == "OOMKilling" and ev_summary["events"][1]["reason"] == "BackOff", f"Warning 优先或时间倒序失败: {ev_summary}")
    expect(ev_summary["events"][2]["reason"] == "Pulled", f"Normal 未按时间倒序保留最新: {ev_summary}")

    # 3. pods_log 摘要：中文 + Emoji 多字节 UTF-8 安全尾部截断 + 保留最新错误行
    log_lines = [f"第{i}行 正常启动日志 🚀 检查配置完成" for i in range(1, 40)]
    log_lines.append("FATAL: 数据库连接失败 OOMKilled exit_code=137 🔥")
    log_summary = summarize_logs({"content": ["\n".join(log_lines)]}, max_lines=20, max_bytes=120)
    expect(log_summary["truncated"] is True, f"超限日志应标记 truncated=True: {log_summary}")
    expect(log_summary["returned_bytes"] <= 120, f"超过字节上限: {log_summary}")
    expect("exit_code=137 🔥" in log_summary["content"], f"未保留末尾关键错误行: {log_summary}")

    # 4. pods_log 顺序铁律：先脱敏后截断（跨截断边界 PEM 私钥绝不泄露半截原串）
    pem_secret = (
        "-----BEGIN RSA PRIVATE KEY-----\n"
        "MIIEowIBAAKCAQEA_SUPER_SENSITIVE_HEAD_CHUNK_1111111111111111\n"
        "MIIEowIBAAKCAQEA_SUPER_SENSITIVE_TAIL_CHUNK_2222222222222222\n"
        "-----END RSA PRIVATE KEY-----"
    )
    redactor = OutputRedactor(RedactionConfig())
    pem_log = f"INFO boot\n{pem_secret}\nERROR crash_end"
    safe_log = summarize_logs(
        {"content": [pem_log]},
        max_lines=10,
        max_bytes=80,
        text_redactor=lambda s: str(redactor.redact_text(s).value),
    )
    expect("SUPER_SENSITIVE_TAIL_CHUNK" not in safe_log["content"], f"严重漏洞：截断导致半截 PEM 泄露！{safe_log}")
    expect("ERROR crash_end" in safe_log["content"], f"日志末尾丢失: {safe_log}")

    # 5. pods_log 入参前置钳位（默认 100，最大 200）
    expect(clamp_log_arguments({"namespace": "sre-drill", "name": "p1"})["tail"] == 100, "未传 tail 应默认 100")
    expect(clamp_log_arguments({"namespace": "sre-drill", "name": "p1", "tail": 9999})["tail"] == 200, "超大 tail 应钳位到 200")

    # 6. ToolRegistry 端到端管道联动（注册 mcp__k8s__pods_get / mcp__k8s__pods_log，确认出口已摘要且已脱敏）
    captured_log_args: dict[str, Any] = {}

    async def fake_pods_get(_args: dict[str, Any]) -> dict[str, object]:
        return pod_raw

    async def fake_pods_log(args: dict[str, Any]) -> dict[str, object]:
        captured_log_args.update(args)
        return {"content": [pem_log]}

    reg = ToolRegistry(redactor=OutputRedactor(RedactionConfig(exact_secrets=(secret_db_pwd,))))
    reg.register(
        ToolSpec(
            name="mcp__k8s__pods_get",
            description="fake pods_get",
            input_schema={"type": "object", "properties": {"namespace": {"type": "string"}, "name": {"type": "string"}}},
            handler=fake_pods_get,
            source="mcp",
        )
    )
    reg.register(
        ToolSpec(
            name="mcp__k8s__pods_log",
            description="fake pods_log",
            input_schema={"type": "object", "properties": {"namespace": {"type": "string"}, "name": {"type": "string"}, "tail": {"type": "integer"}}},
            handler=fake_pods_log,
            source="mcp",
        )
    )

    r_pod = await reg.execute(ToolCall(call_id="s-1", tool_name="mcp__k8s__pods_get", arguments={"namespace": "sre-drill", "name": "orders-api-7f8b"}))
    expect(r_pod.success and secret_db_pwd not in str(r_pod.data), f"Registry pods_get 管道未拦截明文密码: {r_pod}")
    expect("env_names" in str(r_pod.data) and "DB_PASSWORD" in str(r_pod.data), f"Registry pods_get 未走摘要化: {r_pod}")

    r_log = await reg.execute(ToolCall(call_id="s-2", tool_name="mcp__k8s__pods_log", arguments={"namespace": "sre-drill", "name": "orders-api-7f8b", "tail": 5000}))
    expect(r_log.success and captured_log_args.get("tail") == 200, f"Registry 未前置钳位 pods_log tail=5000 -> 200: {captured_log_args}")
    expect("SUPER_SENSITIVE_TAIL_CHUNK" not in str(r_log.data), f"Registry pods_log 泄露敏感信息: {r_log}")

    # 7. bootstrap.py 已挂载 kb_glob / kb_grep / kb_read（且根目录锚定在 references）
    deps = build_deps()
    tool_names = {spec.name for spec in deps.tool_registry.list_tool_specs()}
    expect({"read_skill", "kb_glob", "kb_grep", "kb_read"}.issubset(tool_names), f"bootstrap 未完整挂载文件工具: {tool_names}")
    r_kb = await deps.tool_registry.execute(ToolCall(call_id="s-3", tool_name="kb_glob", arguments={"pattern": "**/*.md"}))
    expect(r_kb.success and "INDEX.md" in str(r_kb.data) and "SKILL.md" not in str(r_kb.data), f"kb_root 范围不正确（不应扫出 SKILL.md）: {r_kb.data}")

    # 8. pod-diagnosis/SKILL.md:72 旧工具名已清理并对齐 mcp__k8s__*
    skill_md = Path(__file__).resolve().parents[1] / "skills" / "builtin" / "kubernetes" / "pod-diagnosis" / "SKILL.md"
    skill_text = skill_md.read_text(encoding="utf-8")
    for old_name in ("k8s_list_pods", "k8s_describe_pod", "k8s_get_events", "k8s_get_pod_logs"):
        expect(old_name not in skill_text, f"SKILL.md 仍残留旧工具名 {old_name}")
    for new_name in ("mcp__k8s__pods_list_in_namespace", "mcp__k8s__pods_get", "mcp__k8s__events_list", "mcp__k8s__pods_log"):
        expect(new_name in skill_text, f"SKILL.md 未包含新工具名 {new_name}")

    print("verify_k8s_summary: ALL 8 CHECKS PASSED")


if __name__ == "__main__":
    asyncio.run(run_checks())