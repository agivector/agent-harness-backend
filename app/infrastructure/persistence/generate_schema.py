"""作者：AGI|林溪；时间：2026-12-20；描述：从应用迁移链生成带注释的 SQLite 全量建库脚本。"""

import argparse
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from .database import MIGRATIONS

SCHEMA = Path(__file__).with_name("schema.sql")


def catalog(db):
    """比较版本及所有 SQL 对象，忽略排版和行注释，保留字符串、约束和索引条件。"""
    objects = {}
    for kind, name, sql in db.execute("SELECT type,name,sql FROM sqlite_master WHERE sql IS NOT NULL"):
        tokens = re.findall(r"""'(?:(?:'')|[^'])*'|"(?:(?:"")|[^"])*"|--[^\n]*|\w+|[^\s]""", sql)
        objects[kind, name] = tuple(token for token in tokens if not token.startswith("--"))
    return db.execute("PRAGMA user_version").fetchone()[0], objects


def generate():
    """按项目 DDL 格式折叠新增列。遇到尚未支持的迁移语法时停止生成。"""
    root = SCHEMA.with_name("migrations")
    if sorted(root.glob("*.sql")) != [root / name for name in MIGRATIONS]:
        raise ValueError("迁移目录与 MIGRATIONS 的文件或顺序不一致。")
    scripts = [(root / name).read_text(encoding="utf-8") for name in MIGRATIONS]
    statements = []
    tables = {}
    for script in scripts:
        comments = []
        lines = iter(script.splitlines())
        for line in lines:
            if not line.strip():
                continue
            if line.startswith("--"):
                comments.append(line)
                continue
            if match := re.match(r"CREATE TABLE (\w+) \(", line):
                table = [*comments, line]
                for column in lines:
                    if column.strip() == ");":
                        break
                    table.append(column)
                tables[match[1]] = table
                statements.append(table)
            elif match := re.fullmatch(r"ALTER TABLE (\w+) ADD COLUMN (.+);(.*)", line):
                table = tables[match[1]]
                previous, marker, note = table[-1].partition("--")
                table[-1] = previous.rstrip() + "," + ("  --" + note if marker else "")
                table.append("    " + match[2] + (match[3] or ""))
            elif re.match(r"CREATE (UNIQUE )?INDEX ", line):
                statements.append([*comments, line])
            elif not re.match(r"PRAGMA user_version\s*=", line):
                raise ValueError(f"请先为此迁移补充快照生成规则：{line}")
            comments = []

    for table in tables.values():
        table.append(");")
    # 初始脚本的首行标记 v1，快照只标记最终版本。
    if statements[0][0].startswith("-- Agent Harness SQLite v"):
        statements[0].pop(0)
    header = (
        f"-- Agent Harness SQLite v{len(MIGRATIONS)} 全量结构，仅供空库初始化。\n"
        "-- 由 python -m app.infrastructure.persistence.generate_schema 生成，请勿手工修改。\n"
        "PRAGMA foreign_keys=ON;\nBEGIN IMMEDIATE;"
    )
    body = "\n\n".join("\n".join(statement) for statement in statements)
    sql = (
        f"{header}\n\n{body}\n\nPRAGMA user_version={len(MIGRATIONS)};  -- 与应用迁移版本保持一致\nCOMMIT;\n"
    )

    with closing(sqlite3.connect(":memory:")) as migrated, closing(sqlite3.connect(":memory:")) as snapshot:
        migrated.executescript("PRAGMA foreign_keys=ON;\n" + "\n".join(scripts))
        snapshot.executescript(sql)
        if catalog(migrated) != catalog(snapshot):
            raise ValueError("全量结构与迁移结果不一致，未更新文件。")
    return sql


def main():
    """生成快照或在持续集成中只读检查文件是否同步。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="只校验，不写入")
    args = parser.parse_args()
    sql = generate()
    if args.check:
        if not SCHEMA.exists() or SCHEMA.read_text(encoding="utf-8") != sql:
            raise SystemExit("schema.sql 缺失或已过期，请重新生成。")
    else:
        SCHEMA.write_text(sql, encoding="utf-8")
    print(f"{SCHEMA.name} v{len(MIGRATIONS)} 与迁移链一致。")


if __name__ == "__main__":
    main()
