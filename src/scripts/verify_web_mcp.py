import json
import tempfile
from pathlib import Path
from model.errors import MCPAuthError, MCPInvocationError
from web_app import SREWebApp
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from tools.registry import ToolSpec
from dataclasses import replace
from config import MCPSettings


def expect(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)

FAKE_PODS_RESULT = {
    "ok": True,
    "error_category": None,
    "namespace": "sre-drill",
    "pod_count": 2,
    "pods": [
        {"name": "crashloop-demo", "phase": "Running", "restarts": 4},
        {"name": "healthy-web", "phase": "Running", "restarts": 0},
    ],
}

class FakeAdapter:
    last_init = None
    closed = False

    def __init__(self, config, allowed_names=None, baseline_hashes=None, audit_events=None):
        FakeAdapter.last_init = (config, allowed_names, baseline_hashes)
        FakeAdapter.closed = False

    async def connect(self) -> None:
        return None

    async def close(self) -> None:
        FakeAdapter.closed = True

    async def list_tool_specs(self) -> list[ToolSpec]:
        return [
            ToolSpec(
                name="mcp__k8s__pods_list_in_namespace",
                description="list pods",
                input_schema={"type": "object", "properties": {"namespace": {"type": "string"}}, "required": ["namespace"]},
                handler=self._fake_handler,
                source="mcp",
            )
        ]

    async def _fake_handler(self, arguments: dict) -> dict:
        # 1. 强断言：检查是否把用户传的 namespace 透传下来（防写死 "sre-drill"）
        assert arguments.get("namespace") == "prod-app", f"namespace 未透传: {arguments}"
        # 2. 对齐 src/tools/mcp_client.py:_call_result_to_dict 的真实返回结构
        return {
            "structured_content": None,
            "content": ["NAME  READY  STATUS  RESTARTS\npayment-api-7d9c  1/1  Running  6"],
        }

def fake_tester_ok(kubeconfig_path: Path, namespace: str) -> dict:
    return FAKE_PODS_RESULT

def fake_tester_secret_leak_error(kubeconfig_path: Path, namespace: str) -> dict:
    raise MCPInvocationError("MCP 工具执行返回错误，请检查集群配置或权限")

def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        kc = Path(tmp) / "kubeconfig.yaml"
        kc.write_text("apiVersion: v1\nkind: Config\nuser: FAKE_TOKEN_XYZ_999\n", encoding="utf-8")

        app = SREWebApp()

        # 隔离本地 .env，显式注入测试用 MCPSettings，防止 mcp_settings 为 None
        app.deps = replace(
            app.deps,
            mcp_settings=MCPSettings(
                _env_file=None,
                mcp_command="fake-k8s-mcp.exe",
                mcp_kubeconfig_path=str(kc),
                mcp_allowed_tools=("pods_list_in_namespace",),
                k8s_allowed_namespaces=("sre-drill", "prod-app"),
                mcp_args=("--config", "fake.toml"),
            ),
        )
        before_incidents = len(app.list_incidents())

        # 1. 真实路径（FakeAdapter）完整字段断言
        with patch("web_app.MCPStdioAdapter", FakeAdapter):
            res_real = app.test_mcp_connection({"namespace": "prod-app"})
        expect(res_real["ok"] is True and res_real["pod_count"] == 1, f"FakeAdapter 解析结果异常: {res_real}")
        expect(res_real["pods"][0]["name"] == "payment-api-7d9c", f"Pod 名称提取错误: {res_real}")
        expect(FakeAdapter.closed is True, "adapter.close() 必须在 finally 中执行")

        # 2. 失败路径脱敏 + 异常时 adapter.close() 仍执行
        class FailingAdapter(FakeAdapter):
            async def list_tool_specs(self) -> list[ToolSpec]:
                raise MCPInvocationError("bearer FAKE_TOKEN_XYZ_999 failed")

        with patch("web_app.MCPStdioAdapter", FailingAdapter):
            res_fail = app.test_mcp_connection({"namespace": "prod-app"})
        expect(res_fail["ok"] is False and res_fail["error_category"] == "tool_error", f"异常分类错误: {res_fail}")
        expect("FAKE_TOKEN_XYZ_999" not in json.dumps(res_fail, ensure_ascii=False), "失败响应泄露了凭据")
        expect(FakeAdapter.closed is True, "异常路径下 adapter.close() 未在 finally 执行")

        # 3. 注入 tester 失败不泄露凭据
        res_err = app.test_mcp_connection({"namespace": "sre-drill"}, tester=fake_tester_secret_leak_error)
        expect(res_err["ok"] is False and res_err["error_category"] == "tool_error", f"tester 错误分类不对: {res_err}")
        expect("FAKE_TOKEN_XYZ_999" not in json.dumps(res_err, ensure_ascii=False), "tester 异常泄露凭据")

        # 4. 非法 namespace 边界拦截
        for bad_ns in ("", "Kube-System", "../default", 123):
            res_bad = app.test_mcp_connection({"namespace": bad_ns}, tester=fake_tester_ok)
            expect(res_bad["ok"] is False and res_bad["error_category"] == "invalid_config",
                   f"非法 namespace 未拦截: {bad_ns} -> {res_bad}")

        # 5. 401 鉴权失败路径分类与脱敏（完整走过 ToolRegistry.execute -> connect_and_list_pods 链路）
        class AuthFailingAdapter(FakeAdapter):
            async def _fake_handler(self, arguments: dict) -> dict:
                raise MCPAuthError("MCP 工具鉴权失败（401）")

        with patch("web_app.MCPStdioAdapter", AuthFailingAdapter):
            res_auth = app.test_mcp_connection({"namespace": "prod-app"})
        expect(res_auth["ok"] is False and res_auth["error_category"] == "auth_failed",
               f"401 鉴权异常分类错误: {res_auth}")
        expect("FAKE_TOKEN_XYZ_999" not in json.dumps(res_auth, ensure_ascii=False),
               "401 响应泄露了凭据")
        expect(FakeAdapter.closed is True, "401 异常路径下 adapter.close() 未在 finally 执行")

        # 6. 普通业务异常文案恰好包含 "401" 与敏感 token，不得误判为 auth_failed 且不得泄露 token
        class FalsePositive401Adapter(FakeAdapter):
            async def _fake_handler(self, arguments: dict) -> dict:
                raise MCPInvocationError("business error 401 with Bearer FAKE_TOKEN_XYZ_999")

        with patch("web_app.MCPStdioAdapter", FalsePositive401Adapter):
            res_fp = app.test_mcp_connection({"namespace": "prod-app"})
        expect(res_fp["ok"] is False and res_fp["error_category"] == "tool_error",
               f"含 401 的普通异常被误判为 {res_fp.get('error_category')}: {res_fp}")
        expect("FAKE_TOKEN_XYZ_999" not in json.dumps(res_fp, ensure_ascii=False),
               "普通异常响应泄露了凭据")
        expect(FakeAdapter.closed is True, "普通异常路径下 adapter.close() 未在 finally 执行")
    expect(len(app.list_incidents()) == before_incidents, "MCP 连接测试不应写入 IncidentRepository")
    print("verify_web_mcp: ALL CHECKS PASSED")

if __name__ == "__main__":
    main()