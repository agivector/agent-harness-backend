"""作者：AGI|林溪；时间：2026-12-20；描述：评测报告快照的保存和查询。"""

import json

from .database import timestamp


class Reports:
    """已完成的批次独立于会话及当前模型档案。"""

    def __init__(self, database):
        """共享版本化 SQLite 数据库。"""
        self.db = database

    def save(self, report):
        """完整批次一次提交，返回可重复读取的编号。"""
        with self.db.connect() as db:
            row = db.execute(
                "INSERT INTO evaluation_batch(case_count,model_count,report_json,create_time) VALUES(?,?,?,?)",
                (
                    len(report["cases"]),
                    len(report["results"]),
                    json.dumps(report, ensure_ascii=False),
                    timestamp(),
                ),
            )
            return str(row.lastrowid)

    def recent(self):
        """只查摘要，避免列表加载多份模型回答。"""
        with self.db.connect() as db:
            return [
                dict(row)
                for row in db.execute("""SELECT CAST(id AS TEXT) id, case_count cases,
                model_count models, create_time created FROM evaluation_batch ORDER BY id DESC LIMIT 30""")
            ]

    def get(self, key):
        """离线读取已经提交的评分和原始样本。"""
        with self.db.connect() as db:
            row = db.execute("SELECT report_json FROM evaluation_batch WHERE id=?", (key,)).fetchone()
            return dict(json.loads(row[0]), id=str(key)) if row else None
