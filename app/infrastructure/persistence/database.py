"""作者：AGI|林溪；时间：2026-12-14；描述：SQLite 事务、初始化和配置存取。"""

import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..mcp.profiles import McpProfile

MIGRATIONS = ("001_init.sql", "002_session_pin.sql", "003_execution.sql", "004_evaluations.sql")


def timestamp():
    """使用固定东八区，避免容器时区影响存储。"""
    zone = timezone(timedelta(hours=8))
    value = datetime.now(zone)
    return value.strftime("%Y-%m-%d %H:%M:%S")


class Database:
    """每次操作独立连接，事务内不等待网络请求。"""

    def __init__(self, directory: Path):
        """首次启动创建空库，失败时回滚建表事务。"""
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / "agent-harness.db"
        self.path.touch(mode=0o600, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if not 0 <= version <= len(MIGRATIONS):
                raise ValueError("数据库版本不兼容")
            if version < len(MIGRATIONS):
                root = Path(__file__).with_name("migrations")
                scripts = [(root / name).read_text(encoding="utf-8") for name in MIGRATIONS[version:]]
                db.executescript("BEGIN IMMEDIATE;\n" + "\n".join(scripts))

    @contextmanager
    def connect(self):
        """开启外键检查，异常时回滚并释放连接。"""
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            yield db

    def read_models(self):
        """恢复当前配置和完整档案。"""
        current, active, profiles = {}, "", []
        with self.connect() as db:
            for row in db.execute("SELECT * FROM model_profile ORDER BY id"):
                config = {k: row[k] for k in ("base_url", "model", "endpoint", "reasoning_effort")}
                config["api_key"] = row["api_key"]
                if row["is_current"]:
                    current = config
                else:
                    profiles.append(dict(config, id=str(row["id"]), name=row["name"]))
                    if row["is_default"]:
                        active = str(row["id"])
        return current, active, profiles

    def write_models(self, db, current, active, profiles):
        """当前配置固定使用零号行，已保存档案使用正整数主键。"""
        ids = {int(p["id"]) for p in profiles}
        if any(i <= 0 for i in ids):
            raise ValueError("模型档案编号无效")
        db.execute("UPDATE model_profile SET is_default=0 WHERE is_default=1")
        for row in db.execute("SELECT id FROM model_profile WHERE is_current=0").fetchall():
            if row[0] not in ids:
                db.execute("DELETE FROM model_profile WHERE id=?", (row[0],))
        now = timestamp()
        for p in profiles + [dict(current, id="0")]:
            db.execute(
                """INSERT INTO model_profile(id,name,base_url,endpoint,model,reasoning_effort,
                api_key,is_default,is_current,create_time,update_time) VALUES(?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET name=excluded.name,base_url=excluded.base_url,
                endpoint=excluded.endpoint,model=excluded.model,reasoning_effort=excluded.reasoning_effort,
                api_key=excluded.api_key,is_default=excluded.is_default,update_time=excluded.update_time""",
                (
                    int(p["id"]),
                    p.get("name", ""),
                    p["base_url"],
                    p["endpoint"],
                    p["model"],
                    p["reasoning_effort"],
                    p["api_key"],
                    active == p["id"],
                    p["id"] == "0",
                    now,
                    now,
                ),
            )

    def sync_servers(self, db, profiles, source):
        """按来源同步插件，删除配置时级联清理选择关系。"""
        now = timestamp()
        for row in db.execute("SELECT server_code FROM mcp_server WHERE source_type=?", (source,)).fetchall():
            if row[0] not in profiles:
                db.execute("DELETE FROM mcp_server WHERE source_type=? AND server_code=?", (source, row[0]))
        for name, profile in profiles.items():
            payload = json.dumps(asdict(profile), ensure_ascii=False)
            db.execute(
                """INSERT INTO mcp_server(server_code,name,transport_type,source_type,config_json,
                create_time,update_time) VALUES(?,?,?,?,?,?,?) ON CONFLICT(server_code,source_type)
                DO UPDATE SET name=excluded.name,transport_type=excluded.transport_type,
                config_json=excluded.config_json,update_time=excluded.update_time""",
                (name, profile.label, bool(profile.url), source, payload, now, now),
            )

    def servers(self, operator, defaults):
        """同步只读部署配置，恢复网页维护的服务。"""
        with self.connect() as db:
            managed = {
                r[0]: McpProfile(**json.loads(r[1]))
                for r in db.execute("SELECT server_code,config_json FROM mcp_server WHERE source_type=1")
            }
            self.sync_servers(db, operator, 0)
            self.sync_servers(db, defaults, 2)
            return managed

    def save_servers(self, managed):
        """仅更新网页可管理的服务。"""
        with self.connect() as db:
            self.sync_servers(db, managed, 1)
