from openai_llm_adapter import OpenAiLLMClient
from tool_registry import ToolRegistry
import json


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
        self.history = _build_init_message(question)
        current_step = 0

        while current_step < self.max_steps:
            current_step += 1
            print(f"---当前case:{id},执行第{current_step}步---")

            #1.提示词修改

            print(f"---case:{id},本轮提示词{self.history}")

            # 2.调用LLM思考
            openai_tools = convert_to_openai_tools(self.tool_registry.list_tool_specs())
            content, finish_reason = self.llm_client.decide(messages=self.history,tool_specs=openai_tools)

            if not content:
                print("LLM没有正常回复")
                break

            # 3.继续LLM输出

            if content:
                print(f"思考{content}")
            if not finish_reason:
                print("警告:未能解析出有效Action")
                break