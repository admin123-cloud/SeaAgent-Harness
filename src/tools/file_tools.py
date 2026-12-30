from typing import Any
from pathlib import Path, PureWindowsPath, PurePosixPath
from tools.registry import ToolSpec
from pydantic import BaseModel, Field

_MAX_GLOB_RESULTS = 50
_MAX_GREP_MATCHES = 30
_MAX_LINE_CHARS = 200
_MAX_READ_LINES = 120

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
    except ValueError as exc:
        raise ValueError("禁止访问知识库根目录之外的路径") from exc
    return candidate

def _validate_glob_pattern(pattern: str) -> str:
    # 0. 类型与去空白
    if not isinstance(pattern, str):
        raise ValueError("glob pattern 必须是字符串")
    p = pattern.strip()
    if p == "":
        raise ValueError("glob pattern 不能为空")
    if "\x00" in p:
        raise ValueError("glob pattern 包含非法 NUL 字节")

    # 1. 拒绝绝对路径（跨平台）
    #    统一分隔符后再检查，避免 "\\" 开头、混合分隔符绕过
    normalized = p.replace("\\", "/")
    if p.startswith(("/", "\\")) or normalized.startswith("/"):
        raise ValueError("glob pattern 禁止使用绝对路径")
    if PureWindowsPath(p).drive:
        # 覆盖 C:、C:/...、\\server\share（UNC）
        raise ValueError("glob pattern 禁止包含盘符或 UNC 路径")

    # 2. 拒绝路径穿越段：统一分隔符后按 '/' 切分，出现 ".." 即拒绝
    segments = normalized.split("/")
    if any(seg == ".." for seg in segments):
        raise ValueError("glob pattern 禁止包含 '..' 路径穿越段")
    # 3. 返回校验后的 pattern（保留原样，不 resolve，不改变通配符）
    return p

def _iter_safe_files(root: Path, pattern: str) -> list[Path]:
    """在 root 内按 glob 匹配文件，返回通过沙箱校验的绝对路径，按相对 POSIX 路径排序、去重。"""
    root = Path(root).resolve()
    matches: dict[str, Path] = {}
    for candidate in root.glob(pattern):
        try:
            # 解析成真实绝对路径：折叠 . 和 ..、跟随符号链接/junction、规范化盘符
            resolved = candidate.resolve()
        except OSError:
            continue
        # 二次沙箱校验（防 symlink 逃逸出 kb_root）
        if not resolved.is_relative_to(root):
            continue
        if not resolved.is_file():
            continue
        matches[resolved.relative_to(root).as_posix()] = resolved
    return [matches[key] for key in sorted(matches)]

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
    kb_glob（找文件）+ kb_grep（全文关键词检索）+ kb_read（按行区间分页读取）三个只读工具   返回 3 个 source="builtin" 的 ToolSpec：
    """
    root = Path(kb_root).resolve()
    file_tool_list = []
    async def run_kb_glob_tool(raw_args: dict[str, Any]) -> dict[str, object]:
        """
        kb_glob(pattern: str)：在 kb_root 内匹配相对路径（如 **/*.md），最多返回前 50 个相对路径；
        :param raw_args:
        :return:
        """
        arguments = KbGlobInput.model_validate(raw_args)
        pattern = _validate_glob_pattern(arguments.pattern)

        files = _iter_safe_files(root, pattern)
        rel_paths = [p.relative_to(root).as_posix() for p in files]

        truncated = len(rel_paths) > _MAX_GLOB_RESULTS
        limited = rel_paths[:_MAX_GLOB_RESULTS]

        return {
            "matches": limited,
            "total": len(rel_paths),
            "truncated": truncated,
        }

    async def run_kb_grep_tool(raw_args: dict[str, Any]) -> dict[str, object]:
        """
        kb_grep(keyword: str, glob_pattern: str = "**/*.md")：在匹配文本文件里做大小写不敏感检索，返回 path:line_no: line_text（限制最多 30 条命中，单行截断 ≤ 200 字符）；
        :param raw_args:
        :return:
        """
        arguments = KbGrepInput.model_validate(raw_args)
        needle = arguments.keyword.strip().lower()
        if not needle:
            raise ValueError("keyword 不能为空")
        pattern = _validate_glob_pattern(arguments.glob_pattern)


        # 先收集安全且有序的文件列表（可直接抽一个小辅助函数 _iter_safe_files(root, pattern) 与 kb_glob 复用）
        safe_files = _iter_safe_files(root,pattern)

        matches: list[str] = []
        truncated = False
        for file_path in safe_files:
            rel_posix = file_path.relative_to(root).as_posix()
            try:
                text = file_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for line_no, line in enumerate(text.splitlines(), start=1):
                if needle in line.lower():
                    snippet = line.strip()[:_MAX_LINE_CHARS]
                    matches.append(f"{rel_posix}:{line_no}: {snippet}")
                    if len(matches) >= _MAX_GREP_MATCHES:
                        truncated = True
                        break
            if truncated:
                break

        return {"matches": matches, "returned": len(matches), "truncated": truncated}

    async def run_kb_read_tool(raw_args: dict[str, Any]) -> dict[str, object]:
        """
         kb_read(rel_path: str, start_line: int = 1, max_lines: int = 80)：读取指定文件片段，附带总行数与 truncated 标记（单次最多读取 120 行，防一次读几万行炸上下文）。
        :param raw_args:
        :return:
        """
        arguments = KbReadInput.model_validate(raw_args)
        target = _resolve_safe_path(root, arguments.rel_path)
        if not target.is_file():
            raise ValueError(f"文件不存在或不是普通文件: {arguments.rel_path}")

        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        total_lines = len(lines)
        if arguments.start_line > total_lines:
            return {
                "rel_path": target.relative_to(root).as_posix(),
                "start_line": arguments.start_line,
                "end_line": total_lines,
                "total_lines": total_lines,
                "truncated": False,
                "content": "",
            }
        limit = min(arguments.max_lines, _MAX_READ_LINES)
        start_idx = arguments.start_line - 1
        end_idx = start_idx + limit
        sliced = lines[start_idx:end_idx]

        content = "\n".join(
            f"{line_no}: {line}"
            for line_no, line in enumerate(sliced, start=arguments.start_line)
        )
        return {
            "rel_path": target.relative_to(root).as_posix(),
            "start_line": arguments.start_line,
            "end_line": min(end_idx, total_lines),
            "total_lines": total_lines,
            "truncated": end_idx < total_lines,
            "content": content,
        }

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