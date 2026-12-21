class MCPConnectionError(Exception):
    """ MCP服务连接失败 """

class MCPInvocationError(Exception):
    """ MCP服务调用失败 """

class MCPAuthError(MCPInvocationError):
    """MCP 工具鉴权失败（401）。"""