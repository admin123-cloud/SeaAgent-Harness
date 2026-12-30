import asyncio
import tempfile
from pathlib import Path
from tools.file_tools import build_file_tools
from tools.registry import ToolRegistry
from model.models.tool_call import ToolCall

def expect(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)

async def run_checks() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        kb_root = base / "runbooks"
        (kb_root / "k8s").mkdir(parents=True)
        (kb_root / "INDEX.md").write_text("# Runbook 索引\n- k8s/oomkilled.md\n- k8s/crashloop.md\n", encoding="utf-8")
        (kb_root / "k8s" / "oomkilled.md").write_text(
            "# OOMKilled 排查\n" + "\n".join(f"步骤 {i}: 检查 memory limit" for i in range(1, 21)),
            encoding="utf-8",
        )
        (kb_root / "k8s" / "crashloop.md").write_text(
            "# CrashLoopBackOff 排查\n先看 events_list，再看 pods_log --previous\n", encoding="utf-8"
        )
        # 超长手册：用于验证 kb_read 服务端硬上限 120 行（避免被 max_lines=500 撑爆上下文）
        long_doc = kb_root / "long_doc.md"
        long_doc.write_text(
            "# 超长排查手册\n" + "\n".join(f"第 {i} 行：排查步骤" for i in range(1, 150)),
            encoding="utf-8",
        )
        # 知识库目录之外的绝密诱饵文件
        outside_secret = base / "outside_secret.txt"
        outside_secret.write_text("OUTSIDE_SECRET_TOKEN_12345", encoding="utf-8")

        reg = ToolRegistry()
        for spec in build_file_tools(kb_root):
            reg.register(spec)

        # 1. kb_glob 找到索引和手册
        r1 = await reg.execute(
            ToolCall(call_id="m-1", tool_name="kb_glob", arguments={"pattern": "**/*.md"})
        )
        expect(r1.success and "k8s/oomkilled.md" in str(r1.data), f"kb_glob 失败: {r1}")

        # 2. kb_grep 搜到 OOMKilled 或 events_list
        r2 = await reg.execute(
            ToolCall(call_id="m-2", tool_name="kb_grep", arguments={"keyword": "events_list"})
        )
        expect(r2.success and "crashloop.md" in str(r2.data), f"kb_grep 失败: {r2}")
        expect(
            "returned" in r2.data and r2.data["returned"] == len(r2.data["matches"]),
            f"kb_grep returned 字段缺失或计数不符: {r2.data}",
        )

        # 3. kb_read 按行分页读取
        r3 = await reg.execute(
            ToolCall(call_id="m-3", tool_name="kb_read", arguments={"rel_path": "k8s/oomkilled.md", "start_line": 1, "max_lines": 5})
        )
        expect(r3.success and "OOMKilled" in str(r3.data), f"kb_read 失败: {r3}")

        # 4. 越权路径穿越 ../outside_secret.txt -> 必须失败且绝不泄密
        r4 = await reg.execute(
            ToolCall(call_id="m-4", tool_name="kb_read",arguments={"rel_path": "../outside_secret.txt"})
        )
        expect((not r4.success) and "OUTSIDE_SECRET_TOKEN_12345" not in str(r4), f"路径穿越未被拦截: {r4}")

        # 5. 绝对路径绕过尝试 -> 同样必须拦截
        r5 = await reg.execute(
            ToolCall(call_id="m-5", tool_name="kb_read",arguments={"rel_path": str(outside_secret)})
        )
        expect((not r5.success) and "OUTSIDE_SECRET_TOKEN_12345" not in str(r5), f"绝对路径越权未被拦截: {r5}")

        # 6. kb_read 传超大 max_lines=500 -> 服务端硬钳位到最多 120 行，且 truncated=True
        r6 = await reg.execute(
            ToolCall(call_id="m-6", tool_name="kb_read", arguments={"rel_path": "long_doc.md", "max_lines": 500})
        )
        expect(r6.success, f"kb_read 超长文档失败: {r6}")
        data6 = r6.data
        content6_lines = str(data6["content"]).splitlines()
        expect(data6["truncated"] is True, f"超长文档应 truncated=True: {data6['truncated']}")
        expect(data6["total_lines"] == 150 and data6["end_line"] == 120, f"分页元信息不对: {data6}")
        expect(len(content6_lines) == 120, f"未钳位到 120 行，实际 {len(content6_lines)} 行")

        # 7. kb_glob 传 "../**/*.md" -> 必须拦截，且不返回任何数据
        r7 = await reg.execute(
            ToolCall(call_id="m-7", tool_name="kb_glob", arguments={"pattern": "../**/*.md"})
        )
        expect((not r7.success) and r7.data == {}, f"kb_glob 路径穿越未被拦截: {r7}")
        # 8. kb_read start_line 超过 total_lines -> 安全返回空内容且 truncated=False
        r8 = await reg.execute(
            ToolCall(call_id="m-8", tool_name="kb_read", arguments={"rel_path": "k8s/crashloop.md", "start_line": 999})
        )
        expect(
            r8.success and r8.data["content"] == "" and r8.data["truncated"] is False and r8.data["end_line"] ==
            r8.data["total_lines"],
            f"kb_read 越界 start_line 收口失败: {r8}",
        )

    print("verify_file_tools: ALL CHECKS PASSED")

if __name__ == "__main__":
    asyncio.run(run_checks())