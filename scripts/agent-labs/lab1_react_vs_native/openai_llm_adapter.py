import os
from openai import OpenAI
from dotenv import load_dotenv
from typing import List, Dict,Any

# 加载 .env 文件中的环境变量
load_dotenv()


def tracker_token(response):
    if not response or not response.usage:
        print("⚠️ 本次响应没有返回 usage 数据")
        return None
    usage = response.usage
    prompt_tokens = usage.prompt_tokens
    completion_tokens = usage.completion_tokens
    total_tokens = usage.total_tokens

    print(f"📊 Token 统计: 提示词: {prompt_tokens} | 生成: {completion_tokens} | 总计: {total_tokens}")
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens
    }

class OpenAiLLMClient:
    """
    为lab1定制 "Agents" 哭护短
    它用于调用任何兼容OpenAI接口的服务，并默认使用流式响应。
    """

    def __init__(self, model: str = None, apiKey: str = None, baseUrl: str = None, timeout: int = None):
        """
        初始化客户端。优先使用传入参数，如果未提供，则从环境变量加载。
        """
        self.model = model or os.getenv("LLM_MODEL")
        apiKey = apiKey or os.getenv("LLM_API_KEY")
        baseUrl = baseUrl or os.getenv("LLM_BASE_URL")
        timeout = timeout or int(os.getenv("LLM_TIMEOUT", 60))

        if not all([self.model, apiKey, baseUrl]):
            raise ValueError("模型ID、API密钥和服务地址必须被提供或在.env文件中定义。")

        self.client = OpenAI(api_key=apiKey, base_url=baseUrl, timeout=timeout)

    def think(self, messages: List[Dict[str, str]], temperature: float = 0) -> str:
        """
        调用大语言模型进行思考，并返回其响应。
        """
        print(f"🧠 正在调用 {self.model} 模型...")
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=messages,
                temperature=temperature,
                stream=False,
                stop=["Observation:", "\nObservation:"],
            )
            tracker_token(response)
            if not response.choices or response.choices[0].message is None:
                print(f"✅ 大语言模型响应空:{response.choices[0]}")
                return ""
            print(f"✅ 大语言模型响应成功:{response.choices[0].message.content}")
            return response.choices[0].message.content or ""
        except Exception as e:
            print(f"❌ 调用LLM API时发生错误: {e}")
            return None

    def decide(self, messages: List[Dict[str, str]],tool_specs:list[dict], temperature: float = 0) -> tuple[str,list|None, str]:
        """
        调用大语言模型进行思考，并返回其响应。
        native
        """
        print(f"🧠 正在调用 {self.model} 模型...")
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=messages,
                temperature=temperature,
                stream=False,
                tools=tool_specs
            )
            tracker_token(response)
            if not response.choices or response.choices[0].message is None:
                print(f"✅ 大语言模型响应空:{response.choices[0]}")
                return "","",""
            print(f"✅ 大语言模型响应成功:{response.choices[0].message.content},结束原因是{response.choices[0].finish_reason}")
            choice = response.choices[0]
            content = choice.message.content or ""
            tool_calls = choice.message.tool_calls
            if not content or not content.strip():
                print("模型响应内容为空")
                #return "","",""
            return content, tool_calls,choice.finish_reason or "stop"
        except Exception as e:
            print(f"❌ 调用LLM API时发生错误: {e}")
            return "","",""
