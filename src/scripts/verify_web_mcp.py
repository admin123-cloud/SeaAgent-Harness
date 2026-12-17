import json
import tempfile
from pathlib import Path
from model.errors import MCPInvocationError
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

        # 真实请求
        res_ok = app.test_mcp_connection({"namespace": "sre-drill"})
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

        # 1. 测真实路径（不传 tester），单独用 res_real 接并强断言
        with patch("web_app.MCPStdioAdapter", FakeAdapter):
            res_real = app.test_mcp_connection({"namespace": "prod-app"})
        expect(res_real["ok"] is True, f"FakeAdapter 真实路径应成功: {res_real}")
        expect(FakeAdapter.closed is True, "adapter.close() 必须在 finally 中执行")

        # 2. 保留原有的 tester 桩验证
        res_ok = app.test_mcp_connection({"namespace": "sre-drill"}, tester=fake_tester_ok)
        expect(res_ok["ok"] and res_ok["pod_count"] == 2, f"正常测试应返回 2 个 Pod: {res_ok}")
        expect("FAKE_TOKEN_XYZ_999" not in json.dumps(res_ok), "响应泄露了凭据")
        expect(len(app.list_incidents()) == before_incidents, "测试连接不得新建或写入事件上下文")
    print("verify_web_mcp: ALL CHECKS PASSED")

if __name__ == "__main__":
    main()