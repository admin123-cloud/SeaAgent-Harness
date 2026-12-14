import os
import tempfile
from pathlib import Path
from contextlib import contextmanager
from config.mcp_settings import load_mcp_settings

def expect(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)

SAFE_KUBECONFIG_YAML = '''apiVersion: v1
kind: Config
clusters:
- name: drill
  cluster:
    server: https://127.0.0.1:6443
users:
- name: sre-agent-reader
  user:
    token: FAKE_SA_TOKEN_DO_NOT_LEAK_9988
'''

@contextmanager
def patched_env(updates: dict[str, str | None]):
    keys = ["MCP_COMMAND", "MCP_ARGS", "MCP_KUBECONFIG_PATH", "MCP_ALLOWED_TOOLS", "K8S_ALLOWED_NAMESPACES"]
    backup = {k: os.environ.get(k) for k in keys}
    try:
        for k in keys:
            os.environ.pop(k, None)
        for k, v in updates.items():
            if v is not None:
                os.environ[k] = v
        yield
    finally:
        for k, old in backup.items():
            if old is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = old

def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        safe_kc = Path(tmp) / "safe_kubeconfig.yaml"
        safe_kc.write_text(SAFE_KUBECONFIG_YAML, encoding="utf-8")

        # 1. 全未配置 -> 返回 None
        with patched_env({}):
            expect(load_mcp_settings(env_file=None) is None, "未配置时必须返回 None")

        # 2. 半残配置（有 command 无 kubeconfig/whitelist）-> 启动失败且不泄露 token
        with patched_env({"MCP_COMMAND": "kubernetes-mcp-server.exe"}):
            try:
                load_mcp_settings(env_file=None)
                raise AssertionError("半残配置必须抛 ValueError")
            except ValueError as exc:
                expect("FAKE_SA_TOKEN_DO_NOT_LEAK_9988" not in str(exc), "异常泄露了 token")

        # 3. 完整安全配置 -> 正常加载
        with patched_env({
            "MCP_COMMAND": "kubernetes-mcp-server.exe",
            "MCP_KUBECONFIG_PATH": str(safe_kc),
            "MCP_ALLOWED_TOOLS": "pods_list_in_namespace,pods_get",
            "K8S_ALLOWED_NAMESPACES": "sre-drill,default",
        }):
            cfg = load_mcp_settings(env_file=None)
            expect(cfg is not None, "合法配置不应返回 None")
    print("verify_mcp_config: ALL CHECKS PASSED")

if __name__ == "__main__":
    main()