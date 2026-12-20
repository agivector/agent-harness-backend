-- 已有会话默认不置顶，保留创建顺序与所有业务数据。
ALTER TABLE agent_session ADD COLUMN pinned TINYINT NOT NULL DEFAULT 0 CHECK (pinned IN (0,1));  -- pinned 为 1 时置顶，0 为普通会话
CREATE INDEX session_pinned_id ON agent_session(pinned DESC, id DESC);  -- 置顶优先，同组按创建编号倒序翻页
PRAGMA user_version=2;  -- 本次迁移成功后登记结构版本
