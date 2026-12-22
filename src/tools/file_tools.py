from typing import Any
from pathlib import Path
from tools.registry import ToolSpec
from pydantic import BaseModel, Field

# 伪代码 / 结构契约（对齐你 read_skill.py 的风格）
def _resolve_safe_path(root: Path, rel_path: str) -> Path:
    # 1. 拒绝空路径、含 NUL 字节 '\x00'
    # 2. 统一分隔符检查 + 拒绝绝对路径（如 C:\...、/etc/...、\\server\share）
    #    注意：在 Windows 下 Path(rel_path).is_absolute() 对 "/etc/passwd" 可能返回 False！
    #    所以同时检查 rel_path.startswith(("/", "\\")) 和 PureWindowsPath(rel_path).drive
    # 3. candidate = (root / rel_path).resolve()
    # 4. if not candidate.is_relative_to(root):
    #        raise ValueError("禁止访问知识库根目录之外的路径")
    # 5. return candidate
    pass

class KbGlobInput(BaseModel):
    pattern:str = Field(description="查找的文件匹配规则")

class KbGrepInput(BaseModel):
    keyword: str = Field(description="在匹配文本文件里做大小写不敏感检索")
    glob_pattern:str = Field(description="查找的文件匹配规则")

class KbReadInput(BaseModel):
    rel_path: str
    start_line: Field(int = 1)
    max_lines: int = Field(max= 80)

def build_file_tools(kb_root: Path) -> list[ToolSpec]:
    """
    kb_glob（找文件）+ kb_grep（全文关键词检索）+ kb_read（按行区间分页读取）三个只读工具
    返回 3 个 source="builtin" 的 ToolSpec：
        kb_glob(pattern: str)：在 kb_root 内匹配相对路径（如 **/*.md），最多返回前 50 个相对路径；
        kb_grep(keyword: str, glob_pattern: str = "**/*.md")：在匹配文本文件里做大小写不敏感检索，返回 path:line_no: line_text（限制最多 30 条命中，单行截断 ≤ 200 字符）；
        kb_read(rel_path: str, start_line: int = 1, max_lines: int = 80)：读取指定文件片段，附带总行数与 truncated 标记（单次最多读取 120 行，防一次读几万行炸上下文）。
    """
    file_tool_list = []
    async def run_kb_glob_tool(raw_args: dict[str, Any]) -> dict[str, object]:
        arguments = KbGlobInput.model_validate(raw_args)
        return registry.read_for_model(arguments.load_ref)
    async def run_kb_grep_tool(raw_args: dict[str, Any]) -> dict[str, object]:
        arguments = KbGrepInput.model_validate(raw_args)
        return registry.read_for_model(arguments.load_ref)
    async def run_kb_read_tool(raw_args: dict[str, Any]) -> dict[str, object]:
        arguments = KbReadInput.model_validate(raw_args)
        return registry.read_for_model(arguments.load_ref)

    file_tool_list.append(ToolSpec(
        name="kb_glob",
        description=(
            "在只读 SRE 排障知识库根目录内按 glob 模式查找文件（例如 '**/*.md' 或 'k8s/*.md'）。"
            "当你不确定知识库有哪些文档或目录结构时，优先调用本工具列出候选相对路径。"
            "返回按路径排序的相对路径列表（最多 50 条，统一正斜杠），不读取文件内容；"
            "禁止传入绝对路径或访问知识库根目录之外的文件。"
        ),
        input_schema=KbGlobInput.model_json_schema(),
        handler=run_kb_glob_tool,
        source="builtin",
        required_permissions=frozenset(),
        risk_level="low",
        timeout_seconds=2.0,
    ))
    file_tool_list.append(ToolSpec(
        name="kb_grep",
        description=(
            "在只读 SRE 排障知识库文本文件中按关键词做大小写不敏感检索（可选 glob_pattern 限定范围，默认 '**/*.md'）。"
            "当你已有明确症状词、退出码或报错关键词（如 'OOMKilled'、'137'、'FailedScheduling'）时，优先用它快速定位手册与行号。"
            "返回 'path:line_no: line_text' 命中列表（最多 30 条，单行截断 200 字符）；"
            "本工具只读且仅限知识库根目录，定位到目标后请用 kb_read 按行区间精读上下文。"
        ),
        input_schema=KbGrepInput.model_json_schema(),
        handler=run_kb_grep_tool,
        source="builtin",
        required_permissions=frozenset(),
        risk_level="low",
        timeout_seconds=2.0,
    ))
    file_tool_list.append(ToolSpec(
        name="kb_read",
        description=(
            "按行区间分页读取只读 SRE 排障知识库中的单个文档（如 'INDEX.md' 或 'oomkilled.md'）。"
            "仅接受知识库根目录下的相对路径，禁止绝对路径与 '../' 越权路径。"
            "通过 start_line（从 1 开始）与 max_lines（默认 80，服务端硬上限 120）控制读取窗口；"
            "返回带行号的正文片段、total_lines 与 truncated 标记。若 truncated 为 true 且需要更多内容，请递增 start_line 继续分页读取。"
        ),
        input_schema=KbReadInput.model_json_schema(),
        handler=run_kb_read_tool,
        source="builtin",
        required_permissions=frozenset(),
        risk_level="low",
        timeout_seconds=2.0,
    ))
    return file_tool_list