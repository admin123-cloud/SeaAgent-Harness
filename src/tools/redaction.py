from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any


# 纯函数/无状态规则 + 可选运行时精确值集合，不依赖 agent / skills / bootstrap
# ---- 预编译正则（Layer 3：文本正则兜底） ----

# 1. 完整 PEM 私钥块（跨行）
_PEM_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.DOTALL,
)
# 1b. 残缺 PEM 私钥块兜底（上游日志已被 K8s/容器引擎截断，缺少 END 标记）
_PEM_PRIVATE_KEY_UNCLOSED_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?=\n\s*\n|\Z)"
)

# 2. 独立出现的标准三段式 JWT（即使没有 Bearer 前缀也能命中）
_JWT_RE = re.compile(
    r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"
)

# 3. Authorization: Bearer <token> / Bearer <token>
_BEARER_RE = re.compile(
    r"(?i)(\b(?:authorization\s*[:=]\s*)?bearer\s+)(?!\[REDACTED)([A-Za-z0-9._~+/=-]{8,})"
)

# 4. Authorization: Basic <base64>
_BASIC_AUTH_RE = re.compile(
    r"(?i)(\bauthorization\s*[:=]\s*basic\s+)(?!\[REDACTED)([A-Za-z0-9+/=]{8,})"
)

# 5. URL 内嵌凭据：scheme://user:pass@host（保留 scheme、user、host 方便排障，仅脱敏 password；支持密码内含未转义 @）
_URL_CREDS_RE = re.compile(
    r"(\b[a-zA-Z][a-zA-Z0-9+.-]{1,15}://)([^/\s:@\"'`]*):(?!\[REDACTED)([^/\s\"'`]+)@"
)

# 6. 常见 API Key / 云凭据特征前缀
_KNOWN_API_KEY_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{16,}|AKIA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{10,})\b"
)

# 7. kubeconfig 专有敏感键（YAML / JSON 行内）
_KUBECONFIG_KV_RE = re.compile(
    r"(?im)^(\s*[\"']?(?:client-key-data|client-certificate-data|certificate-authority-data|"
    r"id-token|refresh-token|client-secret)[\"']?\s*:\s*)([\"']?)(?!\[REDACTED)([^\s,\"'}\]]+)([\"']?)"
)

# 8. 通用敏感 k=v / k: v（要求键名以敏感词结尾，天然放行 secretName / max_tokens / exit_code 等）
_GENERIC_KV_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_-])"
    r"([\"']?[A-Za-z0-9_.-]*(?:password|passwd|pwd|secret|secret[_-]?key|signing[_-]?key|"
    r"token|api[_-]?key|apikey|access[_-]?key|private[_-]?key|client[_-]?secret|auth[_-]?key|"
    r"db[_-]?pass|mysql[_-]?pwd|redis[_-]?pass)[\"']?\s*[:=]\s*)"
    r"(?:\"([^\"\r\n]+)\"|'([^'\r\n]+)'|([^\s,;\"'`}\]]+))"
)

# 9. 可选：RFC1918 私网 IP（默认关闭，避免遮蔽 Pod IP 排障线索；按需开启）
_INTERNAL_IP_RE = re.compile(
    r"\b(?:10(?:\.\d{1,3}){3}|192\.168(?:\.\d{1,3}){2}|172\.(?:1[6-9]|2\d|3[0-1])(?:\.\d{1,3}){2})\b"
)

# Layer 2：结构化字典键名 & K8s env 兄弟键名判定（同样锚定边界结尾防误伤）
_SENSITIVE_KEY_RE = re.compile(
    r"(?i)(?:^|[_.-])(?:password|passwd|pwd|secret|secret[_-]?key|signing[_-]?key|"
    r"token|api[_-]?key|apikey|access[_-]?key|private[_-]?key|client[_-]?secret|auth[_-]?key|"
    r"authorization|cookie|set[_-]?cookie|client[_-]?key[_-]?data|client[_-]?certificate[_-]?data|"
    r"certificate[_-]?authority[_-]?data|id[_-]?token|refresh[_-]?token|connection[_-]?string|"
    r"dsn|db[_-]?pass|mysql[_-]?pwd|redis[_-]?pass)$"
)

# 不值得替换的无害字面值（避免把 token=null 或 password=None 误记成凭据泄露）
_BENIGN_VALUES = frozenset({"true", "false", "null", "none", "<none>", "n/a", "na", "nil", "****", "***"})


def is_sensitive_key(key: str) -> bool:
    """判断字典键名或 K8s env 名称是否属于敏感凭据字段。"""
    return bool(_SENSITIVE_KEY_RE.search(key.strip()))


@dataclass(frozen=True)
class RedactionConfig:
    """输出脱敏与截断管道配置（纯本地、无外部依赖）。"""

    # 已知高危密钥精确值（如运行时加载的 kubeconfig token、API Key）
    exact_secrets: tuple[str, ...] = ()
    # 单字符串最大保留字符数（先脱敏后截断）
    max_string_chars: int = 16_000
    # 单次工具结果累计文本预算上限（防止多字段拼装撑爆上下文）
    max_total_chars: int = 64_000
    # 精确匹配最小长度阈值（过滤短串防误伤）
    min_secret_length: int = 6
    # 是否脱敏 RFC1918 内网 IP（默认关闭以保留 Pod IP 排查线索，可按策略开启）
    redact_internal_ips: bool = False

    def __post_init__(self) -> None:
        if self.max_string_chars <= 0:
            raise ValueError(f"max_string_chars 必须 > 0，当前为 {self.max_string_chars!r}")
        if self.max_total_chars <= 0:
            raise ValueError(f"max_total_chars 必须 > 0，当前为 {self.max_total_chars!r}")
        if self.min_secret_length < 1:
            raise ValueError(f"min_secret_length 必须 >= 1，当前为 {self.min_secret_length!r}")
        # 清洗精确密钥列表：去重、忽略过短噪声、按长度降序排列（避免短串先切碎长串）
        cleaned = sorted(
            {
                s.strip()
                for s in self.exact_secrets
                if isinstance(s, str) and len(s.strip()) >= self.min_secret_length
            },
            key=len,
            reverse=True,
        )
        object.__setattr__(self, "exact_secrets", tuple(cleaned))


@dataclass(frozen=True)
class RedactionResult:
    """脱敏与截断结果元信息（严禁包含任何命中的敏感原文）。"""

    value: Any
    redacted: bool
    redacted_count: int
    matched_rules: tuple[str, ...]
    truncated: bool


@dataclass
class _WalkState:
    """单次 redact_value/redact_text 执行期的临时状态（无共享状态，协程安全）。"""

    redacted_count: int = 0
    _rules_seen: set[str] = field(default_factory=set)
    _rules_order: list[str] = field(default_factory=list)
    truncated: bool = False
    used_chars: int = 0

    def record(self, rule_name: str, count: int = 1) -> None:
        if count <= 0:
            return
        self.redacted_count += count
        if rule_name not in self._rules_seen:
            self._rules_seen.add(rule_name)
            self._rules_order.append(rule_name)

    def rules_tuple(self) -> tuple[str, ...]:
        return tuple(self._rules_order)


class OutputRedactor:
    """
    工具结果脱敏与截断管道：
    1. Layer 1：已知密钥精确匹配（降序替换）
    2. Layer 2：递归结构化敏感键 + K8s env 兄弟键 + K8s Secret 整块脱敏
    3. Layer 3：多规则正则兜底（PEM / JWT / Bearer / Basic / URL 密码 / kubeconfig / KV）
    4. Layer 4：先脱敏、后截断（单字段上限 + 累计总预算），附带 TRUNCATED 标记
    """

    def __init__(
        self,
        config: RedactionConfig | None = None,
        *,
        exact_secrets: Iterable[str] | None = None,
    ) -> None:
        base = config or RedactionConfig()
        if exact_secrets is not None:
            merged = (*base.exact_secrets, *exact_secrets)
            base = RedactionConfig(
                exact_secrets=merged,
                max_string_chars=base.max_string_chars,
                max_total_chars=base.max_total_chars,
                min_secret_length=base.min_secret_length,
                redact_internal_ips=base.redact_internal_ips,
            )
        self._config = base

    @property
    def config(self) -> RedactionConfig:
        return self._config

    def redact_text(self, text: str) -> RedactionResult:
        """对纯文本执行脱敏与截断（常用于异常消息、日志与单测）。"""
        state = _WalkState()
        safe = self._process_str(text, state)
        return RedactionResult(
            value=safe,
            redacted=state.redacted_count > 0,
            redacted_count=state.redacted_count,
            matched_rules=state.rules_tuple(),
            truncated=state.truncated,
        )

    def redact_value(self, value: Any) -> RedactionResult:
        """对任意工具返回结构（dict/list/str/标量）做深拷贝式递归脱敏与截断，不修改入参原对象。"""
        state = _WalkState()
        safe = self._walk(value, state)
        return RedactionResult(
            value=safe,
            redacted=state.redacted_count > 0,
            redacted_count=state.redacted_count,
            matched_rules=state.rules_tuple(),
            truncated=state.truncated,
        )

    def _walk(self, obj: Any, state: _WalkState) -> Any:
        if isinstance(obj, str):
            return self._process_str(obj, state)
        if isinstance(obj, dict):
            return self._walk_dict(obj, state)
        if isinstance(obj, list):
            return [self._walk(item, state) for item in obj]
        if isinstance(obj, tuple):
            return tuple(self._walk(item, state) for item in obj)
        return obj

    def _walk_dict(self, data: dict[Any, Any], state: _WalkState) -> dict[Any, Any]:
        # K8s Secret 对象兜底保护：整个 data / stringData 映射的值全部脱敏
        is_k8s_secret_obj = str(data.get("kind", "")).strip() == "Secret"
        # K8s Pod env 项典型结构：{"name": "DB_PASSWORD", "value": "..."}
        env_name = data.get("name")
        is_sensitive_env_entry = (
            isinstance(env_name, str)
            and "value" in data
            and is_sensitive_key(env_name)
        )

        out: dict[Any, Any] = {}
        for k, v in data.items():
            key_str = str(k)

            # 1) K8s Secret 对象的 data / stringData 子字典全量脱敏
            if is_k8s_secret_obj and key_str in ("data", "stringData") and isinstance(v, dict):
                secret_map: dict[Any, Any] = {}
                for sk, sv in v.items():
                    if sv is None or sv == "":
                        secret_map[sk] = sv
                    else:
                        state.record("k8s_secret_data")
                        secret_map[sk] = "[REDACTED:k8s_secret_data]"
                out[k] = secret_map
                continue

            # 2) K8s Pod containers[].env 兄弟键联动脱敏
            if is_sensitive_env_entry and key_str == "value" and isinstance(v, (str, int, float)) and not isinstance(v, bool):
                if isinstance(v, str) and (not v.strip() or v.strip().startswith("[REDACTED")):
                    out[k] = v
                else:
                    state.record("env_secret")
                    out[k] = "[REDACTED:env_secret]"
                continue

            # 3) 字典键名本身属于敏感凭据字段（标量值直接脱敏，复合结构继续递归）
            if is_sensitive_key(key_str) and isinstance(v, (str, int, float)) and not isinstance(v, bool):
                if isinstance(v, str):
                    stripped = v.strip()
                    if not stripped or stripped.startswith("[REDACTED") or stripped.lower() in _BENIGN_VALUES:
                        out[k] = v
                        continue
                state.record("sensitive_key")
                out[k] = "[REDACTED:sensitive_key]"
                continue

            # 4) 普通字段递归处理
            out[k] = self._walk(v, state)
        return out

    def _process_str(self, text: str, state: _WalkState) -> str:
        # 严格顺序：先脱敏（Layer 1 + Layer 3），再截断（Layer 4）
        clean = self._redact_str_only(text, state)
        return self._truncate_str(clean, state)

    def _redact_str_only(self, text: str, state: _WalkState) -> str:
        if not text:
            return text

        result = text

        # Layer 1：已知密钥精确匹配（已按长度降序）
        for secret in self._config.exact_secrets:
            if secret in result:
                hits = result.count(secret)
                result = result.replace(secret, "[REDACTED:exact_secret]")
                state.record("exact_secret", hits)

        # Layer 3：文本正则兜底
        result = self._sub_fixed(_PEM_PRIVATE_KEY_RE, "[REDACTED:pem_private_key]", "pem_private_key", result, state)
        result = self._sub_fixed(
            _PEM_PRIVATE_KEY_UNCLOSED_RE, "[REDACTED:pem_private_key]", "pem_private_key", result, state
        )
        result = self._sub_fixed(_JWT_RE, "[REDACTED:jwt_token]", "jwt_token", result, state)
        result = self._sub_fixed(_BEARER_RE, r"\1[REDACTED:bearer_token]", "bearer_token", result, state)
        result = self._sub_fixed(_BASIC_AUTH_RE, r"\1[REDACTED:basic_auth]", "basic_auth", result, state)
        result = self._sub_fixed(_URL_CREDS_RE, r"\1\2:[REDACTED:url_password]@", "url_password", result, state)
        result = self._sub_fixed(_KNOWN_API_KEY_RE, "[REDACTED:api_key_prefix]", "api_key_prefix", result, state)
        result = self._sub_fixed(
            _KUBECONFIG_KV_RE, r"\1\2[REDACTED:kubeconfig_secret]\4", "kubeconfig_secret", result, state
        )

        # 通用 k=v / k: v（通过回调避免误伤无害值与二次替换）
        def _replace_kv(match: re.Match[str]) -> str:
            prefix = match.group(1)
            dq_val, sq_val, bare_val = match.group(2), match.group(3), match.group(4)
            raw_val = dq_val if dq_val is not None else (sq_val if sq_val is not None else bare_val or "")
            stripped = raw_val.strip()
            if not stripped or stripped.startswith("[REDACTED") or stripped.lower() in _BENIGN_VALUES:
                return match.group(0)
            state.record("kv_secret")
            if dq_val is not None:
                return f'{prefix}"[REDACTED:kv_secret]"'
            if sq_val is not None:
                return f"{prefix}'[REDACTED:kv_secret]'"
            return f"{prefix}[REDACTED:kv_secret]"

        result = _GENERIC_KV_RE.sub(_replace_kv, result)

        if self._config.redact_internal_ips:
            result = self._sub_fixed(_INTERNAL_IP_RE, "[REDACTED:internal_ip]", "internal_ip", result, state)

        return result

    @staticmethod
    def _sub_fixed(
        pattern: re.Pattern[str],
        repl: str,
        rule_name: str,
        text: str,
        state: _WalkState,
    ) -> str:
        new_text, count = pattern.subn(repl, text)
        if count > 0:
            state.record(rule_name, count)
        return new_text

    def _truncate_str(self, text: str, state: _WalkState) -> str:
        remaining = max(0, self._config.max_total_chars - state.used_chars)
        allowed = min(self._config.max_string_chars, remaining)

        if len(text) <= allowed:
            state.used_chars += len(text)
            return text

        omitted = len(text) - allowed
        state.truncated = True
        state.used_chars += allowed
        marker = f"...[TRUNCATED: omitted {omitted} chars]"
        if allowed == 0:
            return marker
        return f"{text[:allowed]}\n{marker}"