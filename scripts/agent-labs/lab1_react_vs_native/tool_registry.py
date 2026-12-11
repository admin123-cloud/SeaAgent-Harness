from typing import Dict, Any
import json

FAKE_TOOL_RESPONSES = {
    "pods_list_in_namespace": {"pods": [
        {"name": "payment-api-7d9c", "phase": "Running", "restarts": 6, "reason": "CrashLoopBackOff"},
        {"name": "order-worker-1a2b", "phase": "Running", "restarts": 3, "reason": "OOMKilled"},
    ]},
    "pods_get": {"name": "order-worker-1a2b", "exit_code": 137, "reason": "OOMKilled", "memory_limit": "256Mi"},
    "pods_log": {"lines": ["ERROR dial tcp 10.96.0.10:5432: connection refused", "FATAL panic exit status 2"]},
    "events_list": {"events": [{"type": "Warning", "reason": "BackOff", "message": "Back-off restarting failed container"}]},
}


class ToolRegistry:
    """
    一个工具执行器，负责管理和执行工具。
    """
    def __init__(self):
        self.tools: Dict[str, Dict[str, Any]] = {}

    def register(self, name: str, description: str,input_schema:dict[str, Any] | None):
        """
        向工具箱中注册一个新工具。
        """
        if name in self.tools:
            print(f"警告:工具 '{name}' 已存在，将被覆盖。")
        self.tools[name] = {"description": description,"input_schema":input_schema}
        print(f"工具 '{name}' 已注册。")

    def get(self, name: str) -> callable:
        """
        根据名称获取一个工具的执行函数。
        """
        return self.tools.get(name, {}).get("func")

    def list_tool_specs(self) -> list[tuple[str, Dict[str, Any]]]:
        """
        获取所有可用工具的格式化描述字符串。
        """
        return list(self.tools.items())


    def execute(self, name: str, tool_input: str | dict[str, Any]) -> str:
        # 1. 统一解析参数（同时暴露路线 A 正则抠参残缺的问题）
        if isinstance(tool_input, str):
            try:
                args = json.loads(tool_input) if tool_input.strip() else {}
            except json.JSONDecodeError as exc:
                return json.dumps({"error": f"invalid JSON arguments: {exc}"}, ensure_ascii=False)
        elif isinstance(tool_input, dict):
            args = tool_input
        else:
            return json.dumps({"error": "tool_input must be JSON string or dict"}, ensure_ascii=False)

        if not isinstance(args, dict):
            return json.dumps({"error": "tool arguments must be a JSON object"}, ensure_ascii=False)

        namespace = str(args.get("namespace", "prod-app"))
        pod_name = str(args.get("name") or args.get("pod_name") or "")

        # 2. 按工具名 + 关键入参返回确定性 Fake 数据
        if name == "pods_list_in_namespace":
            if namespace == "staging":
                payload = {
                    "namespace": "staging",
                    "pods": [
                        {"name": "web-frontend-5f8b", "phase": "Pending", "restarts": 0,"reason": "ImagePullBackOff"},
                    ],
                }
            else:
                payload = {
                    "namespace": namespace,
                    "pods": [
                        {"name": "payment-api-7d9c", "phase": "Running", "restarts": 6,"reason": "CrashLoopBackOff"},
                        {"name": "order-worker-1a2b", "phase": "Running", "restarts": 3, "reason": "OOMKilled"},
                    ],
                }
            return json.dumps(payload, ensure_ascii=False)

        if name == "pods_get":
            if "payment-api" in pod_name:
                payload = {"name": "payment-api-7d9c", "namespace": namespace, "exit_code": 1,
                           "reason": "CrashLoopBackOff", "restarts": 6}
            else:
                payload = {"name": pod_name or "order-worker-1a2b", "namespace": namespace, "exit_code": 137,
                            "reason": "OOMKilled", "memory_limit": "256Mi"}
            return json.dumps(payload, ensure_ascii=False)

        if name == "pods_log":
            payload = {"name": pod_name or "auth-svc-0",
                       "lines": ["ERROR dial tcp 10.96.0.10:5432: connection refused", "FATAL panic exit status 2"]}
            return json.dumps(payload, ensure_ascii=False)

        if name == "events_list":
            payload = {"namespace": namespace, "events": [
                {"type": "Warning", "reason": "BackOff", "message": "Back-off restarting failed container"}]}
            return json.dumps(payload, ensure_ascii=False)

            # 3. 未知或越权工具明确返回错误，避免隐式返回 None
        return json.dumps({"error": f"Unknown or forbidden read-only tool: {name}"}, ensure_ascii=False)
