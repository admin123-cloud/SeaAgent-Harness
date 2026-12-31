from dataclasses import dataclass
from pathlib import Path

from config import MCPSettings,load_mcp_settings
from skills import FileSkillStore,SkillRegistry
from tools import ToolRegistry,build_file_tools,OutputRedactor,RedactionConfig
from skills.read_skill import build_read_skill_spec


@dataclass(frozen=True)
class AgentDeps:
    """ Agent 运行时需要的依赖打包 """
    tool_registry: ToolRegistry
    skill_registry: SkillRegistry
    mcp_settings:MCPSettings | None = None

def build_deps() -> AgentDeps:
    # 1.找到根路径
    src_dir = Path(__file__).resolve().parent

    # 2.构建SkillRegistry skill注册器
    skill_registry = SkillRegistry(
        builtin=FileSkillStore(src_dir / "skills" / "builtin", source="builtin", read_only=True),
        team=FileSkillStore(src_dir.parent / ".sre-agent-data" / "skills"),
    )

    mcp_settings = load_mcp_settings()
    redactor = OutputRedactor(RedactionConfig(exact_secrets=_collect_static_secrets(mcp_settings)))
    tool_registry = ToolRegistry(redactor = redactor)
    tool_registry.register(build_read_skill_spec(skill_registry))
    for spec in build_file_tools(src_dir / "skills" / "builtin" / "kubernetes" / "pod-diagnosis" / "references"):
        tool_registry.register(spec)

    return AgentDeps(tool_registry, skill_registry,mcp_settings)
