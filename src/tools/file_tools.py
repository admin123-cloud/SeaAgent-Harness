from typing import Any
from pathlib import Path, PureWindowsPath, PurePosixPath
from tools.registry import ToolSpec
from pydantic import BaseModel, Field

_MAX_GLOB_RESULTS = 50

# 伪代码 / 结构契约（对齐你 read_skill.py 的风格）
def _resolve_safe_path(root: Path, rel_path: str) -> Path:
    # 0. root 本身先规范化，保证后续 is_relative_to 比较一致
    root = Path(root).resolve()
    # 1. 拒绝空路径、含 NUL 字节 '\x00'
    if not isinstance(rel_path, str) or rel_path == "":
        raise ValueError("路径不能为空")
    if "\x00" in rel_path:
        raise ValueError("路径包含非法 NUL 字节")
    # 2. 统一分隔符检查 + 拒绝绝对路径（如 C:\...、/etc/...、\\server\share）
    #    把反斜杠统一成正斜杠后再做语法检查
    normalized = rel_path.replace("\\", "/")
    # 2a. 以 / 或 \ 开头（含 UNC 前缀 //server/share）
    if normalized.startswith("/"):
        raise ValueError("禁止使用绝对路径")
    # 2b. Windows 盘符（C:、C:/...）或 UNC 的 drive 部分
    if PureWindowsPath(rel_path).drive:
        raise ValueError("禁止使用带盘符或 UNC 的路径")
    # 2c. POSIX 绝对路径（理论上 2a 已覆盖，保留双保险）
    if PurePosixPath(normalized).is_absolute():
        raise ValueError("禁止使用绝对路径")
    # 3. 拼接并 resolve（展开 ..、符号链接等）
    candidate = (root / normalized).resolve()
    # 4. 归属校验：必须仍在 root 之下
    try:
        candidate.relative_to(root)
    except ValueError:
        raise ValueError("禁止访问知识库根目录之外的路径")
    return candidate

class KbGlobInput(BaseModel):
    pattern:str = Field(description="查找的文件匹配规则")

class KbGrepInput(BaseModel):
    keyword: str = Field(description="在匹配文本文件里做大小写不敏感检索")
    glob_pattern:str = Field(description="查找的文件匹配规则",default="**/*.md")

class KbReadInput(BaseModel):
    rel_path: str
    start_line: int = Field(default = 1,ge =1,description="起始行号（从 1 开始）")
    max_lines: int = Field(default= 80,ge=1 , description="本次最多读取行数（服务端硬上限 120）")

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
        pattern = _resolve_safe_path(arguments.pattern)
        matches: list[str] = []
        for candidate in kb_root.glob(pattern):
            resolved = candidate.resolve()
            # 二次沙箱校验（防 symlink 逃逸出 kb_root）
            if not resolved.is_relative_to(kb_root):
                continue
            if not resolved.is_file():
                continue
            # .as_posix()载入标准的相对路径
            matches.append(resolved.relative_to(kb_root).as_posix())

        # 排序保证输出确定性（有利于测试断言与 Prompt 缓存稳定）
        matches.sort()
        # 去重可用 sorted(set(matches))，防某些 glob 重复命中
        unique_matches = sorted(set(matches))
        truncated = len(unique_matches) > _MAX_GLOB_RESULTS
        limited = unique_matches[:_MAX_GLOB_RESULTS]

        return {
            "matches": limited,
            "total": len(unique_matches),
            "truncated": truncated,
        }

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