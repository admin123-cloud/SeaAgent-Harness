import json
from typing import TypedDict, Literal, NotRequired,Any
from dataclasses import dataclass
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
    AuthenticationError,
    PermissionDeniedError,
    RateLimitError,
)
from model.errors.llm_errors import (
    LLMAuthenticationError,
    LLMProviderError,
    LLMRateLimitError,
    LLMTimeoutError,
    LLMOutputError,
)
from pydantic import TypeAdapter,ValidationError
from config.llm_settings import LLMSettings
from model.models import AgentDecision,ToolCall,ToolCallDecision,FinalDecision
from model.request import DecisionRequest
from model.response.decision_response import DecisionResponse

# 语法错误时重试次数  先写常量，之后再进 settings
MAX_FORMAT_ATTEMPTS = 2


@dataclass
class FormatStats:
    decisions: int = 0  # decide() 被调用的次数
    retried: int = 0  # 至少触发过一次重试的决策数
    failed: int = 0  # 最终仍然格式失败的决策数
    native_tool_calls: int = 0  # 新增：统计走了几次原生 tool_calls 分支

class Message(TypedDict):
    role:Literal["system", "user", "assistant","tool"]
    content:str| None # 但 tool 角色实际必须为 str
    tool_calls: NotRequired[list[dict[str, Any]]]# 仅 assistant 使用
    tool_call_id:NotRequired[str]# 仅 tool 使用，且必须与前置 tool_calls[].id 匹配

def _build_tools(request):
    available_tools = request.context.get("available_tools", [])
    openai_tools = []
    for tool_spec in available_tools:
        openai_tools.append({
            "type": "function",
            "function": {
                "name": tool_spec["name"],
                "description": tool_spec.get("description", ""),
                "parameters": tool_spec.get("input_schema", {})
            }
        })
    return openai_tools

def _build_message(request) -> list[Message]:
    """把 request.context.get("agent_history", []) 中的 tool_call / tool_result 轮次
    翻译为标准 assistant（带 tool_calls）与 tool（带 tool_call_id、content=json.dumps(...)）；注意不要把 available_tools 原文重复塞进 user JSON 浪费 Token。
    """
    request_data = request.model_dump(mode="json")
    context = dict(request_data.get("context") or {})
    skills = context.pop("available_skills", []) or []  # 塞进system 不在赛进user
    skills_json = json.dumps(skills, ensure_ascii=False)
    system_prompt = (
        "你是 SRE 辅助决策模型。\n"
        "你可以调用系统提供的工具函数获取 Skill 指引或外部信息；"
        "需要调用工具时，请直接使用原生工具调用（function calling），"
        "绝对不要在文本内容里手写 tool_call JSON。\n\n"
        "以下是可用的 Skill 手册目录（available_skills）：\n"
        f"{skills_json}\n\n"
        "工作规则：\n"
        "1. 当问题匹配某个 skill 的 description 时，优先调用 read_skill 工具"
        "（参数 load_ref 填对应 skill 的 load_ref）加载完整指引，再按指引组织诊断。\n"
        "2. 如果对话历史中的工具结果里已经加载过某个 skill，不要重复调用 read_skill，"
        "直接按其指引给出最终结论。\n\n"
        "当你掌握的信息足够给出最终结论（不再需要调用工具）时，"
        "只返回一个合法 JSON 对象，不要返回 Markdown、代码块或其他说明，格式如下：\n"
        '{"summary":"诊断结论",'
        '"findings":["发现1","发现2"],'
        '"evidence_ids":[],'
        '"confidence":0.9,'
        '"recommendations":["建议1"]}\n'
        "要求：findings、recommendations、evidence_ids 的每个元素都必须是字符串，不要使用对象；"
        "字符串内部不要出现英文双引号，需要引用时使用「」。"
    )

    history = context.pop("agent_history", []) or []
    context.pop("available_tools", None)  # 直接塞入api接口
    request_data["context"] = context
    messages: list[Message] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": json.dumps(request_data, ensure_ascii=False)},
    ]
    for entry in history:
        kind = entry.get("kind")
        if kind == "tool_call":
            #把 entry["tool_calls"] 映射为 OpenAI tool_calls 列表
            tool_call_openai = [
                {
                    "id":tc["call_id"],
                    "type": "function",
                    "function":{
                        "name":tc["tool_name"],
                        "arguments": json.dumps(tc["arguments"], ensure_ascii=False),
                    }
                }
                for tc in entry["tool_calls"]
            ]
            messages.append(
                {"role": "assistant", "content": None,"tool_calls": tool_call_openai},
            )
        elif kind == "tool_result":
            # 把 entry["results"] 映射为多条 role="tool" 消息
            for result in entry["results"]:
                messages.append({
                    "role": "tool",
                    "tool_call_id":result["call_id"],
                     "content": json.dumps(
                         {
                                "success": result["success"],
                                "summary": result["summary"],
                                "data": result["data"],
                                "error_type": result.get("error_type"),
                            },
                            ensure_ascii=False,
                    ),
                })
    return messages

def _parse_tool_calls(raw_tool_calls, finish_reason) -> ToolCallDecision:
    parsed_calls: list[ToolCall] = []
    for tool_call in raw_tool_calls:
        call_id = tool_call.id
        tool_name = tool_call.function.name
        raw_args = tool_call.function.arguments or "{}"

        try:
            args = json.loads(raw_args)
        except json.decoder.JSONDecodeError as exc:
            raise LLMOutputError(
                message="Invalid JSON arguments for tool",
                finish_reason=finish_reason,
                error_summary=[f"Invalid JSON arguments for tool {tool_name}: {exc}"]
            ) from exc
        # 2. 防模型返回 list/str/null
        if not isinstance(args, dict):
            raise LLMOutputError (
                message="Arguments must be a JSON object/dict for tool",
                finish_reason=finish_reason,
                error_summary=[
                        f"Arguments must be a JSON object/dict for tool {tool_name}, got {type(args).__name__}"]
            )
        # 3. 构造 ToolCall
        parsed_calls.append(ToolCall(
            call_id=call_id,
            tool_name=tool_name,
            arguments=args
        ))
    return ToolCallDecision(tool_calls=parsed_calls)

def _parse_final(content, finish_reason) -> FinalDecision:
    try:
        resp = DecisionResponse.model_validate_json(content)
        return FinalDecision(response=resp)
    except ValidationError as exc:
        summary = []
        for e in exc.errors()[:5]:
            loc = ".".join(str(p) for p in e["loc"]) or "<root>"
            item = f"{loc}:{e['type']}"
            if e["type"] == "json_invalid":
                # 只含位置信息，不含输入内容
                item += f" ({e['msg']})"
            summary.append(item)
        raise LLMOutputError(
            "模型响应不符合 DecisionResponse 格式",
            raw_preview=content[:300],
            raw_tail=content[-200:],
            raw_length=len(content),
            finish_reason=finish_reason,
            error_summary=summary,
        ) from exc

def _correction_message(error_summary: list[str]) -> str:
    problems = "；".join(error_summary) or "无法解析为合法 JSON"
    return (
        f"你上一条回复无法被解析，问题位置：{problems}。\n"
        "请重新输出，只返回一个合法 JSON 对象，"
        "格式必须与系统提示中的 JSON 格式完全一致，"
        "不要添加 Markdown、代码块或任何解释。"
    )

def _tool_call_correction_message(error_summary: list[str]) -> str:
    problems = "；".join(error_summary) or "工具调用参数未通过校验"
    return (
        f"你刚才发起的工具调用未执行，参数校验失败：{problems}。\n"
        "请重新发起本轮工具调用（使用原生 tool_calls），不要改为输出最终结论 JSON；"
        "每个调用的 arguments 必须是合法的 JSON object，并满足工具参数 schema。"
    )

class OpenAICompatibleLLMAdapter:
    """ openai类型大模型适配器 """
    def __init__(self,settings: LLMSettings):
        self.settings = settings
        self.client = AsyncOpenAI(
            api_key=settings.api_key.get_secret_value(),
            base_url=str(settings.base_url),
            timeout=settings.timeout_seconds,
            max_retries=settings.max_retries,
        )
        self.stats = FormatStats()


    async def _complete(
            self,
            messages:list[Message],
            tools: list[dict[str, Any]] | None = None,
    ) -> tuple[str, list[Any] | None, str]:
        """
        传 tools=tools（当非空）；关键判空坑：finish_reason == "tool_calls" 时 choice.message.content 允许为空/None，判空必须写 if not content and not tool_calls:！
        :param messages:
        :return:
        """
        kwargs: dict[str, Any] = {
            "model": self.settings.model,
            "messages": messages,
            "stream": False,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        try:
            # try/except 保持你原来的 5 个异常映射不变（raise ... from exc）
            completion = await self.client.chat.completions.create(**kwargs)
            if not completion.choices:
                raise LLMProviderError("模型响应没有 choices")

            choice = completion.choices[0]
            content = choice.message.content or ""
            tool_calls = choice.message.tool_calls or None
            finish_reason = choice.finish_reason or "stop"

            # 关键坑：tool_calls 非空时 content 允许为空/None！不能只判 content 为空
            if not content.strip() and not tool_calls:
                raise LLMOutputError("模型响应内容与 tool_calls 同时为空", finish_reason=finish_reason)
            return content, tool_calls, finish_reason

        except APITimeoutError as exc:
            raise LLMTimeoutError(f"模型请求超时:{exc}") from exc
        except (AuthenticationError, PermissionDeniedError) as exc:
            raise LLMAuthenticationError(f"密钥无效或无访问权限：{exc}") from exc
        except RateLimitError as exc:
            raise LLMRateLimitError(f"网关限流:{exc}") from exc
        except APIConnectionError as exc:
            raise LLMProviderError(f"无法连接网关：{exc}") from exc
        except APIStatusError as exc:
            raise LLMProviderError(f"网关返回 HTTP {exc.status_code}") from exc

    async def decide(self,request: DecisionRequest) -> AgentDecision:
        """
        若返回 tool_calls → 映射为 ToolCallDecision（校验每项 arguments 是合法 JSON object，非正则硬猜）；
        若无 tool_calls → 按 FinalDecision / Response 解析并保留 finish_reason == "length" 直接抛 LLMOutputError。
        :param request:
        :return:
        """
        self.stats.decisions += 1
        # d1 请求模型 自动添加提示词
        tool_specs = _build_tools(request)
        messages = _build_message(request)
        # d2 对模型请求记录次数 语法问题兜底自动重试
        for attempt in range(1,MAX_FORMAT_ATTEMPTS+1):
            content = ""
            tool_calls = None  # 关键：每轮重置
            finish_reason = ""
            stage = "complete"
            try:
                content, tool_calls, finish_reason = await self._complete(messages, tool_specs)
                if finish_reason == "length":
                    raise LLMOutputError("模型返回信息过长", finish_reason="length")
                if tool_calls:
                    stage = "tool_parse"
                    decision = _parse_tool_calls(tool_calls, finish_reason)
                    self.stats.native_tool_calls += 1
                else:
                    stage = "final_parse"
                    decision = _parse_final(content, finish_reason)
                return decision
            except LLMOutputError as exc:
                if finish_reason == "length" or  attempt == MAX_FORMAT_ATTEMPTS:
                    exc.attempts = attempt
                    self.stats.failed += 1
                    raise
                if attempt == 1:
                    self.stats.retried += 1
                #  消息中添加错误信息  新建列表，不改原列表
                if stage == "tool_parse":
                    correction = _tool_call_correction_message(exc.error_summary)
                elif stage == "final_parse":
                    correction = _correction_message(exc.error_summary)
                else:
                    # _complete 返回空响应等中间态：不要默认要求最终 JSON
                    correction = (
                        "上一条回复为空或无法解析。请根据任务需要重新发起原生工具调用，"
                        "或输出符合系统提示的最终结论 JSON。"
                    )

                messages = messages + [
                    Message(role="assistant", content=content),
                    Message(role="user", content=correction),
                ]
        raise LLMOutputError("格式重试次数耗尽")

    async def aclose(self) -> None:
        await self.client.close()