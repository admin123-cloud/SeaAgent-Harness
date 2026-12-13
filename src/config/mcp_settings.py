from pathlib import Path
from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

class MCPSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )
    # 二进制执行路径
    mcp_command:str |None = None
    # exe启动参数
    mcp_args:str|None = None
    # k8s配置文件
    mcp_kubeconfig_path:str|None = None

    # 可选字段
    mcp_allowed_tools: str | None = None
    k8s_allowed_namespaces:str | None = None
    mcp_baseline_hashes_path:str | None = None


    # TODO 1: 定义可选/必填配置字段（mcp_allowed_tools, k8s_allowed_namespaces, mcp_baseline_hashes_path 等）
    # TODO 2: @model_validator(mode="after") 检查：若全部核心字段都为空则返回全空状态（由 load_mcp_settings 转成 None）；若仅部分填写 -> raise ValueError("MCP 配置不完整: ...")

    @model_validator(mode="after")
    def validator_param(self):
        pass


def load_mcp_settings() -> MCPSettings | None:
    # TODO: 实例化 MCPSettings，若未启用/全未配则返回 None，否则返回实例
    # 字段由 pydantic-settings 从环境变量 / .env 读取，类型检查器看不到
    return MCPSettings()  # pyright: ignore[reportCallIssue]