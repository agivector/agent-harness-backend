"""作者：AGI|林溪；时间：2026-12-20；描述：完整建库脚本与应用迁移链的一致性回归。"""

import sqlite3
from contextlib import closing

from app.infrastructure.persistence.database import Database
from app.infrastructure.persistence.generate_schema import SCHEMA, catalog, generate


def test_snapshot_is_current():
    sql = SCHEMA.read_text(encoding="utf-8")
    assert sql == generate(), "请运行 python -m app.infrastructure.persistence.generate_schema"
    assert "ALTER TABLE" not in sql.upper()
    assert "置顶" in sql and "本轮原始输入" in sql and "按回合读取已提交消息" in sql


def test_empty_database_matches_application_migrations(tmp_path):
    directory = tmp_path / "standalone"
    directory.mkdir()
    migrated = Database(tmp_path / "migrated")
    with closing(sqlite3.connect(directory / "agent-harness.db")) as fresh, migrated.connect() as upgraded:
        fresh.executescript(SCHEMA.read_text(encoding="utf-8"))
        assert not fresh.in_transaction
        assert fresh.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert fresh.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not fresh.execute("PRAGMA foreign_key_check").fetchall()
        assert catalog(fresh) == catalog(upgraded)
        for (name,) in fresh.execute("SELECT name FROM sqlite_master WHERE type='table'"):
            for pragma in ("table_xinfo", "foreign_key_list", "index_list"):
                query = f'PRAGMA {pragma}("{name}")'
                assert fresh.execute(query).fetchall() == [tuple(row) for row in upgraded.execute(query)]

    # 应用重开已建好的库时，不能重复创建表或重新执行增量迁移。
    with Database(directory).connect() as reopened:
        assert reopened.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_check_detects_stale_snapshot_without_writing(tmp_path, monkeypatch):
    import pytest
    from app.infrastructure.persistence import generate_schema

    root = tmp_path / "migrations"
    root.mkdir()
    for source in SCHEMA.with_name("migrations").glob("*.sql"):
        (root / source.name).write_bytes(source.read_bytes())
    target = tmp_path / "schema.sql"
    target.write_text("-- 过期快照", encoding="utf-8")
    monkeypatch.setattr(generate_schema, "SCHEMA", target)
    monkeypatch.setattr("sys.argv", ["generate_schema", "--check"])
    with pytest.raises(SystemExit, match="已过期"):
        generate_schema.main()
    assert target.read_text(encoding="utf-8") == "-- 过期快照"
    (root / "999_missing.sql").write_text("PRAGMA user_version=999;", encoding="utf-8")
    with pytest.raises(ValueError, match="MIGRATIONS"):
        generate_schema.generate()
