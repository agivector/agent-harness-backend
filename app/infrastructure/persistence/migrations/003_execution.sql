-- 后台任务复用执行回合。普通聊天也保留输入和有序步骤，旧记录允许为空。
ALTER TABLE agent_run ADD COLUMN input_text TEXT;  -- 本轮原始输入，含用户数据
ALTER TABLE agent_run ADD COLUMN background TINYINT NOT NULL DEFAULT 0 CHECK(background IN (0,1));  -- 1 表示后台任务
ALTER TABLE agent_run ADD COLUMN answer TEXT;  -- 终态回答，包含未写入聊天历史的守卫提示
CREATE TABLE agent_step ( -- 按写入顺序回放执行事件，禁止用截断轨迹恢复模型输入
    id INTEGER PRIMARY KEY, -- 单库事件序号
    run_id INTEGER NOT NULL REFERENCES agent_run(id) ON DELETE CASCADE, -- 所属回合
    event_json TEXT NOT NULL, -- 类型、标题、详情和工具结果等 JSON
    create_time DATETIME NOT NULL -- 事件写入时间，北京时间
);
CREATE INDEX step_run ON agent_step(run_id,id); -- 回合内按序读取
CREATE TABLE agent_checkpoint ( -- 每个后台回合仅保留最近一个可恢复边界
    run_id INTEGER PRIMARY KEY REFERENCES agent_run(id) ON DELETE CASCADE, -- 关联执行编号
    payload_json TEXT NOT NULL, -- 完整模型消息、待执行调用、用量、记忆及待办，不含客户端和审批授权
    next_action TEXT NOT NULL, -- 下一次模型调用或待执行工具名称
    update_time DATETIME NOT NULL -- 边界提交时间
);
PRAGMA user_version=3; -- 执行记录版本
