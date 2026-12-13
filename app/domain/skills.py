"""
作者：AGI|林溪
时间：2026-12-09
描述：加载和匹配技能包，通过渐进式披露减少无关上下文占用。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional


@dataclass(frozen=True)
class Skill:
    """一个技能包的名称、触发词和按需注入正文。"""

    name: str
    description: str
    triggers: List[str]
    body: str


class Skills:
    """技能集合。

    技能清单常驻上下文，只有命中触发词时才注入完整正文。
    """

    def __init__(self, items: Optional[List[Skill]] = None) -> None:
        """保存已加载的技能集合。"""
        self.items = items or []

    @classmethod
    def load(cls, root: Path) -> "Skills":
        """从 skills/*.md 和 skills/*/SKILL.md 加载技能。"""
        paths = list(root.glob("*.md")) + list(root.glob("*/SKILL.md"))
        items = []
        for path in sorted(paths):
            try:
                items.append(cls._parse(path.read_text(encoding="utf-8")))
            except OSError:
                continue
        return cls(items)

    @staticmethod
    def _parse(raw: str) -> Skill:
        """解析简化 Front Matter 和技能正文。"""
        name = ""
        description = ""
        triggers: List[str] = []
        body = raw
        if raw.startswith("---"):
            parts = raw.split("---", 2)
            if len(parts) == 3:
                meta, body = parts[1], parts[2]
                for line in meta.splitlines():
                    if ":" not in line:
                        continue
                    key, value = line.split(":", 1)
                    key, value = key.strip(), value.strip()
                    if key == "name":
                        name = value
                    elif key == "description":
                        description = value
                    elif key == "triggers":
                        triggers = [
                            item.strip() for item in value.replace("，", ",").split(",") if item.strip()
                        ]
        return Skill(name=name, description=description, triggers=triggers, body=body.strip())

    def manifest(self) -> str:
        """生成适合放入系统提示词的精简技能清单。"""
        return "\n".join("- {}: {}".format(item.name, item.description) for item in self.items if item.name)

    def match(self, text: str) -> Optional[Skill]:
        """返回第一个命中触发词的技能；未命中时返回 None。"""
        lowered = (text or "").lower()
        for item in self.items:
            if any(trigger.lower() in lowered for trigger in item.triggers):
                return item
        return None
