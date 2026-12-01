import json,hashlib,hmac
from typing import Any



def  compute_tool_fingerprint(name: str, description: str, input_schema: dict[str, Any]) -> str:
    """ 定义规范化指纹函数 """
    payload = {
        "name": name.strip(),
        "description": description or "",
        "input_schema":input_schema or {}
    }
    raw_string = json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
        separators=(',', ':'),
        default=str
    )
    # 2. 计算 SHA-256 哈希
    return hashlib.sha256(raw_string.encode('utf-8')).hexdigest()[:16]

def verify_mcp_tool(
    name: str,
    description: str,
    input_schema: dict[str, Any],
    allowed_names: set[str],
    baseline_hashes: dict[str, str],
) -> tuple[bool, str, str]:
    # 返回 (是否放行, 原因码, 当前指纹前16位)
    # 1: 不在 allowed_names 返回 (False, "not_in_allowlist", "")
    if name not in allowed_names:
        return False, "not_in_allowlist", ""
    #  2: 计算 actual = compute_tool_fingerprint(...)
    actual_hash = compute_tool_fingerprint(name, description, input_schema)

    # 3: 取 expected = baseline_hashes.get(name, "")；若为空或 not hmac.compare_digest(actual, expected) 返回 (False, "hash_mismatch", actual)
    expect_hash = baseline_hashes.get(name)
    if expect_hash is None or not hmac.compare_digest(actual_hash, expect_hash):
        return False, "hash_mismatch", actual_hash
    return True, "ok", actual_hash


