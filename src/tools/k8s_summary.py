from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime
from typing import Any

# 纯函数，只依赖标准库/typing；注意 UTF-8 字节截断用 encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore")，
# 不要把中文多字节字符截成乱码或按字符数误判体积！）

DEFAULT_MAX_EVENTS = 50
DEFAULT_LOG_TAIL_LINES = 100
MAX_LOG_TAIL_LINES = 200
MAX_LOG_BYTES = 64 * 1024  # 64 KB


def _unwrap_mcp_payload(raw: Any) -> Any:
    """从 MCPStdioAdapter._call_result_to_dict 的结果中提取有效负载（structured_content 优先，只取其一）。"""
    if isinstance(raw, dict) and ("structured_content" in raw or "content" in raw):
        structured = raw.get("structured_content")
        if structured is not None:
            return structured
        content = raw.get("content")
        if isinstance(content, list):
            text = "\n".join(str(item) for item in content).strip()
        elif isinstance(content, str):
            text = content.strip()
        else:
            return content
        if text.startswith(("{", "[")):
            try:
                return json.loads(text)
            except ValueError:
                return text
        return text
    if isinstance(raw, str):
        stripped = raw.strip()
        if stripped.startswith(("{", "[")):
            try:
                return json.loads(stripped)
            except ValueError:
                return raw
    return raw


def _pick_dict(obj: dict[str, Any], *keys: str) -> dict[str, Any]:
    for key in keys:
        val = obj.get(key)
        if isinstance(val, dict):
            return val
    return {}


def _pick_list(obj: dict[str, Any], *keys: str) -> list[Any]:
    for key in keys:
        val = obj.get(key)
        if isinstance(val, list):
            return val
    return []


def _extract_state_info(state_obj: Any) -> dict[str, Any] | None:
    if not isinstance(state_obj, dict) or not state_obj:
        return None
    for state_name in ("running", "waiting", "terminated"):
        detail = state_obj.get(state_name)
        if isinstance(detail, dict):
            info: dict[str, Any] = {"state": state_name}
            for src_key, dst_key in (
                ("reason", "reason"),
                ("message", "message"),
                ("exitCode", "exit_code"),
                ("exit_code", "exit_code"),
                ("signal", "signal"),
                ("startedAt", "started_at"),
                ("finishedAt", "finished_at"),
            ):
                if detail.get(src_key) is not None:
                    info[dst_key] = detail[src_key]
            return info
    return None


def summarize_pod(raw: Any) -> dict[str, Any]:
    """15.4 pods_get 结果最小化摘要：仅保留排障关键字段，强制剔除所有 env.value / valueFrom 明文与冗余元数据。"""
    payload = _unwrap_mcp_payload(raw)
    if not isinstance(payload, dict):
        return {
            "summary_mode": "raw_fallback",
            "note": "pods_get 未返回结构化对象，已降级为空摘要防止明文 env 泄露",
        }

    metadata = _pick_dict(payload, "metadata")
    spec = _pick_dict(payload, "spec")
    status = _pick_dict(payload, "status")

    # 所属控制器（仅保留 kind/name，不暴露 uid）
    owners = [
        {"kind": o.get("kind"), "name": o.get("name")}
        for o in _pick_list(metadata, "ownerReferences", "owner_references")
        if isinstance(o, dict) and o.get("name")
    ]

    # 容器定义：保留 image、resources、env_names（绝对丢弃 value 与 secretKeyRef/configMapKeyRef 内容！）
    containers_summary: list[dict[str, Any]] = []
    for c in _pick_list(spec, "containers"):
        if not isinstance(c, dict):
            continue
        env_names: list[str] = []
        for env_item in _pick_list(c, "env"):
            if isinstance(env_item, dict) and env_item.get("name"):
                env_names.append(str(env_item["name"]))
        resources = _pick_dict(c, "resources")
        containers_summary.append(
            {
                "name": c.get("name", ""),
                "image": c.get("image", ""),
                "resources": {
                    k: resources[k]
                    for k in ("requests", "limits")
                    if isinstance(resources.get(k), dict)
                },
                "env_names": env_names,
            }
        )

    # 仅保留卷名称与类型，不展开 secret/configMap 细节
    volume_names = [
        str(v["name"])
        for v in _pick_list(spec, "volumes")
        if isinstance(v, dict) and v.get("name")
    ]

    # Pod Conditions
    conditions = [
        {
            "type": cond.get("type"),
            "status": cond.get("status"),
            "reason": cond.get("reason"),
            "message": cond.get("message"),
        }
        for cond in _pick_list(status, "conditions")
        if isinstance(cond, dict)
    ]

    # 容器运行态（当前状态 + 上次终止状态 + 重启次数）
    container_statuses: list[dict[str, Any]] = []
    for cs in _pick_list(status, "containerStatuses", "container_statuses"):
        if not isinstance(cs, dict):
            continue
        container_statuses.append(
            {
                "name": cs.get("name", ""),
                "ready": bool(cs.get("ready", False)),
                "restart_count": int(cs.get("restartCount", cs.get("restart_count", 0)) or 0),
                "image": cs.get("image", ""),
                "state": _extract_state_info(cs.get("state")),
                "last_state": _extract_state_info(cs.get("lastState") or cs.get("last_state")),
            }
        )

    return {
        "name": metadata.get("name", payload.get("name", "")),
        "namespace": metadata.get("namespace", payload.get("namespace", "")),
        "phase": status.get("phase", payload.get("phase", "Unknown")),
        "node": spec.get("nodeName") or spec.get("node_name") or "",
        "owners": owners,
        "conditions": conditions,
        "containers": containers_summary,
        "container_statuses": container_statuses,
        "volume_names": volume_names,
    }


def _parse_ts(ts: Any) -> float:
    if not isinstance(ts, str) or not ts.strip():
        return 0.0
    try:
        return datetime.fromisoformat(ts.strip().replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def summarize_events(raw: Any, max_items: int = DEFAULT_MAX_EVENTS) -> dict[str, Any]:
    """15.5 events_list 摘要：Warning 优先、按最新时间倒序、限制最多 max_items 条并标 truncated。"""
    if max_items <= 0:
        raise ValueError(f"max_items 必须 > 0，当前为 {max_items!r}")

    payload = _unwrap_mcp_payload(raw)
    if isinstance(payload, dict):
        raw_items = payload.get("items") or payload.get("events") or []
    elif isinstance(payload, list):
        raw_items = payload
    else:
        raw_items = []

    normalized: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        event_type = str(item.get("type") or item.get("Type") or "Normal")
        reason = str(item.get("reason") or item.get("Reason") or "")
        message = str(item.get("message") or item.get("Message") or "")
        raw_count = item.get("count") if "count" in item else item.get("Count", 1)
        count = int(raw_count) if isinstance(raw_count, int) and not isinstance(raw_count, bool) else 1
        last_ts = (
            item.get("lastTimestamp")
            or item.get("last_timestamp")
            or item.get("eventTime")
            or item.get("Timestamp")
            or ""
        )
        involved = item.get("involvedObject") if isinstance(item.get("involvedObject"), dict) else {}
        obj_name = involved.get("name") or item.get("object") or item.get("InvolvedObject") or ""
        normalized.append(
            {
                "type": event_type,
                "reason": reason,
                "count": count,
                "last_timestamp": str(last_ts),
                "object": str(obj_name),
                "message": message,
            }
        )

    # 排序：Warning 优先（优先级 0 < 其他 1），同级别按时间倒序、次数倒序
    normalized.sort(
        key=lambda e: (
            0 if e["type"].lower() == "warning" else 1,
            -_parse_ts(e["last_timestamp"]),
            -e["count"],
        )
    )

    total = len(normalized)
    truncated = total > max_items
    kept = normalized[:max_items]
    return {
        "events": kept,
        "returned": len(kept),
        "total": total,
        "truncated": truncated,
    }


def _tail_utf8_bytes_safe(text: str, max_bytes: int) -> tuple[str, bool]:
    """保留文本尾部不超过 max_bytes 的 UTF-8 字节，确保不把多字节中文/Emoji 从中间劈断。"""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text, False
    tail_bytes = encoded[-max_bytes:]
    # 跳过 UTF-8 续字节（0b10xxxxxx，即 0x80..0xBF），对齐到合法字符起始字节
    start = 0
    while start < len(tail_bytes) and (tail_bytes[start] & 0xC0) == 0x80:
        start += 1
    return tail_bytes[start:].decode("utf-8", errors="ignore"), True


def summarize_logs(
    raw: Any,
    *,
    max_lines: int = MAX_LOG_TAIL_LINES,
    max_bytes: int = MAX_LOG_BYTES,
    text_redactor: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """15.6 pods_log 摘要：先脱敏（若注入 text_redactor），再保留尾部 max_lines 行与 UTF-8 max_bytes 字节。"""
    if max_lines <= 0 or max_bytes <= 0:
        raise ValueError("max_lines 与 max_bytes 必须 > 0")

    # 提取原始日志文本（兼容 dict{content/structured_content} 或纯 str）
    if isinstance(raw, dict):
        if isinstance(raw.get("content"), list):
            text = "\n".join(str(x) for x in raw["content"])
        elif isinstance(raw.get("content"), str):
            text = raw["content"]
        elif isinstance(raw.get("structured_content"), str):
            text = raw["structured_content"]
        else:
            text = ""
    else:
        text = str(raw or "")

    # 顺序铁律：先脱敏，后截断！
    if text_redactor is not None:
        text = text_redactor(text)

    lines = text.splitlines()
    total_lines = len(lines)
    truncated_by_lines = total_lines > max_lines
    tail_lines = lines[-max_lines:] if truncated_by_lines else lines
    joined = "\n".join(tail_lines)

    bounded_text, truncated_by_bytes = _tail_utf8_bytes_safe(joined, max_bytes)
    truncated = truncated_by_lines or truncated_by_bytes
    returned_lines = len(bounded_text.splitlines()) if bounded_text else 0

    return {
        "content": bounded_text,
        "total_lines": total_lines,
        "returned_lines": returned_lines,
        "returned_bytes": len(bounded_text.encode("utf-8")),
        "truncated": truncated,
    }


def clamp_log_arguments(arguments: dict[str, Any]) -> dict[str, Any]:
    """15.6 入参前置限流：pods_log 未传 tail 默认 100，超过 200 强制钳位到 200。"""
    clamped = dict(arguments)
    raw_tail = clamped.get("tail")
    if isinstance(raw_tail, int) and not isinstance(raw_tail, bool):
        clamped["tail"] = min(max(raw_tail, 1), MAX_LOG_TAIL_LINES)
    elif raw_tail is None:
        clamped["tail"] = DEFAULT_LOG_TAIL_LINES
    return clamped


def summarize_k8s_result(
    tool_name: str,
    raw: Any,
    *,
    text_redactor: Callable[[str], str] | None = None,
) -> Any:
    """按工具名分发 K8s 只读结果摘要；未命中的工具原样透传。"""
    if tool_name == "mcp__k8s__pods_get":
        return summarize_pod(raw)
    if tool_name == "mcp__k8s__events_list":
        return summarize_events(raw)
    if tool_name == "mcp__k8s__pods_log":
        return summarize_logs(raw, text_redactor=text_redactor)
    return raw