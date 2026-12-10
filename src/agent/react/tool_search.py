import os
from tavily import TavilyClient

# 先在终端设置：$env:TAVILY_API_KEY="tvly-你的key"
client = TavilyClient(api_key=os.environ["TAVILY_API_KEY"])


def search(query: str) -> str:
    resp = client.search(query=query, search_depth="basic", max_results=3)
    lines = []
    for item in resp.get("results", []):
        title = item.get("title", "")
        url = item.get("url", "")
        snippet = item.get("content", "")[:400]  # 控制 Observation 长度，防上下文爆炸
        lines.append(f"- {title}\n  URL: {url}\n  摘要: {snippet}")
    return "\n".join(lines) or "未找到相关结果"