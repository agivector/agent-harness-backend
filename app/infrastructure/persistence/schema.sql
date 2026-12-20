-- Agent Harness SQLite v4 全量结构，仅供空库初始化。
-- 由 python -m app.infrastructure.persistence.generate_schema 生成，请勿手工修改。
PRAGMA foreign_keys=ON;
BEGIN IMMEDIATE;

-- INTEGER PRIMARY KEY 为 SQLite 64 位整数主键。时间统一北京时间 YYYY-MM-DD HH:MM:SS。
-- 会话目录。删除会话时级联清理所属运行、消息及状态，磁盘文件另行保留。
CREATE TABLE agent_session (
    id INTEGER PRIMARY KEY AUTOINCREMENT,  -- 本表主键
    title TEXT NOT NULL,  -- 会话显示名称
    is_manual_title TINYINT NOT NULL DEFAULT 0 CHECK (is_manual_title IN (0,1)),  -- 1 表示用户命名，0 允许首轮自动生成
    create_time DATETIME NOT NULL,  -- 创建时间
    update_time DATETIME NOT NULL,  -- 最后更新时间
    pinned TINYINT NOT NULL DEFAULT 0 CHECK (pinned IN (0,1))  -- pinned 为 1 时置顶，0 为普通会话
);

-- 模型连接档案。零号行保存当前连接，正整数行保存用户命名的档案。
CREATE TABLE model_profile (
    id INTEGER PRIMARY KEY AUTOINCREMENT,  -- 本表主键
    name TEXT NOT NULL,  -- 界面显示名称
    base_url TEXT NOT NULL,  -- 模型服务基础地址
    endpoint TEXT NOT NULL,  -- 推理请求路径
    model TEXT NOT NULL,  -- 实际模型标识
    reasoning_effort TEXT NOT NULL,  -- 推理强度，空串使用服务默认值
    api_key TEXT NOT NULL,  -- 模型访问密钥，敏感明文
    is_default TINYINT NOT NULL CHECK (is_default IN (0,1)),  -- 1 表示当前选中的命名档案，0 表示未选中
    is_current TINYINT NOT NULL CHECK (is_current IN (0,1)), -- 当前配置可独立于档案修改
    create_time DATETIME NOT NULL,  -- 创建时间
    update_time DATETIME NOT NULL  -- 最后更新时间
);

CREATE UNIQUE INDEX one_current ON model_profile(is_current) WHERE is_current=1;  -- 限制当前连接快照最多一条

CREATE UNIQUE INDEX one_default ON model_profile(is_default) WHERE is_default=1;  -- 限制默认档案最多一条

-- 一次对话执行。运行记录先于模型调用写入，失败仍保留状态。
CREATE TABLE agent_run (
    id INTEGER PRIMARY KEY,  -- 本表主键
    session_id BIGINT NOT NULL REFERENCES agent_session(id) ON DELETE CASCADE,  -- 所属会话，随会话删除
    model_profile_id BIGINT REFERENCES model_profile(id) ON DELETE SET NULL,  -- 执行时关联的档案，档案删除后置空
    model TEXT NOT NULL,  -- 实际模型标识
    status TINYINT NOT NULL CHECK (status IN (0,1,2,3,4,5)), -- 0等待或单步暂停 1执行 2成功 3失败 4取消 5中断
    usage_tokens BIGINT,  -- 已知总用量，缺失时为空，Mock 为模拟值
    duration_ms BIGINT,  -- 执行耗时，单位毫秒
    trace_json TEXT,  -- 可回放的执行轨迹 JSON，工具文本可能被截断
    error_message TEXT,  -- 失败或中断的简要原因
    start_time DATETIME NOT NULL,  -- 开始时间
    finish_time DATETIME,  -- 结束时间，未完成时为空
    input_text TEXT,  -- 本轮原始输入，含用户数据
    background TINYINT NOT NULL DEFAULT 0 CHECK(background IN (0,1)),  -- 1 表示后台任务
    answer TEXT  -- 终态回答，包含未写入聊天历史的守卫提示
);

CREATE INDEX run_session ON agent_run(session_id,id);  -- 按会话和回合编号检索执行历史

-- 已提交的聊天记录。与供模型使用的压缩上下文分开保存。
CREATE TABLE agent_message (
    id INTEGER PRIMARY KEY,  -- 本表主键
    session_id BIGINT NOT NULL REFERENCES agent_session(id) ON DELETE CASCADE,  -- 所属会话，随会话删除
    run_id BIGINT REFERENCES agent_run(id) ON DELETE CASCADE,  -- 所属执行回合，随回合删除
    seq INTEGER NOT NULL,  -- 会话内从零开始的消息序号，用于历史游标
    role TINYINT NOT NULL CHECK (role IN (0,1,2,3)), -- 0系统 1用户 2助手 3工具
    content TEXT NOT NULL,  -- 正文
    model TEXT,  -- 实际模型标识
    duration_ms BIGINT,  -- 执行耗时，单位毫秒
    usage_tokens BIGINT,  -- 已知总用量，缺失时为空，Mock 为模拟值
    tool_calls_json TEXT,  -- 模型请求的工具调用列表 JSON
    tool_call_id TEXT,  -- 工具结果对应的模型调用编号
    trace_json TEXT,  -- 可回放的执行轨迹 JSON，工具文本可能被截断
    create_time DATETIME NOT NULL,  -- 创建时间
    UNIQUE(session_id,seq)  -- 同一组合只允许一条记录
);

CREATE INDEX message_run ON agent_message(run_id);  -- 按回合读取已提交消息

-- 一次工具调用。计划和回执按同一回合的调用编号关联。
CREATE TABLE agent_tool_call (
    id INTEGER PRIMARY KEY,  -- 本表主键
    run_id BIGINT NOT NULL REFERENCES agent_run(id) ON DELETE CASCADE,  -- 所属执行回合，随回合删除
    call_id TEXT NOT NULL,  -- 模型分配的工具调用编号
    tool_name TEXT NOT NULL,  -- 注册工具名
    arguments_json TEXT NOT NULL,  -- 工具参数 JSON，可能含敏感内容
    result TEXT,  -- 轨迹中的工具结果片段，未返回时为空
    status TINYINT NOT NULL CHECK (status IN (0,1,2,3,4,5,6)), -- 0等待 1执行 2成功 3失败 4拒绝 5取消 6中断
    start_time DATETIME NOT NULL,  -- 开始时间
    finish_time DATETIME  -- 结束时间，未完成时为空
);

CREATE INDEX tool_run ON agent_tool_call(run_id);  -- 按回合读取工具调用

-- 会话级键值记忆，键只在当前会话中唯一。
CREATE TABLE agent_memory (
    id INTEGER PRIMARY KEY,  -- 本表主键
    session_id BIGINT NOT NULL REFERENCES agent_session(id) ON DELETE CASCADE,  -- 所属会话，随会话删除
    memory_key TEXT NOT NULL,  -- 记忆键
    memory_value TEXT NOT NULL,  -- 记忆值的 JSON 表示
    create_time DATETIME NOT NULL,  -- 创建时间
    update_time DATETIME NOT NULL,  -- 最后更新时间
    UNIQUE(session_id,memory_key)  -- 同一组合只允许一条记录
);

-- 会话待办列表，完成状态和顺序分别存储。
CREATE TABLE agent_todo (
    id INTEGER PRIMARY KEY,  -- 本表主键
    session_id BIGINT NOT NULL REFERENCES agent_session(id) ON DELETE CASCADE,  -- 所属会话，随会话删除
    sort_no INTEGER NOT NULL,  -- 会话内从零开始的待办位置
    content TEXT NOT NULL,  -- 正文
    status TINYINT NOT NULL CHECK (status IN (0,1)), -- 0未完成 1已完成
    create_time DATETIME NOT NULL,  -- 创建时间
    update_time DATETIME NOT NULL,  -- 最后更新时间
    finish_time DATETIME,  -- 结束时间，未完成时为空
    UNIQUE(session_id,sort_no)  -- 同一组合只允许一条记录
);

-- 每个会话最新的模型上下文及观测快照。
CREATE TABLE agent_context (
    session_id INTEGER PRIMARY KEY REFERENCES agent_session(id) ON DELETE CASCADE,  -- 所属会话，随会话删除，同时作为主键
    history_json TEXT NOT NULL,  -- 供下轮模型使用的上下文消息 JSON
    context_json TEXT NOT NULL,  -- 最近一次上下文分项估算 JSON
    timeline_json TEXT NOT NULL,  -- 各轮上下文用量趋势 JSON
    compact_json TEXT NOT NULL,  -- 最近一次压缩方式及消息数量 JSON
    trace_json TEXT NOT NULL,  -- 可回放的执行轨迹 JSON，工具文本可能被截断
    update_time DATETIME NOT NULL  -- 最后更新时间
);

-- 按来源登记的 MCP 连接，组合键区分同名配置。
CREATE TABLE mcp_server (
    id INTEGER PRIMARY KEY,  -- 本表主键
    server_code TEXT NOT NULL,  -- MCP 协议中的服务标识
    name TEXT NOT NULL,  -- 界面显示名称
    transport_type TINYINT NOT NULL CHECK (transport_type IN (0,1)), -- 0 stdio 1 HTTP
    source_type TINYINT NOT NULL CHECK (source_type IN (0,1,2)), -- 0部署 1用户 2内置
    config_json TEXT NOT NULL,  -- 连接配置 JSON，可能含凭据
    create_time DATETIME NOT NULL,  -- 创建时间
    update_time DATETIME NOT NULL,  -- 最后更新时间
    UNIQUE(server_code,source_type)  -- 同一组合只允许一条记录
);

-- 会话选中的插件，删除任一端时自动移除关系。
CREATE TABLE session_plugin (
    id INTEGER PRIMARY KEY,  -- 本表主键
    session_id BIGINT NOT NULL REFERENCES agent_session(id) ON DELETE CASCADE,  -- 所属会话，随会话删除
    plugin_id BIGINT NOT NULL REFERENCES mcp_server(id) ON DELETE CASCADE,  -- 关联的 MCP 服务主键
    create_time DATETIME NOT NULL,  -- 创建时间
    UNIQUE(session_id,plugin_id)  -- 同一组合只允许一条记录
);

CREATE INDEX plugin_server ON session_plugin(plugin_id);  -- 按服务反查使用它的会话

CREATE INDEX session_pinned_id ON agent_session(pinned DESC, id DESC);  -- 置顶优先，同组按创建编号倒序翻页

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

-- 每行是一份完整的评测报告。模型配置只存编号、名称和模拟标记，离线查看无需连接服务。
CREATE TABLE evaluation_batch (
    id INTEGER PRIMARY KEY, -- 报告编号，按创建先后倒序读取
    case_count INTEGER NOT NULL CHECK(case_count BETWEEN 1 AND 20), -- 同一数据集用例数
    model_count INTEGER NOT NULL CHECK(model_count BETWEEN 1 AND 4), -- 同批参与对比的模型数
    report_json TEXT NOT NULL, -- 原始用例、实际回答、工具状态、评分、耗时和用量
    create_time DATETIME NOT NULL -- 报告落库时间，北京时间
);

PRAGMA user_version=4;  -- 与应用迁移版本保持一致
COMMIT;
