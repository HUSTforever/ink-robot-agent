# 一笔一画 · 小墨

[系统流程图](docs/dify/system.svg) · [架构与验证记录](docs/architecture/README.md) · [本机 Dify 画布](http://localhost:3000/app/1c9626d8-ed03-4eeb-a992-e6735646066f/workflow) · [预览与导入说明](docs/dify/README.md)

网页和 Dify 调用同一个本地服务。每个 Session 管理一个 Agent 以及当前任务、播放循环和事件推送。网页标签页共享默认会话，Dify 按会话 ID 创建独立会话。

1. **交互与控制**　Agent 优先处理本地指令，按需调用对话模型和技能。Session 提供 prepare、start、status、pause、resume 和 cancel 六个操作。
2. **画稿与规划**　上传 PNG 或将 Sketch 渲染为 PNG，交给独立的 InkSteps V12 推理进程生成笔顺、轨迹、分组和讲解。计划通过校验后等待开始。
3. **绘制与复核**　VisualRun 在开始、续画和每次运动结束时送审预期图与实际画板。模型授权下一笔或一组，末笔复核通过后才报告完成。暂停保留进程内断点。

默认使用二维画板。PiPER 仿真支持[进程内 MuJoCo](hardware/mujoco/README.md)、[通过 ROS 2 控制 MuJoCo 节点](hardware/ros2/README.md)和[松灵 SDK 虚拟 CAN 测试](hardware/piper_sdk/README.md)。SDK 测试通过官方 JointCtrl 发送六轴目标，MuJoCo 产生仿真反馈。真机接口目前只支持单独读取关节反馈。直接 MuJoCo 仿真加上 `MUJOCO_VIEWER=1` 会由服务进程打开桌面三维窗口，窗口预选笔尖，按住 Ctrl 拖动即可施加外力；待开始、绘制中和完成后都会响应，绘制中会把笔尖推偏，暂停核对时按设计冻结。

## 运行

在已配置好的工作区，进入 robot-agent 目录运行 `./run.sh`，打开 http://127.0.0.1:8765 。日常运行只需同级 ink-steps 仓库的看图落笔 12、交接资料/CPU环境.sha256 和已安装的 CPU 环境。请保留 V12 的 src、weights、blind 和 results，默认画稿会读取 results/blind 中的参考轨迹。

### 首次安装或恢复完整数据

首次部署按同级 [InkSteps 原版 README](../ink-steps/README.md) 安装。以下命令从 robot-agent 目录执行，要求同级已有源码仓库和交接数据，且系统支持 Bubblewrap。

```bash
(
  set -e
  cd ../ink-steps
  git switch --detach release/01-12-cpu1
  bash 一键复现.sh "$(realpath ../一笔一画交接/硬盘数据)"
)
```

看到“示例验收通过”后即可启动应用。本工作区保留了 V1 至 V11 的源码，旧版离线数据、教材和训练素材已从工作目录移除。要训练、跨版本复测或进行全量校验，请先从保留的离线包恢复约 10 GiB 数据。已安装 CPU 环境且版本未变时，在 robot-agent 目录执行以下命令即可补齐缺失文件并校验。

```bash
.venv/bin/python ../ink-steps/交接资料/安装数据.py ../一笔一画交接/硬盘数据/InkSteps-data-01-12.zip
```

### 启动与试用

Agent 读取发布版 CPU 环境摘要并比对安装标记。首次启动用随盘 Python 3.12 创建单独的 .venv，安装 requirements.txt 需要访问包源。推理使用随盘环境中的模型依赖。无需激活 Conda 或配置 INK_PYTHON。旧版 .venv 如指向其他解释器，请先停止服务，移走旧虚拟环境后再启动。更换端口可设置 PORT。

1. 试着说“画一只小猫”或“示例小猫”，等 InkSteps 规划后说“开始画”。无模型时仅能生成和规划小猫、太阳、小屋、小鱼和花五种本地图形。配置模型网关后可以描述新主题和细节，实际效果取决于模型生成的轮廓和 InkSteps 识别结果；关闭记忆时，相同规范化提示词再次出现可命中本地提示词缓存，跳过通用模型。
2. 点击“示例画稿”加载现成的圆窗小屋参考轨迹。选“教学模式”，输入“开始画”，屋顶完成时停在 2/20。说“继续”或点击继续，墙面完成时停在 5/20。也可以直接说“画第一步”，本地会开启逐组教学并只画到第一组结束；说“全部画完”会关闭逐组停顿，直接画到完成。
3. 试试“画到哪了”“慢一点”“暂停”“继续”“画第一步”“全部画完”“取消”。切回连续画后会自动接着画；说“全部画完”可从待开始、暂停或绘制中一次画到完成。取消保留已画画面，再开始会从头画。
4. 上传真实 PNG 会触发新的常驻推理。单物体白底黑线，最长边 5000 像素，最大 10 MiB。预览满意后再开始。
5. 允许麦克风后点“开启语音”，点“朗读关”启用语音合成。开口能打断朗读，“暂停”才暂停画笔。浏览器 Web Speech 能力、中文语音包和网络服务因设备而异，识别可能由浏览器发送音频到云端。建议戴耳机。识别不可用时仍可输入文字。

## 配置与后台服务

1. 通用交互模型由本地 Agent 统一调用，独立网页和 Dify 共用同一套配置。读取本目录的 `.env`：`LLM_URL`（OpenAI 兼容 Chat Completions 地址）、`LLM_API_KEY`、`LLM_MODEL`；当前指向云端服务，本地部署后可改为本机地址（例如 `http://127.0.0.1:11434/v1/chat/completions`）。兼容旧变量名 `CHAT_URL`、`DEEPSEEK_API_KEY`、`DEEPSEEK_MODEL`，新变量优先。文件权限为 600，已加入 Git 忽略规则。只分享空模板 `.env.example`。Dify 不再内置模型节点，也不需要配置 Dify 模型供应商或密钥。
2. 在本目录运行 `./run.sh restart agent`，刷新页面。使用 `./status.sh` 检查当前模式。显示模型名代表已读到配置，实际连接和余额需要通过一次开放式提问确认。密钥留空且 URL 不是本机地址时只用本地指令与离线示例；本机 OpenAI 兼容服务可以不带密钥调用。
3. 编辑 `config.yaml` 调整端口、兼容接口、模型名、语音语言与语速、画笔速度和教学模式。环境变量优先于 .env，.env 优先于 YAML。修改 inksteps 段后重启 ink，修改其他段后重启 agent。

| 命令 | 功能 |
|---|---|
| `./run.sh` | 后台启动两个服务，重复执行保留运行中的进程 |
| `./status.sh` | 查看模型、PID、地址和对话模式 |
| `./stop.sh` | 停止两个服务 |
| `./run.sh restart` | 重启两个服务 |
| `./run.sh ink` / `./stop.sh ink` | 单独启停推理服务 |
| `./run.sh agent` / `./stop.sh agent` | 单独启停网页和对话服务 |

重启 agent 会断开页面连接并清空内存中的会话。普通刷新或短暂断线不会重置画稿与绘制进度：独立网页共享同一个 Session，重新连接后会收到当前状态并继续绘制。单独停止 ink 后仍能使用示例和对话。进程记录、私有 Unix 套接字及日志位于 .run/。每个项目目录管理一套服务。默认启动时预加载 InkSteps，连续 600 秒没有推理请求会释放模型，下次上传重新加载。idle_seconds 设为 0 保持常驻。auto_restart 控制模型子进程崩溃后的退避重启，不负责重启管理服务本身或开机自启。

默认模型名来自 config.yaml。网页和 Dify 共用同一模型网关。对话请求包含语义大纲与近期文字，视觉请求独立发送预期图和虚拟画板截图，不发送轨迹坐标。使用远程模型时，这两张图片会离开本机。

### 模型等待时间与用量

| 用途 | 默认单次上限 | 配置项 | 环境变量 |
| --- | --- | --- | --- |
| 对话与生成画稿 | 60 秒 | `model.timeout` | `LLM_TIMEOUT` |
| 开始、组末、续画及手动画板核对 | 30 秒 | `model.visual_timeout` | `VISUAL_TIMEOUT` |
| 可选模型讲解 | 2.5 秒 | 超时后采用本地讲解 | — |
| InkSteps 本地规划 | 150 秒 | `inksteps.timeout` | — |

网页显示当前对话已等待的秒数，刷新后继续计时。每次模型请求单独计时，包含网络等待。一次对话涉及多次记忆工具调用时，总耗时可能超过单次上限。进入 InkSteps 后，页面切换为笔画规划提示。暂停和取消仍在本地处理。

对话请求失败统一显示“模型暂时不可用，请稍后重试。” 绘画中的视觉核对失败会暂停，用户说“继续”后重新核对。

在 robot-agent 目录执行 `tail -n 10 .run/model-requests.jsonl` 查看最近十次模型请求。每行记录 UTC 时间、阶段、单次上限、耗时（毫秒）、请求结果（成功、失败或取消）和接口返回的输入、输出、推理 Token 数。缺少的用量字段记为 `null`。日志不记录聊天内容、画面、推理文本、密钥或错误详情。请求成功只表示拿到模型消息，画稿和指令还要经过校验。

## 工具包与技能包

模型默认只看到统一的正交工具 `draw_control(action=start/pause/resume/cancel/draw_all/step/teach/auto/faster/slower)`、`state`、`redraw`、`sketch` 和 `use_skill`。其余玩法放在 Anthropic Agent Skills 标准目录 `skills/<name>/SKILL.md` 中：启动时只索引 frontmatter 的 `name`、`description` 和元数据；启用技能后才按需加载 Markdown 正文和可选的 `agent.yaml` 运行时扩展（触发词、专属工具、停顿策略、回合和回执模板）。底层仍由这些工具和虚拟机器人状态机执行。旧版 `start`、`stop`、`finish`、`pause`、`resume`、`slower`、`step`、`status` 等动作名只保留在本地解析器和兼容层，不再写进模型提示词。技能配置了 `allowed-tools` 时始终保留 `use_skill`，避免模型无法退出技能。

**合作画（coop）**　在独立网页准备好画稿后，点击「一人一笔」或说“合作画”。小墨先画一笔。等画板提示“轮到你”，用鼠标、触控笔或手指沿橙色提示拖动，松手提交。关闭「显示底稿」可隐藏提示。手绘会替代计划中的这一笔，按实际笔迹保存到当前画板，不评价描摹准确度。每笔都要经过视觉核对，使用远端模型时手绘也会随画板截图发送。核对通过后小墨自动画下一笔，核对失败可点「继续」重试。

- 点击「让小墨代画」或说“换人”可交出当前一笔。点「退出合作」保留进度，之后可继续普通绘画。取消后重新开始会清空画板。
- 网页 `/ws` 通过 `{"type":"cmd","action":"skill:coop"}` 进入。仅在 `visual.waiting_hand=true` 时提交 `{"type":"coop_stroke","task_id":"当前任务","checkpoint_id":"当前 visual.checkpoint_id","points":[[40,50],[90,80]]}`。每笔 2 至 2048 个点，坐标范围 0 至 360，同一回合只接收一次。手绘坐标只用于画板和核对图，不下发给机械臂。
- Dify 保留按组接力。说“下一步”或“继续”画下一组，说“换人”直接换人，说“退出合作”恢复普通模式。技能和工具定义见 [合作画](skills/coop/SKILL.md) 和 [agent.yaml](skills/coop/agent.yaml)。

内置技能「一次画完」（`skills/one-shot/SKILL.md` + `agent.yaml`）：说“一次画完”“一次性画完”或“连续画模式”进入，启用后立即连续绘制到完成，不在组间停顿；绘制中说“暂停”/“继续”或调用 `pause_drawing`/`resume_drawing` 可随时暂停和继续。`redraw`（说“重新画”或“重新规划”）会清理进度、技能状态和会话历史，读取保留的原画稿 PNG 强制重新走 InkSteps 规划，完成后停在待开始状态并分配新的 `task_id`。

本机 Dify Chatflow 使用同一套按需加载机制：每轮先由本地 `/prepare` 判断快路径并登记本轮；未命中时由本地 `/llm` 组装只含技能索引与当前可用工具的系统提示并调用模型网关，模型调用 `use_skill` 后，本地下一次提示与 `/control` 才加载该技能的 `SKILL.md` 正文、`agent.yaml` 和专属工具。Dify 的「显示技能与工具调用」节点通过 `/call` 把本轮调用的技能或工具显示在回复开头和节点运行记录中，详情见 [docs/dify/README.md](docs/dify/README.md)。

每次画板核对都需要调用视觉模型。讲解默认取自本地笔画文本，model.progress_feedback 只控制可选的额外模型讲解。

## 接口和测试

- POST /api/plan，Content-Type 为 image/png，body 为 PNG 原始字节，返回 plan_id 和 trace。单一模型进程串行处理，内存保留最近 12 个计划。
- WebSocket /ws，连接到一个与连接生命周期无关的默认 Session；多个标签页共享状态，刷新或重连后收到当前 plan 并继续绘制。传入 {"type":"load","id":"计划 ID"}、{"type":"cmd","action":"start"} 或 {"type":"chat","text":"暂停"}。接收 plan、tick、answer、stroke_completed、group_completed、drawing_completed。tick 在绘制中按约 120ms 合并推送，状态变化和笔画/分组事件立即推送。index 为完成笔数，elapsed 为当前笔的已用毫秒。客户端以 task_id 和 stroke_id 关联反馈。
- 上层画稿可经同一 WebSocket 提交，如 `{"type":"sketch","image":{"title":"气球","shapes":[[180,110,85],[180,195,160,250,186,320]]}}`。三整数是圆心和半径，其余为成对的折线坐标，每条最多 24 个点。画布 360×360，整数和圆外沿限制在 8 到 352，最多 32 个图形。规划中 tick.planning 为标题，成功后返回新的 plan 并等待开始。通过对话或 sketch 发起的规划可查询和取消。取消后保留原画稿，正在运行的共享推理可能继续完成并进入缓存。绘制或暂停期间须先取消当前任务才能换图。
- Dify 通过 /capture、/verdict、/timeline 复用上层模型的同一核对点与执行历史，避免重复推理。详见 [Dify 工作流](docs/dify/README.md)。
- tick 的 part 和 group_id 表示当前或下一部件，completed_part 表示最近完成组；snapshot 还包含不含坐标的 `outline` 语义大纲（group、label、text、stroke_count）。完成事件的 part 和 group_id 指向触发该事件的笔。重画会分配新的 task_id。
- 仅在本地运行。推理通过 Bubblewrap 断网调用原 src/infer.py 中的 Robot，按目录只读挂载第 12 版 src 和 weights，使用原有标准输入输出协议。状态中的模型 PID 指向沙箱进程。演示状态仅保存在内存中。

```bash
LLM_API_KEY= .venv/bin/python -m unittest discover -s tests -v
node --test tests/*.test.mjs
# 保持另一个终端的 8765 服务运行
.venv/bin/python tests/live.py
```

常规单元测试使用本机 HTTP 模拟服务和模型替身，包含 V12 的真实本地推理。ROS 2 用例需要[单独加载 Humble 环境](hardware/ros2/README.md#验证)。tests/live.py 连接运行中的 Agent，会实际调用配置的视觉模型。

## 流程与性能

打开 [本地流程图](docs/dify/index.html) 查看系统全流程和 当前 Dify 工作流。详见 [Dify 输入示例](docs/dify/README.md) 和 [CPU 推理对比](docs/dify/performance.md)。Agent 在原版 Robot 初始化后应用线程设置，使用独立的沙箱入口调用 Robot.run。重复上传相同画稿将复用最近 12 幅的轨迹；关闭记忆时，相同规范化提示词（同模型、同技能、同 schema 版本）会复用最近 64 条 Sketch 并落盘到 `.run/prompts.json`。POST /api/plan 默认保留 trace，可用 ?include_trace=false 只返回计划 ID、缓存状态和服务端耗时。

## 本地记忆和机械臂开发

运行时仍由 Session、Agent、Skills 和现有对话网关组成。开发时的 DSH 不参与机器人运行，部署时无需安装它。

在 config.yaml 的 memory 段设置 enabled 为 true，重启后启用 Markdown 归档。网页使用 web-加上 profile 配置值作为档案目录名，所有连接该网页的用户共用这个档案。Dify 按会话 UUID 使用独立的 dify-目录。会话 ID 不提供身份认证，请保持服务仅限可信本机使用。

- 默认目录为 memory/data/web-default/。家长可添加 profile.md 和 notes/*.md。对话读取画像前 30 行和 index.md 最近 20 条记录。请避免在文件及画作标题中填写个人身份信息。
- 完整画完时后台写入 drawings/任务ID.md 和 index.md。记录标题、时间、教学模式、笔数及部件。取消不归档。不会自动记录对话原文或相机图。启用时跳过共享提示词缓存，文件明文存储，已排除在 Git 外。停服后删除相应档案目录即可清除该档案。
- 本机对话模型可按需调用 search_wiki 和 read_wiki，每轮最多两次读取，正文最多 4096 字符。短期历史保留最近四轮。即使没有本机模型，也能问“上次画了什么”来查询本地已完成作品。
- 默认 allow_remote 为 false。使用远端对话服务时，只有明确改为 true 才会向该服务发送档案、目录和检索结果。常规用户输入和画稿语义仍按原网关配置处理。
- 试用时说“示例小猫”，规划完成后说“画一笔”“继续”或“一口气画完”。画完后查看目录，直接询问“上次我画了什么”。

机械臂接口与相机测试见 [robot_tools 开发说明](robot_tools/README.md)。

## 视觉绘画

网页、语音和 Dify 统一使用视觉绘画。规划完成后点击或说“开始画”。“一次画完”表示不等用户逐组确认，模型仍会在每次运动结束后判断截图。模型不可用时保留断点，不能跳过视觉检查。

- “暂停”“停下来”“停止绘画”在视觉模式下保留断点。说“继续”会核对当前截图，确认后从原笔画的时间偏移恢复。“取消”结束任务。暂停在收到文字后本地执行，语音识别或 Dify 入口仍有延迟。
- 视觉模式把虚拟笔尖已走过的线段累积到独立的 360×360 画板上。网页使用该画板的实时 PNG 帧，显示底稿仅影响网页预览。画板位于服务器，关闭页面仍可继续绘制。
- 落笔前、每组结束和续画时停笔，由 providers/visual.py 向当前对话模型发送两张 PNG（预期进度图和实时笔迹图）。使用远端服务会发送这些图像并产生模型调用费用；memory.allow_remote 只控制 Wiki 读取。截图不写入聊天历史或 Wiki。模型接口须支持多图输入及 JSON 对象输出。
- 上层模型比较两张图并返回 draw_group、draw_stroke、pause 或 finish，决定下次在组末或下一笔后截图。程序校验动作格式、任务和进度，不用像素差阈值代替模型判断。用户要求的单笔或分组停顿仍然有效。模型可能误判，当前系统用于虚拟绘画。最后一笔需获得 finish 才能发布完成事件和归档。
- visual.phase 表示 checking、drawing、paused、verified 或 cancelled。visual.checked 是上次核对时已完成的笔数。checking 期间模拟器处于暂停状态，控制器不会沿用暂停前尚未完成的决策。
- MuJoCo 仿真页在视觉会话中提供「手动添笔」「核对画板」「清除添笔」：添笔叠加到服务器画板并同步到三维窗口，不改变机械臂动力学；模型对比预期图与带添笔的实际图，发现多笔时建议暂停。详见 [纸面添笔干扰测试](hardware/mujoco/README.md#纸面添笔干扰测试)。

当前验证的是虚拟笔迹与 InkSteps 轨迹的一致性。没有连接摄像头、物理机械臂或评估画稿与原始用户意图的相似度。测试命令为 `LLM_API_KEY= .venv/bin/python -m unittest discover -s tests -p test_visual.py`。

### 切换至本机模型

在 robot-agent/.env 中设置以下三项，替换端口和模型名后执行 `./run.sh restart agent`。Dify 工作流无需变动。对话与视觉使用同一 Chat Completions 网关，模型需支持工具调用、同一条消息内两张 PNG data URL 和 JSON 对象响应。无鉴权的本机服务明确留空密钥。本机回环地址不继承 DEEPSEEK_API_KEY。

```dotenv
LLM_URL=http://127.0.0.1:8000/v1/chat/completions
LLM_MODEL=your-local-vlm
LLM_API_KEY=
```

## 按需读取 status 快照

保留模型工具名 `state`，解码时兼容 `status`。网页可直接输入“实时快照和关节位置”“查看关节位置”或“画板快照”。详细查询在本地生成答复，画板显示在消息中，图片和原始轨迹不写入对话历史。普通“画到哪了”沿用原有进度回复。

在 Session 所在事件循环调用 `session.status_snapshot(include_image=True, include_robot=True, include_plan=True)` 或 `agent.status(...)`。三个选项均默认关闭，基础字段与 Agent.snapshot 一致，并附采样时刻 timestamp（UTC）。独立网页读 `GET /api/status`，Dify 按会话读 `GET /api/dify/{conversation}/{run}/status`，过期轮次返回 409。下例使用[独立 MuJoCo 服务](hardware/mujoco/README.md)的 8766 端口。

```bash
curl -sS 'http://127.0.0.1:8766/api/status?include_image=true&include_robot=true' > /tmp/ink-status.json
```

独立网页的 /ws 也可发送以下 JSON，直接返回 type=status 的快照给请求方。普通 tick 仍用于连续显示。

```json
{"type":"status","include_image":true,"include_robot":true,"include_plan":false}
```

| 选项 | 返回字段 |
|---|---|
| include_image | vision.current_image 为实际画板，expected_image 为按当前进度渲染的预期图，target_image 为输入原图。均为 PNG data URL，缺图返回 null。MuJoCo 画板由笔尖接触重建，包含手动添笔 |
| include_robot | robot.joints 按 J1 到 J6 顺序给出弧度，tcp 为 XYZ 米坐标，normal_n 和 peak_n 为牛顿，seconds 为仿真秒数，另有 contact_samples、fault、units。默认二维后端返回 robot=null |
| include_plan | plan.current_stroke 包含当前笔完整轨迹，remaining_strokes 为其后所有笔，全部执行完后分别为 null 和空列表。index 是已完成笔数，elapsed 是当前笔的轨迹时间（毫秒） |

离线验证使用本地视觉批准替身，运行 `.venv/bin/python tests/verify_status_mujoco.py`，默认输出到 .run/status-check。该脚本对照 MuJoCo 原始关节、TCP 和画板，检查暂停和继续。采集耗时不含传输时间，无法据此判定真机停止延迟。

## 暂停与断点续画

在会话事件循环调用 Session 工具。Agent 提供同名底层方法，已连接网页或 Dify 时统一使用 Session，以便取消待处理对话、作废旧核对、安排新核对和推送回执。

```python
task = session.status_snapshot()['task_id']
paused = session.pause(task_id=task)
if paused['accepted']:
    point = paused['checkpoint']
    # 用户明确要求继续后再调用，沿用暂停时的两个 ID。
    result = session.resume(task_id=task, checkpoint_id=point['checkpoint_id'])
```

- 网页通过 `POST /api/pause`、`POST /api/resume` 或 WebSocket 发送。Dify 在 `/api/dify/{conversation}/{run}` 下使用相同后缀，直接控制生效后该轮的旧工作流不可再派发动作。
- HTTP 使用 JSON。暂停传 `{"task_id":"当前任务ID"}`，继续传 `{"task_id":"当前任务ID","checkpoint_id":"暂停回执中的断点ID"}`。任务或断点过期、状态不允许时返回 409。兼容仅传 task_id 的继续调用，此时操作当前断点，无法区分同一任务内的旧请求。建议始终带 checkpoint_id。
- WebSocket 使用 `{"type":"cmd","action":"pause","task_id":"当前任务ID"}` 或 `{"type":"cmd","action":"resume","task_id":"当前任务ID","checkpoint_id":"断点ID"}`。请求方收到 control_result，其他订阅者通过 tick 同步状态。原有不带 ID 的 cmd 仍走本地控制路径。
- 暂停确认返回 phase=paused 和 checkpoint，包含已完成笔数 index、当前笔 stroke_id（从 1 起，末笔已结束时为 null）、笔内 elapsed_ms 和可用的 robot 遥测。重复暂停保留原断点。status 的 visual.checkpoint_id 可用于刷新后找回当前断点。
- 继续回执 accepted=true、phase=checking 仅表示开始复核。复核通过后观察 visual.phase=drawing 或 verified。模型拒绝、超时或故障时保持停止。暂停可以打断复核。不要将 sim.state=paused 单独视为用户暂停，它也可能代表正在等待复核。
- MuJoCo 保留进程内的原始仿真状态与轨迹迭代器，暂停时不抬笔、不推进仿真时钟。取消、重新规划或进程重启后不能使用原断点。该机制未验证物理制动、抬笔后重新接触或真机断电恢复。

在 robot-agent 目录运行 `.venv/bin/python tests/verify_pause_resume_mujoco.py`，默认输出到 .run/pause-check。脚本在第 1、10、20 笔接触纸面时暂停，复核期间检查静止，恢复后与连续绘画逐像素、逐笔和遥测对照。使用离线视觉替身，调用耗时不含网络、语音识别和事件排队。

## 六个绘画工具与完整流程

Session 负责异步规划和执行。网页上传 PNG、对话生成 Sketch 和重新规划共用计划校验与发布逻辑。模型仍使用 sketch 和 draw_control，已有 /api/plan 与旧版命令继续可用。

| 会话方法 | 独立网页 HTTP | 行为 |
|---|---|---|
| await session.prepare(png, title='圆窗小屋') | POST /api/prepare?title=圆窗小屋 | 请求体是原始 PNG 字节，Content-Type 为 image/png，最大 10 MiB。校验轨迹后返回 ready、新 task_id、total、groups、cache。不会启动运动 |
| session.start(task_id=...) | POST /api/start | 仅接受 ready 任务。返回 checking 后还要通过初始画板复核 |
| session.status_snapshot(...) | GET /api/status | 获取状态、仿真数据、快照和当前计划 |
| session.pause(task_id=...) | POST /api/pause | 冻结画笔并返回断点 |
| session.resume(task_id=..., checkpoint_id=...) | POST /api/resume | 核实断点并重新送审 |
| session.cancel(task_id=...) | POST /api/cancel | 取消规划、待开始任务、核对或绘画，作废断点。已绘制的墨迹保留 |

除上传和查询外，HTTP 请求体为 JSON，例如 `{"task_id":"当前任务编号"}`。请使用 prepare 成功返回的 task_id。准备中可查询 status，此时 state 为 preparing，返回的是本次规划的编号，能在推理返回前取消。取消规划后恢复原画稿，共享推理可能继续写入缓存，但不会加载结果。画完和取消后，带旧 ID 的 start 均被拒绝。需要再次执行时重新 prepare。旧网页的“重新画”快捷操作沿用重新分配任务编号并从头绘制的行为。

WebSocket 上传消息为 `{"type":"prepare","title":"圆窗小屋","image":"data:image/png;base64,..."}`。启动和取消使用 `{"type":"cmd","action":"start","task_id":"..."}`，取消时改用 cancel。结果通过 control_result 返回。Dify 使用会话前缀 /api/dify/{conversation}/{run}，绘画准备路径为 /drawing/prepare，原 /prepare 仍登记对话轮次。直接控制会使该轮尚未执行的工作流动作失效。

在 robot-agent 目录执行以下命令可以复现真实 PNG 推理与 MuJoCo 验证。测试使用离线视觉批准替身，默认保存报告和截图到 .run/lifecycle-check。

```bash
.venv/bin/python tests/verify_lifecycle_mujoco.py
```

测试先在绘制中暂停、恢复、取消，确认旧任务不能恢复，再从同图准备一项新任务，检查 20 笔顺序、5 个组末、完成事件、笔尖接触与抬笔。预期图由 InkSteps 轨迹渲染，墨迹差异统计用于判断仿真执行与轨迹的一致性。真实设备停稳、纸面成像与视觉模型质量需要单独验证。
