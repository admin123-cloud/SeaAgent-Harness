import json
import tempfile
from pathlib import Path
from model.errors import MCPInvocationError
from web_app import SREWebApp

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

def fake_tester_ok(kubeconfig_path: Path, namespace: str) -> dict:
    return FAKE_PODS_RESULT

def fake_tester_secret_leak_error(kubeconfig_path: Path, namespace: str) -> dict:
    raise MCPInvocationError("MCP 工具执行返回错误，请检查集群配置或权限")

def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        kc = Path(tmp) / "kubeconfig.yaml"
        kc.write_text("apiVersion: v1\nkind: Config\nuser: FAKE_TOKEN_XYZ_999\n", encoding="utf-8")

        app = SREWebApp()
        before_incidents = len(app.list_incidents())
        res_ok = app.test_mcp_connection({"namespace": "sre-drill"}, tester=fake_tester_ok)
        expect(res_ok["ok"] and res_ok["pod_count"] == 2, f"正常测试应返回 2 个 Pod: {res_ok}")
        expect("FAKE_TOKEN_XYZ_999" not in json.dumps(res_ok), "响应泄露了凭据")
        expect(len(app.list_incidents()) == before_incidents, "测试连接不得新建或写入事件上下文")
    print("verify_web_mcp: ALL CHECKS PASSED")

if __name__ == "__main__":
    main()