# 一笔一画 · Dify 草稿

[系统全流程](system.svg) · [Dify 节点图](workflow.svg) · [导入文件](inksteps.yml)

在 Dify 工作室选择从 DSL 文件导入，上传 inksteps.yml。导入后打开工作流的测试运行，按下表填写。每次调用处理一个事件。context 为 JSON 文本。输出 result 也是 JSON 文本，需由调用方解析。

| event | text | context | 预期结果 |
|---|---|---|---|
| user | 我想画小猫 | {} | 交给本地 Agent 对话，提示上传简笔画 |
| user | 暂停 | {} | 生成 pause 指令 |
| image_ready | | {"image_id":"house","width":360,"height":360,"bytes":3359} | 生成 POST /api/plan 请求说明 |
| plan_ready | | {"plan_id":"demo"} | 生成 load 指令 |
| user | 开始画 | {} | 生成 start 指令 |
| stroke_completed | 屋顶 | {"task_id":"t1","index":1,"total":20} | 更新进度，保持安静 |
| group_completed | 屋顶 | {"task_id":"t1","index":2,"total":20,"teaching":true} | 提示说“继续” |
| drawing_completed | | {"task_id":"t1","index":20,"total":20} | 生成完成提示 |
| error | | {} | 提示检查状态，不自动重试 |

## 执行边界

此草稿用于展示和测试调度决策。Dify 代码节点生成本地请求描述，未连接本机服务。后续需在本地增加适配器，负责调用 Dify、解析指令、校验当前任务、将 image_id 映射为本地 PNG、调用 /api/plan 或向同一个 /ws 会话发送动作，再把回执送回流程。不要将模型密钥、原图或完整轨迹放入 context。暂停、打断、运动时序和异常停止保留在本机。生图和实体机器人仍为预留能力。
