"""
作者：AGI|林溪
时间：2026-12-10
描述：预览并离线合并 Java 版会话与模型档案，保留目标数据和当前模型。
"""

import argparse
import hashlib
import json
import os
import tempfile
import uuid
from pathlib import Path

from .application.session_service import MAX_SESSIONS


def _object_file(path: Path, default: dict | None = None) -> dict:
    """严格读取 JSON 对象，损坏的文件不能当作空文件处理。"""
    if default is not None and not path.exists():
        return default
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeError) as exc:
        raise ValueError(f"{path.name} 不是有效的 UTF-8 JSON") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{path.name} 需要包含 JSON 对象")
    return value


def _entries(root: dict, key: str) -> list[dict]:
    """校验容器和记录格式，避免部分数据被静默忽略。"""
    entries = root.get(key)
    if not isinstance(entries, list) or any(not isinstance(item, dict) for item in entries):
        raise ValueError(f"{key} 需要包含对象数组")
    return entries


def _import_id(item: dict) -> str:
    """使用旧记录 ID 生成稳定的新 ID，重复导入时可直接跳过。"""
    original = item.get("id")
    if not isinstance(original, str) or not original.strip():
        raise ValueError("旧记录缺少 ID")
    return "java_" + hashlib.sha256(original.encode()).hexdigest()[:20]


def _context(old: dict | None) -> dict | None:
    """将旧版分组的 Token 数转换为新版上下文统计。"""
    if old is None:
        return None

    def tokens(category: str) -> int:
        """取单个旧分类的 Token 数，缺失分类按零处理。"""
        return old.get(category, {}).get("tokens", 0)

    stats = {
        "system": tokens("systemPrompt"),
        "toolSchemas": tokens("toolDefs"),
        "history": tokens("assistant") + tokens("user"),
        "observations": tokens("toolResult"),
    }
    return {**stats, "total": old.get("total", sum(stats.values()))}


def _trace(events: list[dict]) -> list[dict]:
    """转换事件名称，并为旧工具调用和返回补齐回放用 ID。"""
    result = []
    current_tool = None
    for event in events:
        kind = event["type"]
        detail = event.get("detail") or ""
        record = {"kind": kind, "title": event["label"], "detail": detail}
        if kind == "tool_call":
            current_tool = {
                "toolId": f"legacy_{len(result)}",
                "tool": detail.split()[0] if detail.strip() else "工具",
            }
            result.append({**record, "kind": "tool_plan", "data": current_tool})
            record["data"] = current_tool
        elif kind == "tool_result" and current_tool:
            record["data"] = {**current_tool, "observation": detail}
            current_tool = None
        result.append(record)
    return result


def _session(entry: dict) -> dict:
    """转换会话元数据、消息、记忆以及最新回合的观测快照。"""
    history = []
    for message in _entries({"history": entry.get("history", [])}, "history"):
        role, content = message.get("role"), message.get("content")
        if role not in {"user", "assistant"} or not isinstance(content, str):
            raise ValueError("旧历史消息包含不支持的角色或正文")
        history.append({"role": role, "content": content, "model": message.get("model")})
    trace = _trace(entry.get("trace", []))
    last_answer = next((item for item in reversed(history) if item["role"] == "assistant"), None)
    if last_answer is not None and trace:
        last_answer["trace"] = trace
    created = int(entry["createdAt"])
    return {
        "id": _import_id(entry),
        "title": entry.get("title") or "导入的会话",
        "createdAt": created,
        "updatedAt": int(entry.get("updatedAt", created)),
        "historySize": len(history),
        "harness": {
            "history": history,
            "memory": {item["key"]: item["value"] for item in entry.get("memory", [])},
            "trace": trace,
            "context": _context(entry.get("context")),
            "ctxTimeline": [
                {
                    "turn": item["turn"],
                    "tokens": item["tokens"],
                    "messages": item.get("msgs", 0),
                    "compacted": bool(item.get("compact")),
                }
                for item in entry.get("ctxTimeline", [])
            ],
            "lastCompact": entry.get("lastCompact"),
        },
    }


def _profile(entry: dict, include_key: bool) -> dict:
    """转换模型档案为可保存的字段，默认省略凭据。"""
    return {
        "id": _import_id(entry),
        "name": str(entry.get("name") or entry.get("model") or "导入的模型"),
        "base_url": str(entry.get("baseUrl") or ""),
        "endpoint": str(entry.get("endpoint") or "/chat/completions"),
        "model": str(entry.get("model") or "mock"),
        "reasoning_effort": str(entry.get("reasoningEffort") or ""),
        "api_key": str(entry.get("apiKey") or "") if include_key else "",
    }


def _merge(target: dict, key: str, incoming: list[dict]) -> int:
    """追加新 ID，保留目标记录的内容和原有顺序。"""
    records = _entries(target, key)
    identifiers = {item["id"] for item in records}
    added = 0
    for item in incoming:
        if item["id"] not in identifiers:
            records.append(item)
            identifiers.add(item["id"])
            added += 1
    return added


def _atomic_write(path: Path, content: bytes) -> None:
    """将仅属主可读写的临时文件原子替换到目标。"""
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
    try:
        temporary.write_bytes(content)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def import_data(
    destination: Path,
    *,
    sessions: Path | None = None,
    profiles: Path | None = None,
    apply: bool = False,
    include_keys: bool = False,
) -> dict[str, int | bool]:
    """先校验来源和目标，再预览或备份并写入有新增记录的文件。"""
    if sessions is None and profiles is None:
        raise ValueError("至少指定一个旧数据文件")
    targets = {destination / "sessions.json", destination / "model-profiles.json"}
    resolved_targets = {target.resolve() for target in targets}
    if any(source.resolve() in resolved_targets for source in (sessions, profiles) if source):
        raise ValueError("源文件和目标文件必须不同")
    pending = {}
    report = {"applied": apply}
    for key, source, filename in (
        ("sessions", sessions, "sessions.json"),
        ("profiles", profiles, "model-profiles.json"),
    ):
        if source is None:
            continue
        entries = _entries(_object_file(source), key)
        incoming = [_session(item) if key == "sessions" else _profile(item, include_keys) for item in entries]
        path = destination / filename
        default = {key: []} if key == "sessions" else {key: [], "active_id": ""}
        target = _object_file(path, default)
        added = _merge(target, key, incoming)
        if key == "sessions" and len(target[key]) > MAX_SESSIONS:
            raise ValueError(f"合并后会话超过 {MAX_SESSIONS} 个，请选择其他数据目录")
        report[f"{key}_added"] = added
        report[f"{key}_skipped"] = len(incoming) - added
        if added:
            pending[path] = json.dumps(target, ensure_ascii=False, indent=2).encode()
    if apply and pending:
        destination.mkdir(parents=True, exist_ok=True)
        for path in pending:
            if path.exists():
                backup = path.with_name(f"{path.name}.{uuid.uuid4().hex[:12]}.bak")
                _atomic_write(backup, path.read_bytes())
        for path, data in pending.items():
            _atomic_write(path, data)
    return report


def main() -> None:
    """提供只打印计数的命令行入口。"""
    parser = argparse.ArgumentParser(description="离线导入 Java 版会话或模型档案")
    parser.add_argument("--sessions", type=Path)
    parser.add_argument("--profiles", type=Path)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--apply", action="store_true", help="执行写入，默认仅预览")
    parser.add_argument("--include-api-keys", action="store_true", help="同时写入新导入档案的 API Key")
    args = parser.parse_args()
    try:
        report = import_data(
            args.data_dir,
            sessions=args.sessions,
            profiles=args.profiles,
            apply=args.apply,
            include_keys=args.include_api_keys,
        )
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
        parser.exit(1, f"导入失败（{type(exc).__name__}），请检查文件格式或路径。\n")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
