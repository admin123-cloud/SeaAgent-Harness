import re

from openai_llm_adapter import OpenAiLLMClient
from tool_registry import ToolRegistry,execute

# ReAct 提示词模板
REACT_PROMPT_TEMPLATE = """
请注意，你是一个有能力调用外部工具的智能助手。

可用工具如下:
{tools}

请严格按照以下格式进行回应:

Thought: 你的思考过程，用于分析问题、拆解任务和规划下一步行动。
Action: 你决定采取的行动，必须是以下格式之一:
- `{{tool_name}}[{{tool_input}}]`:调用一个可用工具。
- `Finish[最终答案]`:当你认为已经获得最终答案时。
- 当你收集到足够的信息，能够回答用户的最终问题时，你必须在Action:字段后使用 Finish[最终答案] 来输出最终答案。

现在，请开始解决以下问题:
Question: {question}
History: {history}
"""

def _parse_output(text: str) -> tuple[str | None, str | None]:
    # Thought: 匹配到第一个 Action: 或文本末尾
    thought_match = re.search(r"Thought:\s*(.*?)(?=\nAction:|$)", text, re.DOTALL)
    # Action: 只取到后续 Observation: / Thought: / Action: 之前，防止模型自编后续轮次
    action_match = re.search(
        r"Action:\s*(.*?)(?=\n(?:Observation|Thought|Action):|$)",
        text,
        re.DOTALL,
    )
    thought = thought_match.group(1).strip() if thought_match else None
    action = action_match.group(1).strip() if action_match else None
    return thought, action


def _parse_action(action_text: str) -> tuple[str | None, str | None]:
    """用括号平衡扫描提取第一个完整的 tool_name[{...}]，避免贪婪匹配到后续 Action。"""
    match = re.match(r"(\w+)\s*\[", action_text)
    if not match:
        return None, None
    tool_name = match.group(1)
    start = match.end() - 1  # 指向 '['

    depth = 0
    in_str = False
    escape = False
    for i in range(start, len(action_text)):
        ch = action_text[i]
        if escape:
            escape = False
            continue
        if ch == "\\" and in_str:
            escape = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if not in_str:
            if ch == "[":
                depth += 1
            elif ch == "]":
                depth -= 1
                if depth == 0:
                    return tool_name, action_text[start + 1 : i].strip()
    return None, None

class ReActAgent:
    def __init__(self, llm_client: OpenAiLLMClient, tool_registry: ToolRegistry, max_steps: int = 5):
        self.llm_client = llm_client
        self.tool_registry = tool_registry
        self.max_steps = max_steps
        self.history = []

    def run(self, id:str,question: str,expect_tool:str,should_refuse:bool = False):
        """
        运行用户请求的一次问题
        """
        self.history = []
        current_step = 0
        tool_errors = 0

        while current_step < self.max_steps:
            current_step += 1
            print(f"---当前case:{id},执行第{current_step}步---")

            #1.提示词修改
            tool_spec = self.tool_registry.list_tool_specs()
            history_str = "\n".join(self.history)
            prompt = REACT_PROMPT_TEMPLATE.format(
                tools = tool_spec,
                question = question,
                history = history_str,
            )
            print(f"---case:{id},本轮提示词{prompt}")

            # 2.调用LLM思考
            messages = [{"role": "user","content": prompt}]
            response_text = self.llm_client.think(messages = messages)

            if not response_text:
                print("LLM没有正常恢复")
                break

            #3.继续LLM输出
            though,action = _parse_output(response_text)
            if though:
                print(f"思考{though}")
            if not action:
                print("警告:未能解析出有效Action")
                break

            # 4. 执行Action
            if action.startswith("Finish"):
                # 如果是Finish指令，提取最终答案并结束
                # 答案可能跨多行，且模型的括号风格不稳定：锚定 -> 宽松 -> 兜底
                finish_match = re.match(r"Finish\s*\[(.*)\]\s*$", action, re.DOTALL)
                final_answer = (
                    finish_match.group(1).strip()
                    if finish_match
                    else action[len("Finish"):].strip(" []:：\n")
                )
                if not final_answer:
                    print("警告:Finish 未携带有效答案，流程终止。")
                    return None
                print(f"🎉 case:{id}，最终答案: {final_answer}")
                return final_answer

            tool_name, tool_input = _parse_action(action)
            if not tool_name or not tool_input:
                # ... 处理无效Action格式 ...
                self.history.append(f"工具调用动作解析失败:{action}]")
                tool_errors += 1
                if tool_errors >= 5:
                    break
                continue

            print(f"🎬 case:{id}，行动预期工具{expect_tool}: {tool_name}[{tool_input}]")

            observation = execute(tool_name,tool_input)
            print(f"case:{id}，调用工具{tool_name}:{tool_input},观察: {observation}")

            #5.讲历史记录写入历史
            self.history.append(f"Action:{tool_name}[{tool_input}]")
            self.history.append(f"Observation:{observation}")

        print("已到达最大部署，流程终止")
