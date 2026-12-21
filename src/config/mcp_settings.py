from pathlib import Path
from pydantic import model_validator, field_validator,ValidationInfo
from pydantic_settings import BaseSettings, SettingsConfigDict
import json

_UNSET = object()
_ROOT_DIR = Path(__file__).resolve().parents[2]
_ROOT_ENV = _ROOT_DIR / ".env"

def load_baseline_hashes(path: str | None) -> dict[str, str] | None:
    if not path:
        return None
    p = Path(path)
    if not p.is_absolute():      # ← 补上这 2 行，锚定仓库根目录
        p = _ROOT_DIR / p
    if not p.exists():
        raise FileNotFoundError(f"baseline_hashes file not found: {p.name}")  # 可选：顺手只打印文件名，避免暴露完整路径
    with p.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError(f"baseline_hashes must be a JSON object, got {type(data)}")
    return {str(k): str(v) for k, v in data.items()}

class MCPSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(_ROOT_ENV),
        env_file_encoding="utf-8",
        extra="ignore",
        str_strip_whitespace=True
    )
    # 二进制执行路径
    mcp_command:str |None = None
    # k8s配置文件
    mcp_kubeconfig_path:str|None = None
    mcp_allowed_tools: tuple[str, ...]|None = None
    k8s_allowed_namespaces: tuple[str, ...]|None = None

    # 可选字段
    # exe启动参数
    mcp_args: tuple[str, ...] | None = None
    # hash基线
    mcp_baseline_hashes_path: str | None = None

    @field_validator("mcp_allowed_tools", "k8s_allowed_namespaces", "mcp_args", mode="before")
    @classmethod
    def set_param(cls, v, info: ValidationInfo):
        if v is None:
            return None  # 未配置：保持 None，别变成 ()
        if isinstance(v, str) and not v.strip():
            return None
        if isinstance(v, str):
            parts = tuple(p.strip() for p in v.split(",") if p.strip())
        elif isinstance(v, (list, tuple)):
            parts = tuple(str(p).strip() for p in v if str(p).strip())  # 允许代码/测试直接传序列
        else:
            return v  # 交给 pydantic 报类型错
        if not parts:
            raise ValueError(f"{info.field_name}: 逗号分隔后没有任何非空项")
        return parts


    @model_validator(mode="after")
    def validator_param(self):
        core = {
            "mcp_command": self.mcp_command,
            "mcp_kubeconfig_path": self.mcp_kubeconfig_path,
            "mcp_allowed_tools": self.mcp_allowed_tools,
            "k8s_allowed_namespaces": self.k8s_allowed_namespaces,
        }
        all = {
            "mcp_command": self.mcp_command,
            "mcp_kubeconfig_path": self.mcp_kubeconfig_path,
            "mcp_allowed_tools": self.mcp_allowed_tools,
            "k8s_allowed_namespaces": self.k8s_allowed_namespaces,
            "mcp_args": self.mcp_args,
            "mcp_baseline_hashes_path": self.mcp_baseline_hashes_path
        }

        unset = [k for k, v in all.items() if v in (None, "")]
        # step1 6个参数全部未启用 返回None
        if  len(unset) == 6:
            return self

        # step2 只要有1个带了配置  就要检查核心4项非空
        missing  = [k for k, v in core.items() if v in (None, "")]
        if missing :
            raise ValueError(f"MCP 核心配置不完整，缺少: {missing }")

        return self


def load_mcp_settings(env_file: str | Path | None = _UNSET) -> MCPSettings | None:
    s = MCPSettings() if env_file is _UNSET else MCPSettings(_env_file=env_file)
    core = (s.mcp_command, s.mcp_kubeconfig_path, s.mcp_allowed_tools, s.k8s_allowed_namespaces)
    if all(v in (None, "") for v in core):
        return None            # 唯一合法的"未启用"
    return s