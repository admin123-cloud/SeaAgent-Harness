from openai_llm_adapter import OpenAiLLMClient
from tool_registry import ToolRegistry,execute


def _build_init_message(request:str) -> list[dict[str, str]]:
    return [
        # 系统提示词
        {
            "role": "system",
            "content": (
                "你是 SRE 辅助决策模型。\n"
            ),
        },
        {
            "role": "user",
            "content": request,
        },
    ]
def convert_to_openai_tools(raw_tools: list[tuple[str, dict]]) -> list[dict]:
    openai_tools = []
    for name, spec in raw_tools:
        openai_tools.append({
            "type": "function",
            "function": {
                "name": name,
                "description": spec.get("description", ""),
                "parameters": spec.get("input_schema", {})
            }
        })
    return openai_tools

class RuntimeAgent:
    def __init__(self, llm_client: OpenAiLLMClient, tool_registry: ToolRegistry, max_steps: int = 5):
        self.llm_client = llm_client
        self.tool_registry = tool_registry
        self.max_steps = max_steps
        self.history = []

    def run(self, id: str, question: str, expect_tool: str, should_refuse: bool = False):
        """
        运行用户请求的一次问题
        """
        self.history = []
        self.history = _build_init_message(question)
        current_step = 0
        openai_tools = convert_to_openai_tools(self.tool_registry.list_tool_specs())

        while current_step < self.max_steps:
            current_step += 1
            print(f"---当前case:{id},执行第{current_step}步---")

            #1.提示词修改

            print(f"---case:{id},本轮提示词{self.history}")

            # 2.调用LLM思考
            content, tool_calls,finish_reason = self.llm_client.decide(messages=self.history,tool_specs=openai_tools)

            self.history.append({
                "role": "assistant",
                "content": content,
                # 注意：Python SDK 的对象可以直接放回 messages 吗？通常需要用 model_dump() 转成字典
                "tool_calls": [tc.model_dump() for tc in tool_calls] if tool_calls else None
            })

            if not content and not tool_calls:
                print("LLM没有正常回复")
                break

            # 3.继续LLM输出
            if content:
                print(f"思考{content}")
            if not finish_reason:
                print("警告:未能解析出有效Action")
                break
            if finish_reason == "tool_calls":
                # openai 的工具调用格式
                for tool_call in tool_calls:
                    call_content = tool_call.model_dump()
                    tool_call_id = call_content.get("id")
                    tool_call_name = call_content.get("function").get("name")
                    tool_call_input = call_content.get("function").get("arguments")
                    print(f"🎬 case:{id}，工具调用id:{tool_call_id}: {tool_call_name}[{tool_call_input}]")
                    observation = execute(tool_call_name, tool_call_input)
                    print(f"case:{id}，调用工具{tool_call_name}:{tool_call_input},观察: {observation}")
                    # 5.讲历史记录写入历史
                    self.history.append({
                        "role": "tool",
                        "tool_call_id": tool_call_id,
                        "content": observation,
                    })
            if finish_reason ==  "stop":
                break
