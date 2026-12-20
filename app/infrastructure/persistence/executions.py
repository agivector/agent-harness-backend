"""作者：AGI|林溪；时间：2026-12-20；描述：按执行编号读取轨迹，在安全边界持久化继续执行所需的数据。"""

import json

from .database import Database, timestamp


class ExecutionStore:
    """写入运行状态和唯一可用的检查点，查询时不暴露完整恢复载荷。"""

    def __init__(self, database: Database):
        """与会话仓储共用数据库，连接只在事务中持有。"""
        self.db = database

    def runs(self, run_id=None, before=None):
        """按主键倒序查询，主键以字符串返回浏览器。"""
        sql = """SELECT CAST(r.id AS TEXT) id, CAST(r.session_id AS TEXT) sessionId,
                 r.model, r.status, r.background, r.usage_tokens usageTokens, r.duration_ms durationMs,
                 r.start_time startTime, r.finish_time finishTime, r.error_message error,
                 substr(r.input_text,1,120) input, c.next_action nextAction,
                 r.id=(SELECT max(id) FROM agent_run WHERE session_id=r.session_id) latest
                 FROM agent_run r LEFT JOIN agent_checkpoint c ON c.run_id=r.id"""
        with self.db.connect() as db:
            if run_id is None:
                where = " WHERE r.id < ?" if before else ""
                return [
                    dict(row)
                    for row in db.execute(
                        sql + where + " ORDER BY r.id DESC LIMIT 31", (before,) if before else ()
                    )
                ]
            row = db.execute(sql + " WHERE r.id=?", (run_id,)).fetchone()
            if not row:
                return None
            data = dict(row)
            extra = db.execute(
                "SELECT input_text,answer,trace_json FROM agent_run WHERE id=?", (run_id,)
            ).fetchone()
            steps = [
                dict(json.loads(item[0]), time=item[1])
                for item in db.execute(
                    "SELECT event_json, create_time FROM agent_step WHERE run_id=? ORDER BY id", (run_id,)
                )
            ]
            data.update(input=extra[0], answer=extra[1], steps=steps or json.loads(extra[2] or "[]"))
            if extra[0] is None:
                for message in db.execute("SELECT role,content FROM agent_message WHERE run_id=?", (run_id,)):
                    data["input" if message[0] == 1 else "answer"] = message[1]
            return data

    def save_point(self, run_id, payload, action, pause):
        """先持久化再暂停，崩溃后仍可定位到已经完成的最后一步。"""
        with self.db.connect() as db:
            db.execute(
                "INSERT OR REPLACE INTO agent_checkpoint VALUES(?,?,?,?)",
                (run_id, json.dumps(payload, ensure_ascii=False), action, timestamp()),
            )
            if pause:
                db.execute(
                    "UPDATE agent_run SET status=0,usage_tokens=?,duration_ms=? WHERE id=?",
                    (payload["tokens"], payload["duration"], run_id),
                )

    def invalidate(self, run_id):
        """在实际调用工具前撤销恢复点，进程异常时不能重复执行结果未知的工具。"""
        with self.db.connect() as db:
            db.execute("DELETE FROM agent_checkpoint WHERE run_id=?", (run_id,))

    def cancel_paused(self, run_id):
        """明确取消单步任务时一并清除其检查点。"""
        with self.db.connect() as db:
            changed = db.execute(
                "UPDATE agent_run SET status=4,finish_time=? WHERE id=? AND background=1 AND status=0",
                (timestamp(), run_id),
            )
            if changed.rowcount:
                db.execute("DELETE FROM agent_checkpoint WHERE run_id=?", (run_id,))
                return True
            return False

    def claim(self, run_id, identity):
        """仅最近一次未完成的执行可继续，防止重复点击或覆盖较新消息。"""
        with self.db.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT payload_json FROM agent_checkpoint WHERE run_id=?", (run_id,)).fetchone()
            saved = json.loads(row[0]) if row else None
            if not saved or saved.get("identity") != identity:
                return None
            updated = db.execute(
                """UPDATE agent_run SET status=1,finish_time=NULL,error_message=NULL
                WHERE id=? AND status IN (0,3,4,5) AND background=1
                AND id=(SELECT max(n.id) FROM agent_run n WHERE n.session_id=agent_run.session_id)
                AND EXISTS(SELECT 1 FROM agent_checkpoint WHERE run_id=?)""",
                (run_id, run_id),
            )
            return saved if updated.rowcount else None
