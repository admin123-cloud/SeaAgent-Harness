from dataclasses import dataclass
from pathlib import Path
import re
from config.llm_settings import load_llm_settings
from config import MCPSettings,load_mcp_settings
from skills import FileSkillStore,SkillRegistry
from tools import ToolRegistry,build_file_tools,OutputRedactor,RedactionConfig
from skills.read_skill import build_read_skill_spec


_KUBECONFIG_SECRET_LINE_RE = re.compile(
    r"(?im)^\s*(?:token|client-key-data|client-certificate-data|password)\s*:\s*[\"']?([^\s\"']+)[\"']?"
)
_KUBECONFIG_TOKEN_FILE_RE = re.compile(
    r"(?im)^\s*tokenFile\s*:\s*[\"']?([^\r\n\"']+)[\"']?"
)


def _collect_static_secrets(mcp_settings: MCPSettings | None) -> tuple[str, ...]:
    """仅在组装层（bootstrap）采集静态已知密钥值供 OutputRedactor Layer 1 精确匹配；读不到时静默跳过，不阻断离线运行。"""
    secrets: list[str] = []

    # 1. LLM API Key（离线单测无 .env 时静默忽略）
    try:
        llm_key = load_llm_settings().api_key.get_secret_value().strip()
        if llm_key:
            secrets.append(llm_key)
    except Exception:
        pass

    # 2. K8s kubeconfig 内联 token / 证书私钥 + tokenFile（仅采集值，绝不打日志）
    if mcp_settings and mcp_settings.mcp_kubeconfig_path:
        kube_path = Path(mcp_settings.mcp_kubeconfig_path)
        if not kube_path.is_absolute():
            kube_path = Path(__file__).resolve().parents[1] / kube_path
        try:
            if kube_path.is_file():
                kube_text = kube_path.read_text(encoding="utf-8", errors="ignore")
                secrets.extend(m.group(1).strip() for m in _KUBECONFIG_SECRET_LINE_RE.finditer(kube_text))
                for m in _KUBECONFIG_TOKEN_FILE_RE.finditer(kube_text):
                    tf = Path(m.group(1).strip())
                    if not tf.is_absolute():
                        tf = kube_path.parent / tf
                    if tf.is_file():
                        token_val = tf.read_text(encoding="utf-8", errors="ignore").strip()
                        if token_val:
                            secrets.append(token_val)
        except OSError:
            pass

    return tuple(dict.fromkeys(s for s in secrets if s))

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
