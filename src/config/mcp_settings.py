from pathlib import Path
from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
_UNSET = object()

class MCPSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )
    # 二进制执行路径
    mcp_command:str |None = None
    # k8s配置文件
    mcp_kubeconfig_path:str|None = None
    mcp_allowed_tools: str | None = None
    k8s_allowed_namespaces:str | None = None

    # 可选字段
    # exe启动参数
    mcp_args:str|None = None
    # hash基线
    mcp_baseline_hashes_path:str | None = None


    @model_validator(mode="after")
    def validator_param(self):
        core = {
            "mcp_command": self.mcp_command,
            "mcp_kubeconfig_path": self.mcp_kubeconfig_path,
            "mcp_allowed_tools": self.mcp_allowed_tools,
            "k8s_allowed_namespaces": self.k8s_allowed_namespaces,
        }

        filled = [k for k, v in core.items() if v not in (None, "")]
        # 全空：合法（未启用），交给 load_mcp_settings 转 None
        if not filled:
            return self

        # 部分填写：fail-closed，直接拒绝
        if len(filled) < len(core):
            missing = [k for k in core if k not in filled]
            raise ValueError(f"MCP 核心配置不完整，缺少: {missing}")

        # 核心齐全，校验可选项（fail-closed：缺就拒绝）
        # if not self.mcp_args or not self.mcp_baseline_hashes_path:
        #     raise ValueError("MCP 配置不完整: 检查允许启动工具和允许使用的工作空间")

        return self


def load_mcp_settings(env_file: str | Path | None = _UNSET) -> MCPSettings | None:
    s = MCPSettings() if env_file is _UNSET else MCPSettings(_env_file=env_file)
    core = (s.mcp_command, s.mcp_kubeconfig_path, s.mcp_allowed_tools, s.k8s_allowed_namespaces)
    if all(v in (None, "") for v in core):
        return None            # 唯一合法的"未启用"
    return s