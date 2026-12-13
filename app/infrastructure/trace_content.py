"""
作者：AGI|林溪
时间：2026-12-14
描述：只为调试观测生成脱敏副本，不改变模型请求和工具参数。
"""

import json
import re
from typing import Any


_MASK = "[已隐藏]"
_LIMIT = 16000
_FIELD = (
    r"api[_-]?key|access[_-]?key|token|passphrase|password|passwd|pwd|secret|authorization|"
    r"cookie|headers?|credential|private[_-]?key|密码|口令|密钥|令牌"
)
_SENSITIVE = re.compile(_FIELD, re.I)
_ASSIGNMENT = re.compile(rf"""(?i)(?:{_FIELD})[\w-]*["']?\s*(?:[:=：]|\s+)\s*""")
_CREDENTIAL = re.compile(
    r"(?i)(?:\b(?:bearer|basic)\s+\S+|\b(?:sk|pk)-[a-z0-9_-]+|"
    r"eyJ[\w-]+\.[\w-]+\.[\w-]+|\b[a-z]{1,16}://\S+@\S+|-----BEGIN .*PRIVATE KEY-----)"
)


def _clean(value: Any, depth: int = 0) -> Any:
    """递归处理结构化数据，包括工具调用中被 JSON 编码的 arguments。"""
    if depth > 12:
        return _MASK
    if isinstance(value, dict):
        return {
            (_MASK if _CREDENTIAL.search(key) else key): _MASK
            if _SENSITIVE.search(key)
            else _clean(item, depth + 1)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_clean(item, depth + 1) for item in value]
    if not isinstance(value, str):
        return value
    text = value.strip()
    if text.startswith(("{", "[")):
        try:
            parsed = json.loads(text)
        except ValueError:
            pass
        else:
            return json.dumps(_clean(parsed, depth + 1), ensure_ascii=False)
    # 对疑似包含凭据的整段文本保守处理，避免只遮住第一个单词。
    if _ASSIGNMENT.search(text) or _CREDENTIAL.search(text):
        return _MASK
    return value


def safe_content(value: Any) -> Any:
    """先脱敏再限制单个输入或输出的长度，异常时由调用方放弃采集。"""
    clean = _clean(value)
    text = clean if isinstance(clean, str) else json.dumps(clean, ensure_ascii=False)
    if len(text) > _LIMIT:
        return text[:_LIMIT] + "…[已截断]"
    return clean
