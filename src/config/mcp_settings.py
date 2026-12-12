# src/config/mcp_settings.py 参考骨架（逻辑由你亲自完成）
from pathlib import Path
from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

class MCPSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")
    # TODO 1: 定义可选/必填配置字段（如 mcp_command, mcp_args, mcp_kubeconfig_path, mcp_allowed_tools, k8s_allowed_namespaces, mcp_baseline_hashes_path 等）
    # TODO 2: @model_validator(mode="after") 检查：若全部核心字段都为空则返回全空状态（由 load_mcp_settings 转成 None）；若仅部分填写 -> raise ValueError("MCP 配置不完整: ...")

def load_mcp_settings() -> MCPSettings | None:
    # TODO: 实例化 MCPSettings，若未启用/全未配则返回 None，否则返回实例
    ...