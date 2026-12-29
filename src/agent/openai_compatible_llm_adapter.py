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
# 创建解析器
_AGENT_DECISION_ADAPTER = TypeAdapter(AgentDecision)


@dataclass
class FormatStats:
    decisions: int = 0  # decide() 被调用的次数
    retried: int = 0  # 至少触发过一次重试的决策数
    failed: int = 0  # 最终仍然格式失败的决策数

class Message(TypedDict):
    role:Literal["system", "user", "assistant","tool"]
    content:str| None # 但 tool 角色实际必须为 str
    tool_calls: NotRequired[list[ToolCall]]# 仅 assistant 使用
    tool_call_id:NotRequired[str]# 仅 tool 使用，且必须与前置 tool_calls[].id 匹配

def _build_tools(request):
    available_tools = request.context.get("available_tools", [])
    openai_tools = []
    for name, spec in available_tools:
        openai_tools.append({
            "type": "function",
            "function": {
                "name": name,
                "description": spec.get("description", ""),
                "parameters": spec.get("input_schema", {})
            }
        })
    return openai_tools

def _build_message(request) -> list[Message]:
    """把 request.context.get("agent_history", []) 中的 tool_call / tool_result 轮次
    翻译为标准 assistant（带 tool_calls）与 tool（带 tool_call_id、content=json.dumps(...)）；注意不要把 available_tools 原文重复塞进 user JSON 浪费 Token。
    """
    system_prompt = (""
        "你是 SRE 辅助决策模型。\n"
        "只返回一个合法 JSON 对象，不要返回 Markdown、代码块或其他说明。\n"
        "根对象只能使用以下两种格式之一。\n\n"
                        
        "信息足够可以直接给出结论时，只返回一个合法JSON对象：\n"
        '{"kind":"final","response":{'
            '"summary":"诊断结论",'
            '"findings":["发现1","发现2"],'
            '"evidence_ids":[],'
            '"confidence":0.9,'
            '"recommendations":["建议1"]'
        "}}\n"
                     
        "findings、recommendations、evidence_ids 的每个元素都必须是字符串，不要使用对象。\n\n"       
        "上下文中的 available_skills 是可用的 Skill 手册目录。\n"
        "agent_history 是已经执行过的工具调用及其结果；已经在其中出现过的 skill 不要重复加载，直接按其指引给出 final\n"
        "当问题匹配某个 skill 的 description 时，先用 tool_call 调用 read_skill 工具"
        "（参数用该 skill 的 load_ref）加载完整指引，再按指引组织诊断。\n\n"
                        
        "需要外部信息时返回 kind=tool_call；"
        "信息足够时返回 kind=final。"
        "字符串内部不要出现英文双引号，需要引用用「」")

    request_data = request.model_dump(mode="json")
    context = dict(request_data.get("context") or {})
    history = context.pop("agent_history", []) or []
    context.pop("available_tools", None)
    request_data["context"] = context
    messages: list[Message] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": json.dumps(request_data, ensure_ascii=False)},
    ]
    for entry in history:
        kind = entry.get("kind")
        if kind == "tool_call":
            # TODO: 把 entry["tool_calls"] 映射为 OpenAI tool_calls 列表
            # （id=call_id, type="function", function={"name": tool_name, "arguments": json.dumps(arguments, ensure_ascii=False)}）
            # append {"role": "assistant", "content": None, "tool_calls": [...]}
            ...
        elif kind == "tool_result":
            # TODO: 遍历 entry["results"]，每条 append {"role": "tool", "tool_call_id": r["call_id"], "content": json.dumps(r, ensure_ascii=False)}
            ...
    return messages

def _parse_tool_calls(raw_tool_calls, finish_reason) -> ToolCallDecision:
    parsed_calls: list[ToolCall] = []
    for tc in raw_tool_calls:
        pass
        # TODO:
        # 1. call_id = tc.id; tool_name = tc.function.name; raw_args = tc.function.arguments or "{}"
        # 2. try: args = json.loads(raw_args)  except json.JSONDecodeError as exc: 抛 LLMOutputError(..., finish_reason=finish_reason, error_summary=[...]) from exc
        # 3. 检查 isinstance(args, dict)（防模型把 arguments 返回成 list/str/null）
        # 4. parsed_calls.append(ToolCall(call_id=call_id, tool_name=tool_name, arguments=args))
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
            "模型响应不符合 AgentDecision  格式",
            raw_preview=content[:300],
            raw_tail=content[-200:],
            raw_length=len(content),
            finish_reason=finish_reason,
            error_summary=summary,
        ) from exc

def _parse(content, finish_reason) -> AgentDecision:
    try:
        return _AGENT_DECISION_ADAPTER.validate_json(content)
    except ValidationError  as exc:
        summary = []
        for e in exc.errors()[:5]:
            loc = ".".join(str(p) for p in e["loc"]) or "<root>"
            item = f"{loc}:{e['type']}"
            if e["type"] == "json_invalid":
                # 只含位置信息，不含输入内容
                item += f" ({e['msg']})"
            summary.append(item)
        raise LLMOutputError(
        "模型响应不符合 AgentDecision  格式",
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
        "格式必须与系统提示中的两种格式之一完全一致，"
        "不要添加 Markdown、代码块或任何解释。"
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
            content, tool_calls, finish_reason =  await self._complete(messages,tool_specs)
            try:
                if finish_reason == "length":
                    self.stats.failed += 1
                    raise LLMOutputError("模型返回信息过长", finish_reason="length")
                if tool_calls:
                    decision = _parse_tool_calls(tool_calls, finish_reason)
                else:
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
                messages = messages + [
                    Message(role="assistant",content= content),
                    Message(role="user", content= _correction_message(exc.error_summary)),
                ]
        raise LLMOutputError("格式重试次数耗尽")

    async def aclose(self) -> None:
        await self.client.close()