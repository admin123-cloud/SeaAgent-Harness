

# 纯函数，只依赖标准库/typing；注意 UTF-8 字节截断用 encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore")，
# 不要把中文多字节字符截成乱码或按字符数误判体积！）


def summarize_pod(raw):
    #保留 name、namespace、phase、node、conditions、container_statuses（含 state、last_state、exit_code、reason、restart_count、ready）、resources、image；env 只留变量名列表 env_names，丢弃 value / secretKeyRef 内容！
    pass
def summarize_events(raw, max_items=30):
    #提取 type/reason/count/last_timestamp/message 并优先保留 Warning 事件、限制条数并标 truncated / total。
    pass
def summarize_logs(raw, max_lines=120, max_bytes=8192):
    #优先保留日志尾部（最新报错堆栈常在末尾），先脱敏再按行数与 UTF-8 字节双重限流，返回 {"content": ..., "returned_lines": ..., "truncated": ...}。
    pass
