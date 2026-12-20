"""作者：AGI|林溪；时间：2026-12-14；描述：会话仓储端口。"""

from typing import Protocol


HISTORY_WINDOW = 40


class SessionRepository(Protocol):
    """按会话和执行回合划分读写操作。"""

    def list_sessions(self, limit=-1, offset=0, query="", sid=None):
        """按置顶及创建顺序查询会话，可精确指定编号。"""
        ...

    def latest_id(self):
        """省略编号时仍使用最近创建的会话。"""
        ...

    def pin(self, sid, pinned):
        """持久化置顶标记。"""
        ...

    def history_page(self, sid, limit, before):
        """返回指定序号之前的消息及下一页游标。"""
        ...

    def artifact_traces(self, sid, artifact_id):
        """逐条读取可能包含指定版本的工具轨迹。"""
        ...

    def create(self, clear=False):
        """清空时在同一事务生成替代会话。"""
        ...

    def delete(self, sid):
        """级联删除会话，删除最后一条时原子创建空会话。"""
        ...

    def rename(self, sid, title):
        """重命名仅修改会话表。"""
        ...

    def reset(self, sid):
        """保留会话及插件关系，删除该会话的执行数据。"""
        ...

    def load(self, sid):
        """按需加载单个会话，消息与运行上下文分别还原。"""
        ...

    def plugins(self, sid):
        """插件编码用于 MCP 协议，关系表仅保存整数。"""
        ...

    def set_plugins(self, sid, codes):
        """整体替换当前会话的插件选择。"""
        ...

    def start_run(self, sid, model, message=None, background=False):
        """在调用模型前独立提交运行中状态。"""
        ...

    def fail_run(self, run_id, cancelled, error):
        """记录失败或取消，不落库原始异常中的敏感信息。"""
        ...

    def record_step(self, run_id, event):
        """按写入顺序持久化执行事件。"""
        ...

    def tool_event(self, run_id, event):
        """分别记录工具计划与实际执行结果，包括中途取消的调用。"""
        ...

    def finish_run(self, sid, run_id, title, start, state, duration, tokens):
        """本轮消息、运行结果及会话状态一起提交。"""
        ...
