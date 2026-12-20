-- 每行是一份完整的评测报告。模型配置只存编号、名称和模拟标记，离线查看无需连接服务。
CREATE TABLE evaluation_batch (
    id INTEGER PRIMARY KEY, -- 报告编号，按创建先后倒序读取
    case_count INTEGER NOT NULL CHECK(case_count BETWEEN 1 AND 20), -- 同一数据集用例数
    model_count INTEGER NOT NULL CHECK(model_count BETWEEN 1 AND 4), -- 同批参与对比的模型数
    report_json TEXT NOT NULL, -- 原始用例、实际回答、工具状态、评分、耗时和用量
    create_time DATETIME NOT NULL -- 报告落库时间，北京时间
);
PRAGMA user_version=4; -- 评测报告版本
