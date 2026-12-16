"""本地 SRE 事件工作台。

启动：python -m web_app
页面只使用标准库 HTTP 服务，事件和过程记录复用 SQLite 仓储。
"""

from __future__ import annotations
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
from contextlib import contextmanager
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

_STATIC_DIR = Path(__file__).resolve().parent / "web"
_STATIC_FILES: dict[str, tuple[str, str]] = {
    "/": ("index.html", "text/html"),
    "/index.html": ("index.html", "text/html"),
    "/styles.css": ("styles.css", "text/css"),
    "/app.js": ("app.js", "application/javascript"),
}

_ROOT = Path(__file__).resolve().parents[1]
_SECRETS = _ROOT / ".sre-agent-data" / "secrets"
_BIN = _ROOT / ".sre-agent-data" / "bin" / "kubernetes-mcp-server-windows-amd64.exe"

# K8s namespace 校验正则
NAMESPACE_PATTERN = re.compile(r'^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$')

@contextmanager
def patched_env(updates: dict[str, str | None]):
    keys = ["MCP_COMMAND", "MCP_ARGS", "MCP_KUBECONFIG_PATH", "MCP_ALLOWED_TOOLS", "K8S_ALLOWED_NAMESPACES"]
    backup = {k: os.environ.get(k) for k in keys}
    try:
        for k in keys:
            os.environ.pop(k, None)
        for k, v in updates.items():
            if v is not None:
                os.environ[k] = v
        yield
    finally:
        for k, old in backup.items():
            if old is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = old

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
        if not raw_namespace  or not namespace or not bool(NAMESPACE_PATTERN.fullmatch(namespace)):
            return {
                "ok": False, "error_category": "invalid_config", "message": "namespace 配置无效",
            }

        kubeconfig = _SECRETS / "kubeconfig.yaml"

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
                command=str(_BIN),
                args=("--config", str(_SECRETS / "k8s-mcp.toml")),
                kubeconfig=kubeconfig,
            )

            adapter = MCPStdioAdapter(cfg)

            return asyncio.run(
                self.connect_and_list(adapter)
            )
        except MCPConnectionError:
            return {
                "ok": False, "error_category": "connection_error", "message": "MCP 服务连接失败",
            }
        except MCPInvocationError:
            return {
                "ok": False, "error_category": "tool_error", "message": "MCP 工具执行返回错误",
            }
        except ValueError as exc:
            return {
            "ok": False, "error_category": "forbidden", "message": "配置信息无效"
        }

    async def connect_and_list(self,adapter:MCPStdioAdapter):
        await adapter.connect()
        try:
            specs = await adapter.list_tool_specs()
            print(f"[LIVE] 连接成功，共转换 {len(specs)} 个工具:", [s.name for s in specs])
            return specs
        finally:
            await adapter.close()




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
