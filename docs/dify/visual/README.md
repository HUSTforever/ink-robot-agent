# 小墨 · Dify 可视化工作流

先导入 [01 主对话画布](01-studio.yml)。主画布自带快捷控制、常用画稿、目标图生成、缓存和进度反馈分支。其余三张画布可分别导入测试。四份文件均为 Dify DSL，使用原生节点与 Dify 内嵌 Python 代码节点，无需启动本地 Agent。

| 画布 | 类型 | 主要输入与输出 |
|---|---|---|
| [01 对话与即时画稿](01-studio.yml) | Chatflow · 49 节点 | 输入语音转写或文字，输出预览，可导出 SVG 或本地规划请求 |
| [02 整画讲解](02-teaching.yml) | Workflow · 10 节点 | 输入 InkSteps trace 或部件摘要，输出首句、时间轴、脚本 |
| [03 反馈](03-feedback.yml) | Workflow · 17 节点 | 输入事件和上下文，返回结构化动作。主画布已包含这套分支，独立版供接口测试 |
| [04 延迟复盘](04-latency.yml) | Workflow · 11 节点 | 输入一批实测数据，计算 P50、P95、命中率、成功率和超标项 |

## 导入和调试

在 Dify 工作室逐个选择从 DSL 文件导入。01、02 使用 [DeepSeek 官方插件](https://marketplace.dify.ai/plugin/langgenius/deepseek)，模型选择 deepseek-flash，关闭思考。API 密钥在 Dify 模型供应商中配置。语音输入和朗读需要工作区配置可用的识别及合成模型。03、04 无需模型。请先在调试面板运行，保存为草稿即可。

01 的快捷路径在同一会话按顺序测试。

| 发送内容 | 预期路径 |
|---|---|
| 画一只小猫 | 模板 → 几何校验 → 目标图预览，零次 LLM 调用 |
| 再画一次 | 会话变量直接返回已有画稿 |
| 导出画稿 | 返回 SVG 源码，可保存为 .svg |
| 导出简笔画 | 返回 sketch 请求，交给本地 /ws 规划 |
| 暂停 | 返回 pause 请求，等待执行端确认 |
| 反馈 {"event":"group_started","task_id":"t1","group_id":1,"index":0,"total":10} | 有 script 时预取第一组讲解 |
| 反馈 {"event":"group_completed","task_id":"t1","group_id":1,"index":1,"total":10} | 记录完成回执，优先使用随事件传入的 script。再次发送相同消息会被去重 |
| 反馈 {"event":"interrupt","task_id":"t1","index":1} | 返回清队列请求 |
| 画山峰 | 从 Dify 应用环境变量 assets 读取共享素材 |
| 画一只戴围巾的小猫 | 走复杂画稿分支，快速回应和几何生成并行，单次模型调用保留配饰 |
| 为什么小猫有胡须 | 普通对话分支，直接引用 LLM 文本以支持流式展示 |

01 生成 360×360 目标图。配置 assets 时以画稿名为键，值包含 title 和 shapes，参考自带山峰样例。三个整数表示圆心及半径，偶数个整数表示折线坐标。五种内置模板为猫、太阳、小屋、小鱼和花。仅缓存最近一幅通过校验的画稿，切换画稿后清空事件历史。请为不同绘制任务提供不同的 task_id，并传入真实的 active_task_id 过滤过期事件。主画布保留最近 64 个有效事件键。输入指令只返回意图，不会操作实际硬件。

## 将目标图交给 InkSteps

01 的“导出简笔画”返回如下格式的 JSON。将代码块内的对象发给本地 Agent 的同一条 WebSocket 连接。

```json
{"type":"sketch","image":{"title":"气球","shapes":[[180,110,85],[180,195,160,250,186,320]]}}
```

Agent 校验图形并转成无笔顺 PNG。InkSteps 返回计划后，连接会收到 plan。确认后发送 `{"type":"cmd","action":"start"}`。Dify 草稿没有自动连接本机的适配器。直接使用本地网页时，Agent 会在对话中自动完成画稿交接，无需导入 Dify。

## 讲解和进度

笔顺、分组和时长取自 InkSteps。可把 plan.strokes 的分组、部件和时间数组提取给 02，或在本地汇总为下面的摘要。把 02 返回的 script 随反馈事件传回 01 或 03。01 会记住最近有效执行回执，普通对话可据此回答进度问题。

02 将 style 设为 fast 直接使用模板。teacher 对至多 12 组部件一次生成讲解，解析失败时使用模板。服务不可用时可切回 fast。plan 输入示例：

```json
[{"group_id":1,"part":"屋顶","strokes":2,"duration_ms":4830},{"group_id":2,"part":"墙面","strokes":3,"duration_ms":4510}]
```

时间轴是预计时长。after 仅在收到相应完成事件时使用。03 可直接使用 [13 组反馈测试数据](feedback-cases.json) 中每条的 input。独立 Workflow 无会话记忆，需随上下文提供已处理事件键。逐笔静默，组开始提供可预取文案，异常给出停止动作。

## 延迟统计

04 的 samples 输入示例仅用于测试统计逻辑，数字为虚构数据。每个 trace_id 送入一条完整记录，同 ID 保留最后一条。分别对缓存命中、新图和普通聊天统计，缺失时间不补零。

```json
[{"trace_id":"a","first_token_ms":310,"first_audio_ms":650,"first_stroke_ms":940,"interrupt_ms":130,"cache_hit":true,"success":true,"llm_calls":0},{"trace_id":"b","first_token_ms":460,"first_audio_ms":910,"first_stroke_ms":1230,"interrupt_ms":110,"cache_hit":true,"success":true,"llm_calls":1}]
```

首音、首笔和打断的 P95 目标分别为低于 800、1500、200 毫秒。需要客户端时间戳才能实测，Dify 的节点时长只能衡量服务端阶段。

## 边界

这些画布不依赖本地 Python 服务，未发布到云端。01 使用模板和模型输出的几何画稿，无外部图像生成 API。共享素材通过 assets 维护，暂未引入 SQLite、语义向量检索和后台批量预计算。02、03、04 是独立工具，导入后不会自动跨应用调用。语音播放抢占、回声消除、硬件控制、真实回执及自动采集端到端时间均需要执行端配合。没有将 Dify Cloud 指向本机地址，也没有把密钥或模型权重写入 DSL。
