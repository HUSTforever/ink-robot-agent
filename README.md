# 一笔一画 · 小墨

本机单用户 Demo，使用同级 ink-steps 的看图落笔 12 权重、CPU 运行时及验收小屋。保留原仓库。Codex 编写服务、调度、对话适配、画板和集成测试，DeepSeek Harness 编写语音适配和 Node 测试，另提供了中文减速指令的工具决策样本。

## 运行

先按同级 [InkSteps 原版 README](../ink-steps/README.md) 部署发布版。下列命令从 robot-agent 目录执行，要求同级已有源码仓库和交接数据，且系统支持 Bubblewrap。

```bash
(
  set -e
  cd ../ink-steps
  git switch --detach release/01-12-cpu1
  bash 一键复现.sh "$(realpath ../一笔一画交接/硬盘数据)"
)
```

看到“示例验收通过”后运行 `./run.sh`，打开 http://127.0.0.1:8765 。Agent 读取发布版 CPU 环境摘要并比对安装标记。首次启动用随盘 Python 3.12 创建单独的 .venv，安装 requirements.txt 需要访问包源。推理使用随盘环境中的模型依赖。无需激活 Conda 或配置 INK_PYTHON。旧版 .venv 如指向其他解释器，请先停止服务，移走旧虚拟环境后再启动。更换端口可设置 PORT。

1. 打开后显示交接参考轨迹的浅色底稿。选“教学模式”，输入“开始画”，屋顶完成时停在 2/20。说“继续”或点击继续，墙面完成时停在 5/20。
2. 试试“画到哪了”“慢一点”“暂停”“继续”“取消”。切回连续画后，若已暂停，需要点继续。取消保留已画画面，再开始会从头画。
3. 上传真实 PNG 会触发新的常驻推理。单物体白底黑线，最长边 5000 像素，最大 10 MiB。预览满意后再开始。虚拟机器人按每笔相对毫秒数播放，分组时使用原模型讲解。暂未接入生图、机械臂和相机。
4. 允许麦克风后点“开启语音”，点“朗读关”启用语音合成。开口能打断朗读，“暂停”才暂停画笔。浏览器 Web Speech 能力、中文语音包和网络服务因设备而异，识别可能由浏览器发送音频到云端。建议戴耳机。识别不可用时仍可输入文字。

## 配置与后台服务

1. 编辑本目录的 `.env`，在 `DEEPSEEK_API_KEY=` 后填写密钥并保存。文件权限为 600，已加入 Git 忽略规则。只分享空模板 `.env.example`。
2. 在本目录运行 `./run.sh restart agent`，刷新页面。使用 `./status.sh` 检查当前模式。显示模型名代表已读到配置，实际连接和余额需要通过一次开放式提问确认。密钥留空时可用本地指令。
3. 编辑 `config.yaml` 调整端口、兼容接口、模型名、语音语言与语速、画笔速度和教学模式。环境变量优先于 .env，.env 优先于 YAML。修改 inksteps 段后重启 ink，修改其他段后重启 agent。

| 命令 | 功能 |
|---|---|
| `./run.sh` | 后台启动两个服务，重复执行保留运行中的进程 |
| `./status.sh` | 查看模型、PID、地址和对话模式 |
| `./stop.sh` | 停止两个服务 |
| `./run.sh restart` | 重启两个服务 |
| `./run.sh ink` / `./stop.sh ink` | 单独启停推理服务 |
| `./run.sh agent` / `./stop.sh agent` | 单独启停网页和对话服务 |

重启 agent 会断开页面连接并清空当前会话。单独停止 ink 后仍能使用示例和对话。进程记录、私有 Unix 套接字及日志位于 .run/。每个项目目录管理一套服务。默认启动时预加载 InkSteps，连续 600 秒没有推理请求会释放模型，下次上传重新加载。idle_seconds 设为 0 保持常驻。auto_restart 控制模型子进程崩溃后的退避重启，不负责重启管理服务本身或开机自启。

默认使用 deepseek-v4-flash，可用 DEEPSEEK_MODEL 覆盖。CHAT_URL 可指向受信任的兼容 Chat Completions 接口，密钥会发送到该地址。Orca 的开发会话登录和运行时凭据相互独立。短指令优先本地执行，其他消息将发送最近对话及当前进度摘要，图片及轨迹保留本机。每笔推送到会话，按组讲解，避免等待模型阻塞画笔。仅允许单个白名单动作。新指令会取消过期请求。

## 接口和测试

- POST /api/plan，Content-Type 为 image/png，body 为 PNG 原始字节，返回 plan_id 和 trace。单一模型进程串行处理，内存保留最近 12 个计划。
- WebSocket /ws，每个连接拥有独立虚拟画布，刷新重置。传入 {"type":"load","id":"计划 ID"}、{"type":"cmd","action":"start"} 或 {"type":"chat","text":"暂停"}。接收 plan、tick、answer、stroke_completed、group_completed、drawing_completed。index 为完成笔数，elapsed 为当前笔的已用毫秒。客户端以 task_id 和 stroke_id 关联反馈。
- 仅在本地运行。推理通过 Bubblewrap 断网调用原 src/infer.py 中的 Robot，按目录只读挂载第 12 版 src 和 weights，使用原有标准输入输出协议。状态中的模型 PID 指向沙箱进程。演示状态仅保存在内存中。

```bash
.venv/bin/python -m unittest discover -s tests -v
node --test tests/voice.test.mjs
# 保持另一个终端的 8765 服务运行
.venv/bin/python tests/live.py
```

模型调用测试使用本地 HTTP 测试端点和 DeepSeek 决策样本。语音测试模拟浏览器 API。实际中文收音、回声和在线模型响应需要在目标设备上单独确认。

## 流程与性能

打开 [本地流程图](docs/dify/index.html) 查看系统全流程和 Dify 草稿。详见 [Dify 输入示例](docs/dify/README.md) 和 [CPU 推理对比](docs/dify/performance.md)。Agent 在原版 Robot 初始化后应用线程设置，使用独立的沙箱入口调用 Robot.run。重复上传相同画稿将复用最近 12 幅的轨迹。POST /api/plan 默认保留 trace，可用 ?include_trace=false 只返回计划 ID、缓存状态和服务端耗时。
