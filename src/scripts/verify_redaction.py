import asyncio
import json
import sys
from typing import Any

from model.models import ToolCall
from tools.redaction import OutputRedactor, RedactionConfig
from tools.registry import ToolRegistry, ToolSpec


def expect(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def check_redaction_core() -> None:
    """断言 1–8：多类敏感信息脱敏、防误伤、先脱敏后截断、统计零原文与幂等性。"""
    redactor = OutputRedactor(
        RedactionConfig(
            exact_secrets=("Short", "SuperLongSecretValue_998877", "SuperLongSecret"),
        )
    )

    # 1. 跨行 PEM 私钥（完整块 + 残缺块）
    pem_secret = (
        "-----BEGIN RSA PRIVATE KEY-----\n"
        "MIIEowIBAAKCAQEA7V2FakeSecretKeyBodyLine1\n"
        "FakeSecretKeyBodyLine2==\n"
        "-----END RSA PRIVATE KEY-----"
    )
    r_pem = redactor.redact_text(f"tls dump:\n{pem_secret}\ndone")
    expect(r_pem.redacted and "MIIEowIBAAKCAQEA7V2" not in r_pem.value, f"PEM 私钥漏脱敏: {r_pem}")
    expect("pem_private_key" in r_pem.matched_rules, f"未记录 pem_private_key 规则: {r_pem.matched_rules}")

    r_pem_broken = redactor.redact_text(
        "truncated:\n-----BEGIN PRIVATE KEY-----\nUnclosedKeyPayloadXYZ123456\n"
    )
    expect(r_pem_broken.redacted and "UnclosedKeyPayloadXYZ123456" not in r_pem_broken.value, f"残缺 PEM 漏脱敏: {r_pem_broken}")

    # 2. Bearer Token / JWT / Basic Auth
    jwt_sample = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiJzcmUtYWdlbnQiLCJleHAiOjE5MDAwMDAwMDB9.SignaturePartAbcDef123456"
    auth_text = (
        f"Authorization: Bearer {jwt_sample}\n"
        "Bearer opaque_token_abcdef123456\n"
        "Authorization: Basic dXNlcjpwYXNzMTIzNDU2\n"
    )
    r_auth = redactor.redact_text(auth_text)
    for leak in (jwt_sample, "SignaturePartAbcDef123456", "opaque_token_abcdef123456", "dXNlcjpwYXNzMTIzNDU2"):
        expect(leak not in r_auth.value, f"认证凭据漏脱敏 ({leak}): {r_auth.value}")

    # 3. kubeconfig YAML 敏感字段
    kubeconfig_yaml = (
        "clusters:\n"
        "- cluster:\n"
        "    certificate-authority-data: LS0tLS1CRUdJTiBDRVJUSUZJQ0FURS0tLS0tRkFLRQ==\n"
        "users:\n"
        "- user:\n"
        "    client-key-data: LS0tLS1CRUdJTiBQUklWQVRFIEtFWS0tLS0tRkFLRQ==\n"
        "    token: k8s-sa-plain-token-xyz789\n"
    )
    r_kc = redactor.redact_text(kubeconfig_yaml)
    for leak in (
        "LS0tLS1CRUdJTiBDRVJUSUZJQ0FURS0tLS0tRkFLRQ==",
        "LS0tLS1CRUdJTiBQUklWQVRFIEtFWS0tLS0tRkFLRQ==",
        "k8s-sa-plain-token-xyz789",
    ):
        expect(leak not in r_kc.value, f"kubeconfig 敏感字段漏脱敏 ({leak}): {r_kc.value}")

    # 4. DB / Redis URL 内嵌密码（保留主机与库名便于排障）
    url_text = (
        "dsn=postgres://app_user:ProdDbP@ss99@db.internal:5432/orders "
        "cache=redis://:RedisPass888@10.0.1.9:6379/0"
    )
    r_url = redactor.redact_text(url_text)
    expect("ProdDbP@ss99" not in r_url.value and "RedisPass888" not in r_url.value, f"URL 密码漏脱敏: {r_url.value}")
    expect("db.internal:5432/orders" in r_url.value and "app_user" in r_url.value, f"正常主机信息被误伤: {r_url.value}")

    # 5. K8s Pod JSON 嵌套 env 兄弟键 & 普通敏感键
    pod_payload = {
        "metadata": {"name": "orders-api-7f9d8c", "namespace": "sre-drill"},
        "spec": {
            "volumes": [{"secret": {"secretName": "orders-db-secret"}}],
            "containers": [
                {
                    "name": "orders-api",
                    "env": [
                        {"name": "APP_ENV", "value": "production"},
                        {"name": "DB_PASSWORD", "value": "NoPatternSecret2026"},
                        {"name": "OPENAI_API_KEY", "value": "sk-proj1234567890abcdef1234"},
                    ],
                }
            ],
        },
        "status": {"phase": "CrashLoopBackOff", "exit_code": 137, "reason": "OOMKilled"},
    }
    r_pod = redactor.redact_value(pod_payload)
    dumped_pod = json.dumps(r_pod.value, ensure_ascii=False)
    expect("NoPatternSecret2026" not in dumped_pod and "sk-proj1234567890abcdef1234" not in dumped_pod, f"K8s env 漏脱敏: {dumped_pod}")
    expect("production" in dumped_pod and "orders-db-secret" in dumped_pod, f"非敏感 env 或 secretName 被误伤: {dumped_pod}")
    # 确认原对象未被原地修改
    expect(pod_payload["spec"]["containers"][0]["env"][1]["value"] == "NoPatternSecret2026", "redact_value 不应原地修改入参")

    # 6. Exact secrets：长短嵌套按长度降序，短串(<6)忽略防误伤
    r_exact = redactor.redact_text("Short text with SuperLongSecretValue_998877 inside")
    expect("SuperLongSecretValue_998877" not in r_exact.value and "Value_998877" not in r_exact.value, f"精确长串被短串切碎漏脱敏: {r_exact.value}")
    expect(r_exact.value.startswith("Short text"), f"短于 6 字符的噪声串被误伤: {r_exact.value}")

    # 7. 防误伤专项：正常 K8s 诊断信息完全原样保留
    safe_diag = {
        "pod": "pod/orders-api-7f9d8c",
        "namespace": "sre-drill",
        "state": "CrashLoopBackOff",
        "reason": "OOMKilled",
        "event": "Restarting container exit_code=137 max_tokens=2048 token_count=12",
    }
    r_safe = redactor.redact_value(safe_diag)
    expect(not r_safe.redacted and not r_safe.truncated, f"正常诊断信息被误伤: {r_safe}")
    expect(r_safe.value == safe_diag, f"正常诊断字段内容发生变化: {r_safe.value}")

    # 8. 顺序铁律验证：敏感串恰好横跨截断边界 -> 必须先脱敏再截断，绝无半截残留
    tight_redactor = OutputRedactor(RedactionConfig(max_string_chars=120, max_total_chars=500))
    boundary_text = ("A" * 100) + f" Bearer {jwt_sample} " + ("B" * 100)
    r_bound = tight_redactor.redact_text(boundary_text)
    expect(r_bound.redacted and r_bound.truncated, f"边界用例应同时标记 redacted 与 truncated: {r_bound}")
    expect("[TRUNCATED:" in r_bound.value, f"缺少 TRUNCATED 标记: {r_bound.value}")
    # 前半截、中段、后半截都绝不能漏出
    for piece in ("eyJhbGciOi", "JzcmUtYWdlbnQi", "SignaturePartAbc"):
        expect(piece not in r_bound.value, f"截断边界泄露半截密钥 ({piece}): {r_bound.value}")

    # 9. 统计元信息零原文 + 幂等性
    rules_dump = json.dumps(r_bound.matched_rules)
    expect("eyJhbGciOi" not in rules_dump, f"matched_rules 泄露了原文: {rules_dump}")
    r_again = redactor.redact_text(r_auth.value)
    expect(r_again.value == r_auth.value and not r_again.redacted, f"脱敏不满足幂等性: {r_again}")


async def check_registry_integration() -> None:
    """断言 10：接入 ToolRegistry.execute 后，内置与 MCP 工具及异常路径均不可绕过。"""
    redactor = OutputRedactor(
        RedactionConfig(
            exact_secrets=("KnownClusterRuntimeSecret_7788",),
            max_string_chars=200,
            max_total_chars=1000,
        )
    )
    reg = ToolRegistry(redactor=redactor)

    async def fake_mcp_pods_get(_args: dict[str, Any]) -> dict[str, object]:
        return {
            "pod": "orders-api-7f9d8c",
            "reason": "OOMKilled",
            "exit_code": 137,
            "env": [{"name": "DB_PASSWORD", "value": "K8sRealPass#99"}],
            "raw_log": ("L" * 180) + " token=KnownClusterRuntimeSecret_7788 " + ("Z" * 180),
        }

    reg.register(
        ToolSpec(
            name="mcp__k8s__pods_get",
            description="模拟 MCP pods_get",
            input_schema={"type": "object", "properties": {"name": {"type": "string"}}},
            handler=fake_mcp_pods_get,
            source="mcp",
        )
    )

    res = await reg.execute(
        ToolCall(call_id="c-red-1", tool_name="mcp__k8s__pods_get", arguments={"name": "orders-api-7f9d8c"})
    )
    dumped = json.dumps(res.model_dump(mode="json"), ensure_ascii=False)
    expect(res.success and res.redacted and res.truncated, f"Registry 结果状态位异常: {res}")
    expect("K8sRealPass#99" not in dumped and "KnownClusterRuntimeSecret_7788" not in dumped, f"Registry 出口泄密: {dumped}")
    expect("OOMKilled" in dumped and "orders-api-7f9d8c" in dumped and "[TRUNCATED:" in dumped, f"正常字段或截断标记缺失: {dumped}")

    # 验证异常路径 _failure_result 也走脱敏
    safe_fail = reg._failure_result(
        ToolCall(call_id="c-red-2", tool_name="mcp__k8s__pods_get", arguments={}),
        0.0,
        "连接失败: postgres://admin:SecretInError!@db:5432/prod",
        "handler_error",
    )
    expect(
        safe_fail.redacted and "SecretInError!" not in safe_fail.summary and "db:5432/prod" in safe_fail.summary,
        f"异常摘要未脱敏: {safe_fail}",
    )


def main() -> int:
    check_redaction_core()
    asyncio.run(check_registry_integration())
    print("[PASS] verify_redaction 全部 10 项离线安全断言通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())