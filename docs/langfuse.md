# Langfuse 链路观测与故障诊断

回合状态表示回答是否成功交付，工具状态表示调用是否成功执行。以下验证使用本地 Mock 和相同会话的两轮请求，分别覆盖计算器成功和除零失败。模型侧无需密钥，远程链路导出需要独立的 Langfuse 项目配置。

## 1. 本地 SDK 验证

在后端根目录激活 Python 3.11+ 虚拟环境，安装可选依赖。

```bash
python -m pip install -e '.[dev,observability]'
python -m pytest -q tests/test_observability.py
```

测试使用临时数据目录。安装 SDK 后，`test_json_sse_and_tool_failure` 通过真实 SDK 将两轮数据导出到内存，在本地检查父子关系、会话、耗时、错误和隐私。未安装 SDK 时相关用例会跳过。要直接看到节点，在这个用例的 `spans = finished(runtime, exporter)` 后打断点，查看每个节点的 `name`、`parent` 和 `attributes`。

## 2. 隔离环境与远程导出

在项目设置里创建项目密钥。将下列变量填入后端本地 `.env` 对应项，保留其他配置。地址用项目所在实例的根地址，远程实例使用 HTTPS。不要把密钥写进前端、提交到仓库或粘贴到聊天中。

```dotenv
# 开启服务端观测
LANGFUSE_ENABLED=true
# 仅在隔离验证期间启用正文采集，验证结束后恢复 metadata 并重启
LANGFUSE_CAPTURE_MODE=debug
LANGFUSE_BASE_URL=
LANGFUSE_PUBLIC_KEY=
LANGFUSE_SECRET_KEY=
```

用临时目录启动，防止已有模型档案覆盖 Mock 设置。系统环境变量优先于 `.env`。

```bash
demo_dir=$(mktemp -d)
DATA_DIR="$demo_dir/data" WORKSPACE_ROOT="$demo_dir/work" TEMP_DIR="$demo_dir/temp" MODEL_NAME=mock MODEL_API_KEY='' MODEL_BASE_URL='' \
  python -m uvicorn app.main:app --host 127.0.0.1 --port 18090
```

另开终端，依次执行以下命令。第一条请求使用 JSON，第二条使用 SSE，并复用第一轮的会话编号。

```bash
api=http://127.0.0.1:18090/api
first=$(curl -fsS "$api/chat" -H 'Content-Type: application/json' -d '{"message":"请计算 8 * 9"}')
printf '%s\n' "$first" | python -c 'import json,sys; print(json.load(sys.stdin)["answer"])'
sid=$(printf '%s\n' "$first" | python -c 'import json,sys; print(json.load(sys.stdin)["sessionId"])')
curl -fsSN "$api/chat/stream" -H 'Content-Type: application/json' \
  -d "{\"sessionId\":\"$sid\",\"message\":\"请计算 8 / 0\"}"
```

第一轮返回 72。第二轮的本地工具事件里能看到除零错误，最后仍会收到 `done`。在后端日志找到两行 `langfuse_turn`，应有相同的 `session_id` 和不同的 `trace_id`。在 Langfuse 中按会话筛选或按 Trace ID 查找，确认两条链路均已入库。SDK 在后台批量发送，日志出现 ID 只说明已创建观测。用 Ctrl+C 正常停止服务可触发关闭和刷新。

## 3. 链路节点与状态判定

按日志中的 `trace_id` 定位第二次请求。仅在 debug 模式下按正文检索输入。下表列出各节点的诊断字段。

| 节点 | 诊断字段 | 核对范围 |
| --- | --- | --- |
| `agent.chat` | Input 和 Output | 请求输入和最终交付内容 |
| 第一个 `model.chat` | Input 的 messages 和 tools，Output 的 tool_calls | 系统提示词、可用工具与调用计划 |
| `tool.calculator` | Input 的 expression 和 Output 的 result | 参数与异常原因 |
| 第二个 `model.chat` | messages 最后一条 role 为 tool 的消息 | 观察结果与调用编号的关联 |

第一轮工具输入应为 `{"expression":"8 * 9"}`，输出为 `{"result":"72"}`。第二轮工具节点显示 Error，展开 Output 能看到 `float division by zero`。点击 Timeline 可定位耗时。授权场景中，展开 `approval.wait` 查看等待原因和决策。子代理的任务和结论保存在 `subagent` 节点。

第二轮预期结构如下。父节点耗时包含子节点，不要把所有行的耗时相加。

```text
agent.chat                    success
├── guard.input
├── agent.loop
│   ├── model.chat           step 1
│   ├── tool.calculator      failed
│   │   └── tool.execute     failed
│   └── model.chat           step 2
├── guard.output
└── session.save
```

1. [聊天入口](../app/api/routes/chat.py) 为 JSON 和 SSE 请求创建根节点。根节点覆盖回合执行与持久化，提交失败会导致回合失败。
2. 在 [agent_service.py](../app/application/agent_service.py) 的 `_run_loop` 中，第一次模型调用请求计算器。沿 `_execute_tool` → `_invoke_tool` 进入 [builtin.py](../app/infrastructure/tools/builtin.py) 的 `calculate` 和 `_safe_calculate`。
3. 除零抛出异常，`Toolbox.invoke_result` 将异常转换成失败结果。工具卡显示“执行失败”，Langfuse 的工具观测记录 `failed`。第二次模型调用根据结果生成回复，所以回合成功交付。使用 metadata 时远端只看到失败位置。只有缺少状态码的旧轨迹仍需根据文本推断结果。
4. 在 [observability.py](../app/infrastructure/observability.py) 查看上下文如何绑定到本轮任务。业务异常继续向上抛出，SDK 上下文单独关闭，避免自动记录堆栈。

### 常见异常

| 现象 | 诊断路径 |
| --- | --- |
| 模型调用前失败 | 选中插件的连接按顺序记录为 `plugin.connect`，用 index 对照本地选择顺序 |
| 工具延迟偏高 | 对比 `approval.wait` 与 `tool.execute`，拒绝或超时不执行工具。JSON 请求自动拒绝新审批 |
| 模型调用次数偏高 | 展开 `subagent` 下的 `model.subagent`，再查摘要 `model.compact` 和循环上限 `step_limit` |
| 流式输出中止 | 消费端提前关闭并触发取消记为 `disconnected`，独立任务取消为 `cancelled`。生成已结束时继续保存，无法仅凭断流判断用户意图 |
| 页面没有 Trace | 检查可选依赖、开关、地址、项目密钥和后端导出日志。缺少配置或服务故障时聊天可继续，观测可能丢失 |

## 4. 验证真实模型

使用专用测试模型档案并核对当前已激活的配置。若通过环境变量配置，请使用新的空数据目录，避免已有配置覆盖环境默认值。提交不含敏感信息的验证请求。检查 [client.py](../app/infrastructure/llm/client.py) 接收到的 usage 和对应 generation。每次逻辑模型调用记录一个节点，包含内部网络重试。仅上传已知的 input、output、total，缺失值留空，Mock 估算不上传。模型可以直接返回计算结果，工具调用需通过实际的调用记录确认。

## 5. 切换采集范围

在后端 [.env.example](../.env.example) 第 05 组查看变量说明。只改本机 `.env` 对应项，重启后端后发送新消息验证。系统环境变量优先。调试不会补录以前的 Trace，切回默认模式也不会删除已采集的数据。

- `LANGFUSE_ENABLED=false` 关闭观测。启用后，缺省和未知采集模式都按 `metadata` 处理，只记录元数据。
- `LANGFUSE_CAPTURE_MODE=debug` 允许项目成员查看脱敏后的对话及历史、系统提示词、工具定义、工具输入输出和审批决策。模型输入取自请求体，输出为流式分片合并后的文本和工具调用。Mock 使用模拟上下文。HTTP 认证头、原始错误响应和异常堆栈不采集，抛出的异常仅记录类型。工具以文本返回的错误按普通结果过滤。
- [内容过滤代码](../app/infrastructure/trace_content.py) 先隐藏常见凭据字段及疑似凭据文本，再将每个输入或输出限制为 16,000 个字符，超长追加截断标记。自由文本、文件内容及个人信息仍可能被记录。仅在可信实例使用无敏感数据的测试会话，不要在真实业务历史上开启调试。

参考 [Langfuse Python SDK 埋点文档](https://langfuse.com/docs/observability/sdk/instrumentation)。
