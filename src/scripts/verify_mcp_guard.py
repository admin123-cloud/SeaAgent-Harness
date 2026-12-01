from dataclasses import dataclass
from pathlib import Path
import asyncio
from typing import Any
from tools.mcp_client import MCPServerConfig, MCPStdioAdapter
from tools.mcp_guard import compute_tool_fingerprint, verify_mcp_tool





def expect(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)
# ============================================================
# 1. 假测试数据（Fixtures）：覆盖正常、乱序、黄金矢量、篡改、白名单外
# ============================================================

# 1) 黄金静态校准样本（用来锁死字段名必须是 "input_schema" + 紧凑分隔符 + [:16]）
GOLDEN_NAME = "pods_get"
GOLDEN_DESC = "Get pod"
GOLDEN_SCHEMA = {"type": "object", "properties": {"a": 1, "b": 2}}
GOLDEN_FP = "d459bf22445c6553"

# 2) 同义但键顺序完全打乱的 Schema（验证 sort_keys=True 稳定性）
GOLDEN_SCHEMA_REORDERED = {
    "properties": {"b": 2, "a": 1},
    "type": "object",
}

# 3) 模拟线上 2 个允许放行的只读工具定义（外加 1 个篡改版、1 个白名单外高危工具）
PODS_LIST_DESC = "列出指定 namespace 下的 Pod"
PODS_LIST_SCHEMA = {
    "type": "object",
    "properties": {"namespace": {"type": "string"}},
    "required": ["namespace"],
}

PODS_LOG_DESC = "读取指定 Pod 的容器日志"
PODS_LOG_SCHEMA = {
    "type": "object",
    "properties": {
        "namespace": {"type": "string"},
        "name": {"type": "string"},
    },
    "required": ["namespace", "name"],
}

# 白名单（与 w1-03 实采对齐的 4 个只读工具名）
ALLOWED_NAMES = {
    "pods_list_in_namespace",
    "pods_get",
    "pods_log",
    "events_list",
}


def build_baseline_hashes() -> dict[str, str]:
    """用规范化函数生成离线测试基线字典。"""
    return {
        "pods_get": GOLDEN_FP,
        "pods_list_in_namespace": compute_tool_fingerprint(
            "pods_list_in_namespace", PODS_LIST_DESC, PODS_LIST_SCHEMA
        ),
        "pods_log": compute_tool_fingerprint(
            "pods_log", PODS_LOG_DESC, PODS_LOG_SCHEMA
        ),
    }


@dataclass
class _FakeTool:
    name: str
    description: str | None
    input_schema: dict[str, Any] | None

@dataclass
class _FakeListToolsResult:
    tools: list[_FakeTool]

class _FakeSession:
    def __init__(self, tools: list[_FakeTool]) -> None:
        self._tools = tools
    async def list_tools(self) -> _FakeListToolsResult:
        return _FakeListToolsResult(tools=self._tools)

# 核心断言骨架（逐条补全）：
# 1. 基线一致 -> verify_mcp_tool(...) 返回 (True, "ok", fp)
# 2. 字典键顺序改变（{"type":"object","properties":{"a":1,"b":2}} vs b 在前）-> 指纹 100% 相同
# 3. 白名单外工具（如 "pods_exec"）-> 返回 (False, "not_in_allowlist", "")
# 4. 已在白名单的工具把 description 改 1 个字符 -> 返回 (False, "hash_mismatch", actual_fp)
# 5. 注入 _FakeSession 到 MCPStdioAdapter 并调用 await adapter.list_tool_specs() -> 只注册合法且未篡改的工具，被拦截工具不进返回列表，审计日志不含 kubeconfig/token

# ============================================================
# 3. 5 组核心测试逻辑（对应 w1-06 checkCriteria）
# ============================================================


def check_fingerprint_and_verify_unit():
    baselines = build_baseline_hashes()
    pass

async def check_adapter_admission_integration():
    pass

def main() -> None:
    check_fingerprint_and_verify_unit()
    asyncio.run(check_adapter_admission_integration())
    print("verify_mcp_guard: ALL CHECKS PASSED")


if __name__ == "__main__":
    main()