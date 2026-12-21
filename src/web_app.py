import re
import asyncio
import json
import os
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse
from uuid import uuid4
from pydantic import ValidationError
from collections.abc import Callable
from agent import AgentRuntime
from agent.openai_compatible_llm_adapter import OpenAICompatibleLLMAdapter
from agent.state_manager import StateManager
from bootstrap import build_deps
from config import LLMSettings
from database import IncidentRepository, SQLiteDatabase
from model.enums import DecisionTask, IncidentStatus
from model.models import AgentDecision, ConversationEntry, FinalDecision, Incident, ToolCallDecision
from model.request import DecisionRequest
from model.response.decision_response import DecisionResponse
from tools.mcp_client import MCPServerConfig, MCPStdioAdapter
from model.errors import MCPConnectionError, MCPInvocationError
from model.models.tool_call import  ToolCall
from tools.registry import ToolRegistry

_STATIC_DIR = Path(__file__).resolve().parent / "web"
_STATIC_FILES: dict[str, tuple[str, str]] = {
    "/": ("index.html", "text/html"),
    "/index.html": ("index.html", "text/html"),
    "/styles.css": ("styles.css", "text/css"),
    "/app.js": ("app.js", "application/javascript"),
}

_ROOT = Path(__file__).resolve().parents[1]
_SECRETS = _ROOT / ".sre-agent-data" / "secrets"

# K8s namespace 校验正则
NAMESPACE_PATTERN = re.compile(r'^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$')

def _load_baseline_hashes(path:str |None) -> dict[str, str] | None:
    if not path :
        return None
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"baseline_hashes file not found: {path}")
    with p.open("r",encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError(f"baseline_hashes must be a JSON object, got {type(data)}")
    return {str(k): str(v) for k, v in data.items()}

class SREWebApp:
    def __init__(self) -> None:
        self.database = SQLiteDatabase()
        self.repository = IncidentRepository(self.database)
        self.repository.initialize()
        self.lock = threading.Lock()

        self.deps = build_deps()

    @staticmethod
    def _public_incident(incident: Incident) -> dict[str, object]:
        return incident.model_dump(mode="json", exclude={"evidence", "status_history"})

    def list_incidents(self) -> list[dict[str, object]]:
        return [self._public_incident(i) for i in self.repository.list_incidents()]

    def get_incident(self, incident_id: str) -> dict[str, object]:
        incident = self.repository.get_incident(incident_id)
        if incident is None:
            raise KeyError("事件不存在")
        return {
            "incident": incident.model_dump(mode="json"),
            "entries": [e.model_dump(mode="json") for e in self.repository.get_conversation_entries(incident_id)],
        }

    def create_incident(self, payload: dict[str, object]) -> dict[str, str]:
        goal = str(payload.get("goal", "")).strip()
        if not goal:
            raise ValueError("事件目标不能为空")
        environment = payload.get("environment") or {}
        if not isinstance(environment, dict):
            raise TypeError("environment 必须是对象")
        incident = Incident(
            incident_id=f"incident-{uuid4().hex[:12]}",
            goal=goal,
            environment={str(k): str(v) for k, v in environment.items()},
        )
        self.repository.create_incident(incident)
        self.repository.add_conversation_entry(
            incident.incident_id,
            ConversationEntry(role="agent", kind="process", content="事件已创建，等待开始处理"),
        )
        return {"incident_id": incident.incident_id}

    def delete_incident(self, incident_id: str) -> None:
        if not self.repository.delete_incident(incident_id):
            raise KeyError("事件不存在")

    def test_mcp_connection(
            self,
            payload: dict[str, object],
            tester: Callable[[Path, str], dict[str, object]] | None = None,
    ) -> dict[str, object]:
        raw_namespace = payload.get("namespace")
        namespace = str(raw_namespace).strip()
        if not isinstance(raw_namespace, str):
            return {
                "ok": False, "error_category": "invalid_config", "message": "namespace 无效",
            }
        if not raw_namespace  or not namespace or not bool(NAMESPACE_PATTERN.fullmatch(namespace)):
            return {
                "ok": False, "error_category": "invalid_config", "message": "namespace 配置无效",
            }
        if self.deps.mcp_settings is None:
            return {
                "ok": False, "error_category": "invalid_config", "message": "MCP 参数未配置",
            }
        if namespace not in self.deps.mcp_settings.k8s_allowed_namespaces:
            return {
                "ok": False, "error_category": "invalid_config", "message": "内置k8s_allowed_namespaces 禁止越权查询",
            }
        kubeconfig = Path(self.deps.mcp_settings.mcp_kubeconfig_path)
        # 注入的 tester 供离线验证使用：直接返回假结果，不启动真实 MCP 子进程
        if tester is not None:
            try:
                return tester(kubeconfig, namespace)
            except MCPConnectionError:
                return {
                    "ok": False, "error_category": "connection_error", "message": "MCP 服务连接失败",
                }
            except MCPInvocationError:
                return {
                    "ok": False, "error_category": "tool_error", "message": "MCP 工具执行返回错误",
                }

        try:
            cfg = MCPServerConfig(
                server_name="k8s",
                command=self.deps.mcp_settings.mcp_command,
                args=self.deps.mcp_settings.mcp_args or (), # 直接透传 tuple，不要包 ("--config", str(...))
                kubeconfig=kubeconfig,
            )

            adapter = MCPStdioAdapter(
                cfg,
                allowed_names=set(self.deps.mcp_settings.mcp_allowed_tools),
                baseline_hashes=_load_baseline_hashes(self.deps.mcp_settings.mcp_baseline_hashes_path),
            )
            pods =  asyncio.run(
                self.connect_and_list_pods(adapter,namespace)
            )
            return {
                "ok": True, "error_category": None, "namespace": namespace,
                "pod_count": len(pods), "pods": pods
            }
        except MCPConnectionError:
            return {
                "ok": False, "error_category": "connection_error", "message": "MCP 服务连接失败",
            }
        except MCPInvocationError as exc:
            if "401" in str(exc):
                return   {
                    "ok": False, "error_category": "auth_failed","message": "集群凭据无效或已过期（401），请检查 kubeconfig/token"
                }
            return {
                "ok": False, "error_category": "tool_error", "message": "MCP 工具执行返回错误",
            }
        except ValueError as exc:
            return {
            "ok": False, "error_category": "forbidden", "message": "配置信息无效"
        }
        except Exception as exc:
            return {
                "ok": False, "error_category": "error", "message": "未知错误"
            }

    async def connect_and_list_pods(self,adapter:MCPStdioAdapter,namespace:str):
        try:
            await adapter.connect()
            local_registry = ToolRegistry()
            for spec in await adapter.list_tool_specs():
                local_registry.register(spec)

            result = await local_registry.execute(
                ToolCall(
                    call_id="m-1",
                    tool_name="mcp__k8s__pods_list_in_namespace",
                    arguments={"namespace": namespace},
                )
            )
            if not result.success:
                if "401" in result.summary:
                    raise MCPInvocationError(result.summary)
                raise MCPInvocationError("MCP 工具执行返回错误")

            # 按 src/tools/mcp_client.py:_call_result_to_dict 的返回结构提取列表
            return self._extract_pods_list(result.data)
        finally:
            await adapter.close()

    @staticmethod
    def _normalize_pod_item(item: dict[str, object]) -> dict[str, object]:
        raw_restarts = item.get("restarts") if "restarts" in item else item.get("Restarts", 0)
        restarts: int | str = int(raw_restarts) if isinstance(raw_restarts, int) or (
            isinstance(raw_restarts, str) and raw_restarts.isdigit()
        ) else str(raw_restarts or 0)
        return {
            "name": str(item.get("name") or item.get("Name") or "-"),
            "phase": str(item.get("phase") or item.get("status") or item.get("Status") or "Unknown"),
            "restarts": restarts,
        }

    @classmethod
    def _extract_pods_list(cls, data: dict[str, object]) -> list[dict[str, object]]:
        # 1. 优先解析真实 MCP Server 返回的 structured_content["items"] / ["pods"]
        structured = data.get("structured_content")
        if isinstance(structured, dict):
            raw_items = structured.get("items") or structured.get("pods")
            if isinstance(raw_items, list):
                return [cls._normalize_pod_item(p) for p in raw_items if isinstance(p, dict)]
        if isinstance(structured, list):
            return [cls._normalize_pod_item(p) for p in structured if isinstance(p, dict)]

        # 2. 兜底解析 content 文本（JSON 或 kubectl 表格）
        content = data.get("content")
        if not isinstance(content, list) or not content:
            return []
        text = "\n".join(str(item) for item in content).strip()
        if not text or "No resources found" in text:
            return []

        if text.startswith("{") or text.startswith("["):
            try:
                parsed = json.loads(text)
                raw_items = parsed.get("items") or parsed.get("pods") if isinstance(parsed, dict) else parsed
                if isinstance(raw_items, list):
                    return [cls._normalize_pod_item(p) for p in raw_items if isinstance(p, dict)]
            except ValueError:
                pass

        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if len(lines) < 2:
            return []
        headers = [h.upper() for h in lines[0].split()]
        if "NAME" not in headers:
            return []
        name_idx = headers.index("NAME")
        status_idx = headers.index("STATUS") if "STATUS" in headers else None
        restarts_idx = headers.index("RESTARTS") if "RESTARTS" in headers else None

        pods: list[dict[str, object]] = []
        for row in lines[1:]:
            cols = row.split()
            if len(cols) <= name_idx:
                continue
            raw_r = cols[restarts_idx] if restarts_idx is not None and len(cols) > restarts_idx else "0"
            pods.append(cls._normalize_pod_item({
                "name": cols[name_idx],
                "phase": cols[status_idx] if status_idx is not None and len(cols) > status_idx else "Unknown",
                "restarts": raw_r,
            }))
        return pods


    def add_message(self, incident_id: str, content: str) -> dict[str, object]:
        content = content.strip()
        if not content:
            raise ValueError("消息不能为空")
        with self.lock:
            incident = self.repository.get_incident(incident_id)
            if incident is None:
                raise KeyError("事件不存在")
            self.repository.add_conversation_entry(
                incident_id, ConversationEntry(role="user", kind="message", content=content)
            )
            manager = StateManager(incident, self.repository)
            if incident.status == IncidentStatus.CREATED:
                manager.transition_to(IncidentStatus.PLANNING)
                incident = self.repository.get_incident(incident_id) or incident
                self.repository.add_conversation_entry(
                    incident_id, ConversationEntry(role="agent", kind="process", content="进入 PLANNING：整理事件目标和环境")
                )
            if incident.status == IncidentStatus.PLANNING:
                manager = StateManager(incident, self.repository)
                manager.transition_to(IncidentStatus.DIAGNOSING)
                incident = self.repository.get_incident(incident_id) or incident
                self.repository.add_conversation_entry(
                    incident_id, ConversationEntry(role="agent", kind="process", content="进入 DIAGNOSING：准备结构化诊断请求")
                )

            context = {
                "environment": incident.environment,
                "incident_status": incident.status.value,
                "evidence": [
                    {"evidence_id": e.evidence_id, "kind": e.kind, "summary": e.summary}
                    for e in incident.evidence
                ],
                "conversation_message": content,
            }
            # 记录会话
            self.repository.add_conversation_entry(
                incident_id,
                ConversationEntry(
                    role="agent",
                    kind="llm_request",
                    content="提交诊断请求到模型适配器",
                    data={"task": DecisionTask.DIAGNOSE.value, "context": context},
                ),
            )
            try:
                raw_decision = asyncio.run(
                    self.run_agent(
                        DecisionRequest(
                            task=DecisionTask.DIAGNOSE,
                            incident_id=incident_id,
                            goal=incident.goal,
                            context=context,
                        )
                    )
                )

                # 兼容适配器迁移期间的旧 DecisionResponse 返回值。
                if isinstance(raw_decision, DecisionResponse):
                    decision: AgentDecision = FinalDecision(response=raw_decision)
                elif isinstance(raw_decision, (FinalDecision, ToolCallDecision)):
                    decision = raw_decision
                else:
                    raise TypeError(
                        f"LLM Adapter 返回了不支持的决策类型：{type(raw_decision).__name__}"
                    )

                result_data = decision.model_dump(mode="json")
                self.repository.add_conversation_entry(
                    incident_id,
                    ConversationEntry(
                        role="agent",
                        kind="llm_response",
                        content="模型返回结构化决策",
                        data=result_data,
                    ),
                )

                if isinstance(decision, FinalDecision):
                    response = decision.response
                    assistant_text = response.summary
                    if response.findings:
                        assistant_text += "\n\n发现：\n" + "\n".join(
                            f"- {item}" for item in response.findings
                        )
                    if response.recommendations:
                        assistant_text += "\n\n建议：\n" + "\n".join(
                            f"- {item}" for item in response.recommendations
                        )
                else:
                    requested_tools = "\n".join(
                        f"- {tool_call.tool_name}（调用 ID：{tool_call.call_id}）"
                        for tool_call in decision.tool_calls
                    )
                    assistant_text = (
                        "模型决定先调用以下工具：\n"
                        f"{requested_tools}\n\n"
                        "当前工具执行流程尚未接入，因此本次只记录了工具调用决策，没有实际执行工具。"
                    )
                self.repository.add_conversation_entry(
                    incident_id, ConversationEntry(role="assistant", kind="message", content=assistant_text)
                )
            except Exception as exc:  # noqa: BLE001 - 页面要保留可诊断错误，不把服务打崩
                error = f"模型调用未完成：{type(exc).__name__}: {exc}"
                failed_state = self.repository.get_incident(incident_id)

                if failed_state and failed_state.status in {
                    IncidentStatus.PLANNING,
                    IncidentStatus.DIAGNOSING,
                    IncidentStatus.ACTING,
                    IncidentStatus.VERIFYING,
                }:
                    StateManager(
                        failed_state,
                        self.repository,
                    ).transition_to(
                        IncidentStatus.FAILED,
                        reason=error[:500],
                    )

                self.repository.add_conversation_entry(
                    incident_id,
                    ConversationEntry(
                        role="agent",
                        kind="error",
                        content=error,
                    ),
                )
        return self.get_incident(incident_id)

    async def run_agent(self,request:DecisionRequest,) -> FinalDecision:
        # 1.确认模型适配器
        settings = LLMSettings()
        adapter = OpenAICompatibleLLMAdapter(settings)

        # 2.构建模型依赖参数
        agent_deps = self.deps

        try:
            runtime = AgentRuntime(
                llm=adapter,
                tool_registry=agent_deps.tool_registry,
                skill_registry=agent_deps.skill_registry,
                max_rounds=5,
                event_sink= lambda event_type, data: (
                    self.record_runtime_event(
                        request.incident_id,
                        event_type,
                        data,
                    )
                ),
            )

            return await runtime.run(request)
        finally:
            await adapter.aclose()

    def record_runtime_event(self,incident_id:str,event_type: str,data: dict[str, object],) -> None:
        labels = {
            "tool_call": "Runtime 请求调用工具",
            "tool_result": "Runtime 收到工具结果",
        }

        self.repository.add_conversation_entry(
            incident_id,
            ConversationEntry(
                role="agent",
                kind="process",
                content=labels.get(
                    event_type,
                    f"Runtime 事件：{event_type}",
                ),
                data=data,
            ),
        )

class RequestHandler(BaseHTTPRequestHandler):
    app: SREWebApp

    def log_message(self, format: str, *args: object) -> None:
        print(f"[web] {format % args}")

    def _send(self, status: int, payload: object, content_type: str = "application/json") -> None:
        body = payload.encode("utf-8") if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json_body(self) -> dict[str, object]:
        length = int(self.headers.get("Content-Length", "0"))
        if length > 1_000_000:
            raise ValueError("请求体过大")
        return json.loads(self.rfile.read(length) or b"{}")

    def _serve_static(self, path: str) -> bool:
        entry = _STATIC_FILES.get(path)
        if entry is None:
            return False
        filename, content_type = entry
        file_path = _STATIC_DIR / filename
        if not file_path.is_file():
            self._send(HTTPStatus.NOT_FOUND, {"error": f"静态资源不存在: {filename}"})
            return True
        self._send(HTTPStatus.OK, file_path.read_text(encoding="utf-8"), content_type)
        return True

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        try:
            if self._serve_static(path):
                return
            if path == "/api/incidents":
                self._send(HTTPStatus.OK, self.app.list_incidents())
            elif path.startswith("/api/incidents/"):
                incident_id = unquote(path.split("/", 3)[3])
                self._send(HTTPStatus.OK, self.app.get_incident(incident_id))
            else:
                self._send(HTTPStatus.NOT_FOUND, {"error": "路径不存在"})
        except KeyError as exc:
            self._send(HTTPStatus.NOT_FOUND, {"error": str(exc)})
        except Exception as exc:  # noqa: BLE001 - HTTP 边界统一返回 JSON 错误
            self._send(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        try:
            payload = self._json_body()
            if path == "/api/incidents":
                self._send(HTTPStatus.CREATED, self.app.create_incident(payload))
            elif path.startswith("/api/incidents/") and path.endswith("/messages"):
                incident_id = unquote(path[len("/api/incidents/"):-len("/messages")])
                self._send(HTTPStatus.OK, self.app.add_message(incident_id, str(payload.get("content", ""))))
            elif path == "/api/mcp/test-connection":
                self._send(HTTPStatus.OK, self.app.test_mcp_connection(payload))
            else:
                self._send(HTTPStatus.NOT_FOUND, {"error": "路径不存在"})
        except (ValueError, TypeError, ValidationError) as exc:
            self._send(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except KeyError as exc:
            self._send(HTTPStatus.NOT_FOUND, {"error": str(exc)})
        except Exception as exc:  # noqa: BLE001 - HTTP 边界统一返回 JSON 错误
            self._send(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

    def do_DELETE(self) -> None:
        path = urlparse(self.path).path
        try:
            if path.startswith("/api/incidents/"):
                self.app.delete_incident(unquote(path.split("/", 3)[3]))
                self._send(HTTPStatus.OK, {"ok": True})
            else:
                self._send(HTTPStatus.NOT_FOUND, {"error": "路径不存在"})
        except KeyError as exc:
            self._send(HTTPStatus.NOT_FOUND, {"error": str(exc)})
        except Exception as exc:  # noqa: BLE001 - HTTP 边界统一返回 JSON 错误
            self._send(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})


def main() -> None:
    host = os.getenv("SRE_AGENT_WEB_HOST", "127.0.0.1")
    port = int(os.getenv("SRE_AGENT_WEB_PORT", "8765"))
    app = SREWebApp()
    RequestHandler.app = app
    server = ThreadingHTTPServer((host, port), RequestHandler)
    print(f"SRE Agent 工作台已启动: http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nSRE Agent 工作台已停止")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
