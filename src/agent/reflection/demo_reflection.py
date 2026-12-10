
from dotenv import load_dotenv

from agent.reflection.reflection_agent import ReflectionAgent

# 必须在导入 tool_search 之前执行：它在 import 期就会读取 TAVILY_API_KEY
load_dotenv()

from src.agent.react.hello_agent import HelloAgentsLLM



def main() -> None:
    # 1. 模型客户端（书里的 HelloAgentsLLM）
    llm_client = HelloAgentsLLM()


    # 3. 装配 Agent 并跑一轮
    agent = ReflectionAgent(llm_client=llm_client)
    answer = agent.run("编写一个Python函数，找出1到n之间所有的素数 (prime numbers)")

    print("\n=== 最终答案 ===")
    print(answer)


if __name__ == "__main__":
    main()
