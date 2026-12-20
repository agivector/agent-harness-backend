"""作者：AGI|林溪；时间：2026-12-14；描述：按会话增量保存消息、运行记录和上下文。"""

import json

from ...domain.repositories import HISTORY_WINDOW
from .database import Database, timestamp

ROLES = ("system", "user", "assistant", "tool")


def encode(value):
    """保留可直接阅读的中文。"""
    return json.dumps(value, ensure_ascii=False)


class SqliteSessionRepository:
    """使用短事务保存单次业务操作。"""

    def __init__(self, database: Database):
        """单进程启动时标记上次未完成的执行。"""
        self.database = database
        with database.connect() as db:
            db.execute(
                "UPDATE agent_run SET status=5,finish_time=? WHERE status=1 OR (status=0 AND id NOT IN (SELECT run_id FROM agent_checkpoint))",
                (timestamp(),),
            )
            db.execute(
                "UPDATE agent_tool_call SET status=6,finish_time=? WHERE status IN (0,1)", (timestamp(),)
            )

    def list_sessions(self, limit=-1, offset=0, query="", sid=None):
        """按置顶、编号倒序分页。搜索按字面匹配，空查询直接走排序索引。"""
        clauses, params = [], []
        if query:
            clauses.append("instr(lower(s.title),lower(?)) > 0")
            params.append(query)
        if sid is not None:
            clauses.append("s.id=? AND CAST(s.id AS TEXT)=?")
            params.extend((sid, sid))
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self.database.connect() as db:
            rows = db.execute(
                """
                SELECT CAST(s.id AS TEXT) id,title,create_time createTime,update_time updateTime,pinned,
                (SELECT count(*) FROM agent_message WHERE session_id=s.id) historySize
                FROM agent_session s"""
                + where
                + """
                ORDER BY s.pinned DESC,s.id DESC LIMIT ? OFFSET ?""",
                (*params, limit, offset),
            )
            return [dict(row, pinned=bool(row["pinned"])) for row in rows]

    def latest_id(self):
        """置顶只影响导航顺序，不能改变缺省聊天的目标会话。"""
        with self.database.connect() as db:
            return str(db.execute("SELECT max(id) FROM agent_session").fetchone()[0])

    def pin(self, sid, pinned):
        """置顶不改变对话内容或最后交互时间。"""
        with self.database.connect() as db:
            return bool(
                db.execute(
                    "UPDATE agent_session SET pinned=? WHERE id=? AND CAST(id AS TEXT)=?", (pinned, sid, sid)
                ).rowcount
            )

    @staticmethod
    def _messages(db, sid, limit, before=None):
        """利用会话和序号的唯一索引逆向定位，返回按时间正序排列的有限窗口。"""
        sql = "SELECT * FROM agent_message WHERE session_id=?"
        params = [sid]
        if before is not None:
            sql += " AND seq < ?"
            params.append(before)
        rows = db.execute(sql + " ORDER BY seq DESC LIMIT ?", (*params, limit)).fetchall()
        return [
            dict(
                seq=m["seq"],
                role=ROLES[m["role"]],
                content=m["content"],
                model=m["model"],
                duration_ms=m["duration_ms"],
                usage_tokens=m["usage_tokens"],
                trace=json.loads(m["trace_json"] or "null"),
                tool_call_id=m["tool_call_id"],
                tool_calls=json.loads(m["tool_calls_json"] or "[]"),
            )
            for m in reversed(rows)
        ]

    def history_page(self, sid, limit, before):
        """读取已提交的历史，不创建运行环境，额外一条用于判断是否还有上一页。"""
        with self.database.connect() as db:
            db.execute("BEGIN")
            row = db.execute("SELECT id FROM agent_session WHERE id=?", (sid,)).fetchone()
            if not row or str(row[0]) != sid:
                return None
            items = self._messages(db, sid, limit + 1, before)
            return items[-limit:], items[1]["seq"] if len(items) > limit else None

    def artifact_traces(self, sid, artifact_id):
        """在完整历史中筛选候选轨迹，避免旧版本预览依赖内存窗口。"""
        with self.database.connect() as db:
            for row in db.execute(
                """SELECT trace_json FROM agent_message WHERE session_id=?
                    AND instr(trace_json,?)>0 ORDER BY seq DESC""",
                (sid, encode(artifact_id)),
            ):
                yield json.loads(row[0])

    def create(self, clear=False):
        """清空时在同一事务生成替代会话。"""
        with self.database.connect() as db:
            if clear:
                db.execute("DELETE FROM agent_session")
            now = timestamp()
            return str(
                db.execute(
                    "INSERT INTO agent_session(title,create_time,update_time) VALUES('新对话',?,?)",
                    (now, now),
                ).lastrowid
            )

    def delete(self, sid):
        """级联删除会话，删除最后一条时原子创建空会话。"""
        with self.database.connect() as db:
            deleted = db.execute("DELETE FROM agent_session WHERE id=?", (sid,)).rowcount
            if not db.execute("SELECT 1 FROM agent_session LIMIT 1").fetchone():
                now = timestamp()
                db.execute(
                    "INSERT INTO agent_session(title,create_time,update_time) VALUES('新对话',?,?)",
                    (now, now),
                )
            return bool(deleted)

    def rename(self, sid, title):
        """重命名仅修改会话表。"""
        with self.database.connect() as db:
            now = timestamp()
            db.execute(
                "UPDATE agent_session SET title=?,is_manual_title=1,update_time=? WHERE id=?",
                (title, now, sid),
            )
            return now

    def reset(self, sid):
        """保留会话及插件关系，删除该会话的执行数据。"""
        with self.database.connect() as db:
            for table in ("agent_message", "agent_run", "agent_context", "agent_todo", "agent_memory"):
                db.execute(f"DELETE FROM {table} WHERE session_id=?", (sid,))
            now = timestamp()
            db.execute("UPDATE agent_session SET update_time=? WHERE id=?", (now, sid))
            return now

    def load(self, sid):
        """按需加载单个会话，消息与运行上下文分别还原。"""
        with self.database.connect() as db:
            row = db.execute("SELECT * FROM agent_session WHERE id=?", (sid,)).fetchone()
            if row is None or str(row["id"]) != sid:
                return None
            history = self._messages(db, sid, HISTORY_WINDOW)
            state = {
                "history": history,
                "historyOffset": history[0]["seq"] if history else 0,
                "memory": {
                    r[0]: json.loads(r[1])
                    for r in db.execute(
                        "SELECT memory_key,memory_value FROM agent_memory WHERE session_id=? ORDER BY id",
                        (sid,),
                    )
                },
                "todos": [
                    {"text": r[0], "done": bool(r[1])}
                    for r in db.execute(
                        "SELECT content,status FROM agent_todo WHERE session_id=? ORDER BY sort_no", (sid,)
                    )
                ],
            }
            context = db.execute("SELECT * FROM agent_context WHERE session_id=?", (sid,)).fetchone()
            if context:
                state.update(
                    contextHistory=json.loads(context["history_json"]),
                    context=json.loads(context["context_json"]),
                    ctxTimeline=json.loads(context["timeline_json"]),
                    lastCompact=json.loads(context["compact_json"]),
                    trace=json.loads(context["trace_json"]),
                )
            return dict(row), state

    def plugins(self, sid):
        """插件编码用于 MCP 协议，关系表仅保存整数。"""
        with self.database.connect() as db:
            return [
                r[0]
                for r in db.execute(
                    """SELECT m.server_code FROM session_plugin p
                JOIN mcp_server m ON p.plugin_id=m.id WHERE p.session_id=? ORDER BY p.id""",
                    (sid,),
                )
            ]

    def set_plugins(self, sid, codes):
        """整体替换当前会话的插件选择。"""
        with self.database.connect() as db:
            db.execute("DELETE FROM session_plugin WHERE session_id=?", (sid,))
            for code in dict.fromkeys(codes):
                row = db.execute(
                    "SELECT id FROM mcp_server WHERE server_code=? ORDER BY source_type LIMIT 1", (code,)
                ).fetchone()
                if not row:
                    raise ValueError("插件不存在")
                db.execute(
                    "INSERT INTO session_plugin(session_id,plugin_id,create_time) VALUES(?,?,?)",
                    (sid, row[0], timestamp()),
                )

    def start_run(self, sid, model, message=None, background=False):
        """在调用模型前独立提交运行中状态。"""
        with self.database.connect() as db:
            return db.execute(
                """INSERT INTO agent_run(session_id,model_profile_id,model,status,start_time,input_text,background)
                VALUES(?,(SELECT id FROM model_profile WHERE is_default=1),?,1,?,?,?)""",
                (sid, model, timestamp(), message, background),
            ).lastrowid

    def fail_run(self, run_id, cancelled, error):
        """记录失败或取消，不落库原始异常中的敏感信息。"""
        with self.database.connect() as db:
            db.execute(
                "UPDATE agent_run SET status=?,finish_time=?,error_message=? WHERE id=?",
                (4 if cancelled else 3, timestamp(), error, run_id),
            )
            db.execute(
                "UPDATE agent_tool_call SET status=?,finish_time=? WHERE run_id=? AND status=1",
                (5 if cancelled else 3, timestamp(), run_id),
            )

    def record_step(self, run_id, event):
        """保留有序事件，工具还需保存可查询的调用状态。"""
        with self.database.connect() as db:
            db.execute(
                "INSERT INTO agent_step(run_id,event_json,create_time) VALUES(?,?,?)",
                (run_id, encode(event), timestamp()),
            )
        if event["kind"] in ("tool_plan", "tool_result"):
            self.tool_event(run_id, event)

    def tool_event(self, run_id, event):
        """分别记录工具计划与实际执行结果，包括中途取消的调用。"""
        data = event["data"]
        with self.database.connect() as db:
            if event["kind"] == "tool_plan":
                db.execute(
                    """INSERT INTO agent_tool_call(run_id,call_id,tool_name,arguments_json,status,start_time)
                    VALUES(?,?,?,?,1,?)""",
                    (run_id, data["toolId"], data["tool"], encode(data["args"]), timestamp()),
                )
            else:
                db.execute(
                    """UPDATE agent_tool_call SET result=?,status=?,finish_time=? WHERE run_id=?
                    AND call_id=? AND status=1""",
                    (data["observation"], data["status"], timestamp(), run_id, data["toolId"]),
                )

    def finish_run(self, sid, run_id, title, start, state, duration, tokens):
        """本轮消息、运行结果及会话状态一起提交。"""
        now = timestamp()
        with self.database.connect() as db:
            db.execute("DELETE FROM agent_checkpoint WHERE run_id=?", (run_id,))
            db.execute("UPDATE agent_session SET title=?, update_time=? WHERE id=?", (title, now, sid))
            db.execute(
                """UPDATE agent_run SET status=2,finish_time=?,duration_ms=?,usage_tokens=?,trace_json=?,answer=?
                WHERE id=?""",
                (now, duration, tokens, encode(state["trace"]), state.get("answer"), run_id),
            )
            for seq, msg in enumerate(state["history"], start):
                db.execute(
                    """INSERT INTO agent_message(session_id,run_id,seq,role,content,model,duration_ms,
                    usage_tokens,tool_calls_json,tool_call_id,trace_json,create_time) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        sid,
                        run_id,
                        seq,
                        ROLES.index(msg["role"]),
                        msg["content"],
                        msg["model"],
                        msg["duration_ms"],
                        msg["usage_tokens"],
                        encode(msg["tool_calls"]),
                        msg["tool_call_id"],
                        encode(msg["trace"]),
                        now,
                    ),
                )
            db.execute(
                """INSERT OR REPLACE INTO agent_context(session_id,history_json,context_json,timeline_json,
                compact_json,trace_json,update_time) VALUES(?,?,?,?,?,?,?)""",
                (
                    sid,
                    encode(state["contextHistory"]),
                    encode(state["context"]),
                    encode(state["ctxTimeline"]),
                    encode(state["lastCompact"]),
                    encode(state["trace"]),
                    now,
                ),
            )
            for row in db.execute(
                "SELECT memory_key FROM agent_memory WHERE session_id=?", (sid,)
            ).fetchall():
                if row[0] not in state["memory"]:
                    db.execute("DELETE FROM agent_memory WHERE session_id=? AND memory_key=?", (sid, row[0]))
            for key, value in state["memory"].items():
                db.execute(
                    """INSERT INTO agent_memory(session_id,memory_key,memory_value,create_time,update_time)
                    VALUES(?,?,?,?,?) ON CONFLICT(session_id,memory_key) DO UPDATE SET
                    memory_value=excluded.memory_value,update_time=excluded.update_time
                    WHERE memory_value<>excluded.memory_value""",
                    (sid, key, encode(value), now, now),
                )
            db.execute("DELETE FROM agent_todo WHERE session_id=? AND sort_no>=?", (sid, len(state["todos"])))
            for index, item in enumerate(state["todos"]):
                db.execute(
                    """INSERT INTO agent_todo(session_id,sort_no,content,status,create_time,update_time,finish_time)
                    VALUES(?,?,?,?,?,?,?) ON CONFLICT(session_id,sort_no) DO UPDATE SET content=excluded.content,
                    status=excluded.status,update_time=excluded.update_time,finish_time=excluded.finish_time
                    WHERE content<>excluded.content OR status<>excluded.status""",
                    (sid, index, item["text"], item["done"], now, now, now if item["done"] else None),
                )
        return now
