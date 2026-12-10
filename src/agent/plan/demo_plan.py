
from dotenv import load_dotenv

# 必须在导入 tool_search 之前执行：它在 import 期就会读取 TAVILY_API_KEY
load_dotenv()

from src.agent.react.hello_agent import HelloAgentsLLM
from src.agent.plan.plan_and_solve import PlanAndSolveAgent



def main() -> None:
    # 1. 模型客户端（书里的 HelloAgentsLLM）
    llm_client = HelloAgentsLLM()


    # 3. 装配 Agent 并跑一轮
    agent = PlanAndSolveAgent(llm_client=llm_client)
    answer = agent.run("问题: 一个水果店周一卖出了15个苹果。周二卖出的苹果数量是周一的两倍。周三卖出的数量比周二少了5个。请问这三天总共卖出了多少个苹果？")

    print("\n=== 最终答案 ===")
    print(answer)


if __name__ == "__main__":
    main()
