from contextlib import AsyncExitStack
from dataclasses import dataclass
import os
from typing import Any
from pathlib import Path

from anyio import ClosedResourceError
from mcp_types import CallToolResult

from .mcp_guard import verify_mcp_tool
from .registry import ToolHandler
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from model.errors import MCPConnectionError, MCPInvocationError,MCPAuthError
from tools.registry import ToolSpec

_ALLOWED_ENV_KEYS = ("PATH", "SYSTEMROOT", "WINDIR")

# 模块顶部常量（可按需扩展）
_AUTH_ERROR_KEYWORDS: tuple[str, ...] = (
    "401",
    "unauthorized",
    "provide credentials",
)

def _extract_error_text(result: Any) -> str:
    """仅提取 result.content 中的文本片段，绝不返回原文用于拼接异常。"""
    content = getattr(result, "content", None)
    if not content:
        return ""
    parts: list[str] = []
    # content 通常是 list[TextContent | ImageContent | ...]
    items = content if isinstance(content, (list, tuple)) else [content]
    for item in items:
        if isinstance(item, dict):
            text = item.get("text")
        else:
            text = getattr(item, "text", None)
        if isinstance(text, str):
            parts.append(text)
    return " ".join(parts)

def _is_auth_error(text: str) -> bool:
    """在函数内部转小写做关键词匹配，判断是否为鉴权失败。"""
    lowered = text.lower()
    return any(kw in lowered for kw in _AUTH_ERROR_KEYWORDS)

@dataclass(frozen=True)
class MCPServerConfig:
    server_name: str       # 例如 "k8s" -> 生成 mcp__k8s__<tool>
    command: str           # EXE 路径
    args: tuple[str, ...]  # ("--config", toml_path)
    kubeconfig: Path

def _call_result_to_dict(result:CallToolResult) -> dict[str, object]:
    return {"structured_content": result.structured_content, "content": [getattr(item, "text", str(item)) for item in result.content]}

class MCPStdioAdapter:

    def __init__(
            self,
            config: MCPServerConfig,
            allowed_names: set[str] | None = None,
            baseline_hashes: dict[str, str] | None = None,
            audit_events: list[dict[str, Any]] | None = None,
    ) -> None:
        self._config = config
        self._stack = AsyncExitStack()
        self._session: ClientSession | None = None
        self._allowed_names = allowed_names
        self._baseline_hashes = baseline_hashes
        # 重要：绝不能在形参写 audit_events=[]（Python 缺省可变参数陷阱）
        self._audit_events = audit_events if audit_events is not None else []

    def _get_stdio_env(self) -> StdioServerParameters:
        # t1 构建安全环境信息
        safe_env = {
            k: os.environ[k]
            for k in _ALLOWED_ENV_KEYS
            if k in os.environ
        }

        safe_env["KUBECONFIG"] = str(self._config.kubeconfig)

        return StdioServerParameters(
            command=str(self._config.command),
            args=[*self._config.args],
            env=safe_env,
        )

    async def connect(self) -> None:
        # T1 防止重复 connect
        if self._session is None:
            params =self._get_stdio_env()
            try:
                r, w = await self._stack.enter_async_context(stdio_client(params))
                session = await self._stack.enter_async_context(ClientSession(r, w))
                await session.initialize()
                self._session = session
            except MCPConnectionError:
                raise
            except Exception as exc:
                await self.close()
                raise MCPConnectionError("MCP 服务连接或初始化失败") from exc

    async def list_tool_specs(self) -> list[ToolSpec]:
        if self._session is None:
            raise MCPConnectionError("MCP 服务调用异常，连接可能已中断")
        # 由于_session not None 或 initialize_result 无法判断连接是否正常 干脆在调用中处理
        try:
            cmp_tools = []
            tools = (await self._session.list_tools()).tools
            for tool in tools:
                # 1) 必须在 schema.setdefault("type", "object") 之前，用原始 input_schema 做准入校验！
                if self._allowed_names is not None or self._baseline_hashes is not None:
                    ok, reason, actual_fp = verify_mcp_tool(
                        name=tool.name,
                        description=tool.description or "",
                        input_schema=tool.input_schema or {},
                        allowed_names=self._allowed_names or set(),
                        baseline_hashes=self._baseline_hashes or {},
                    )
                    if not ok:
                        event_name = (
                            "tool_rejected_not_in_allowlist"
                            if reason == "not_in_allowlist"
                            else "tool_blocked_hash_mismatch"
                        )
                        self._audit_events.append({
                            "event": event_name,
                            "server": self._config.server_name,
                            "tool": tool.name,
                            "reason": reason,
                            "expected_fp": (self._baseline_hashes or {}).get(tool.name, ""),
                            "actual_fp": actual_fp,
                        })
                        continue  # 被拦截的工具绝不生成 ToolSpec，直接跳过
                # 2) 校验通过后再补全 schema 并封装 ToolSpec
                schema = dict(tool.input_schema or {"type": "object", "properties": {}})
                schema.setdefault("type", "object")

                tool_spec = ToolSpec(
                    name= f"mcp__{self._config.server_name}__{tool.name}",
                    description=tool.description or "",
                    # 确保 schema.setdefault("type", "object")
                    input_schema= schema,
                    source="mcp",
                    handler= self._make_tool_handel(tool.name)
                )
                cmp_tools.append(tool_spec)
            return cmp_tools
        except Exception as exc:
            await self.close()
            raise MCPConnectionError("MCP 服务连接或初始化失败") from exc


    # what is 闭包函数？
    def _make_tool_handel(self,raw_name:str) -> ToolHandler:
        # 注意：必须单独拆成方法！如果在 for tool in tools 里直接 def handler(raw_args): 用外层循环变量 tool.name，
        # Python 的“闭包延迟绑定”会导致 4 个工具最终全去调最后一个工具！
        async def _invoke(raw_args: dict[str, Any]) -> dict[str, object]:
            if self._session is None:
                raise MCPConnectionError("MCP 服务尚未连接或连接已中断")
            try:
                result = await self._session.call_tool(name=raw_name, arguments=raw_args)
            except Exception as exc:
                # 注意：单次工具参数错误也可能导致 MCPError，不必每次报错都杀掉整个子进程；
                # 如需区分断连再在后续版本针对 ClosedResourceError / BrokenPipeError 触发 close()
                if isinstance(exc, ClosedResourceError):
                    await self.close()
                raise MCPInvocationError("MCP 工具调用失败") from exc
            if result.is_error:
                # 仅在函数内部提取文本并转小写做关键词匹配；
                # 绝不把 result.content 原文拼入异常字符串（可能含 SA/内网路径）
                error_text = _extract_error_text(result)
                if _is_auth_error(error_text):
                    raise MCPAuthError("MCP 工具鉴权失败（401）")
                raise MCPInvocationError("MCP 工具执行返回错误")

            return _call_result_to_dict(result)

        return _invoke

    async def close(self) -> None:
        try:
            await self._stack.aclose()
        finally:
            self._session = None
            self._stack = AsyncExitStack()
