"""ReAct 冒烟入口：对照《Hello-Agents》(6) 运行实例。

运行：python -m src.agent.react.demo_react

装配顺序与书里的 main.py 一致：模型客户端 -> 工具箱注册 -> Agent 跑一轮。
"""
from dotenv import load_dotenv

# 必须在导入 tool_search 之前执行：它在 import 期就会读取 TAVILY_API_KEY
load_dotenv()

from src.agent.react.hello_agent import HelloAgentsLLM
from src.agent.react.react_agent import ReActAgent
from src.agent.react.tool_executor import ToolExecutor
from src.agent.react.tool_search import search


def main() -> None:
    # 1. 模型客户端（书里的 HelloAgentsLLM）
    llm_client = HelloAgentsLLM()

    # 2. 工具箱 + 注册搜索工具（书里是 SerpApi，这里用 Tavily）
    tool_executor = ToolExecutor()
    tool_executor.registerTool(
        "Search",
        "一个网页搜索引擎。当你需要回答关于时事、事实以及在你的知识库中找不到的信息时，应使用此工具。",
        search,
    )

    # 3. 装配 Agent 并跑一轮
    agent = ReActAgent(llm_client=llm_client, tool_executor=tool_executor, max_steps=8)
    answer = agent.run("华为最新发布的手机型号及主要卖点")

    print("\n=== 最终答案 ===")
    print(answer)


if __name__ == "__main__":
    main()
