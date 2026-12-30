# 绘画架构与验证记录

[系统流程图](../dify/system.svg) · [应用运行说明](../../README.md) · [Dify 工作流](../dify/README.md)

## 当前实现

网页和 Dify 复用同一套会话逻辑。网页的标签页共享默认 Session，Dify 按会话 ID 隔离。每个 Session 持有一个 Agent，负责当前画稿、规划任务、播放循环和事件推送。

| 阶段 | 代码入口 | 运行行为 |
| --- | --- | --- |
| 接收请求 | [main.py](../../main.py)、[Dify 适配器](../../providers/dify.py) | 网页使用 HTTP 和 WebSocket。Dify 通过本地 HTTP 调用同一套操作 |
| 识别意图 | [Session](../../core/session.py)、[Agent](../../core/agent.py)、[对话网关](../../providers/dialog.py) | 本地先处理暂停、取消和快捷指令，按需调用模型和技能 |
| 准备画稿 | [绘画能力](../../capabilities/drawing/) | 上传 PNG 或渲染 Sketch，调用 V12 规划，校验后加载轨迹并等待开始 |
| 执行与复核 | [VisualRun](../../core/visual_run.py)、[视觉网关](../../providers/visual.py) | 开始、恢复和每次授权运动结束时对比预期图与当前画板。复核失败时停笔 |
| 选择后端 | [二维模拟](../../robot_tools/player.py)、[MuJoCo](../../hardware/mujoco/README.md)、[ROS 2](../../hardware/ros2/README.md)、[松灵 SDK](../../hardware/piper_sdk/README.md) | 默认使用二维画板。PiPER 动力学由 MuJoCo 执行，可直接调用、使用 ROS 2 节点或通过 SDK 虚拟 CAN 传递关节指令 |
| 查询与归档 | [状态快照](../../robot_tools/status.py)、[Wiki](../../memory/wiki.py) | 按需查询画板、轨迹和遥测。最后一笔通过复核且启用记忆时归档作品 |

会话提供 prepare、start、status、pause、resume 和 cancel 六项操作。暂停后用任务 ID 和断点 ID 继续，恢复前重新核对画板。断点只保存在当前进程，进程重启后无法续画。ROS 2 后端依赖外部仿真节点，尚未接入真机或相机。

## 历史方案与实验

- [架构评审](架构评审.md)记录了 41 张图的离线回放和替代方案。局部像素检查仍用于实验，正式执行依赖模型复核。
- [单 Agent 首版提案](单Agent首版.md)提出了独立设备服务、持久化断点和真机回执。这些仍是待验证的设计。
- [状态快照](status验证/summary.json)、[暂停与恢复](pause验证/summary.json)、[完整绘画流程](完整流程验证/summary.json)保留当时的 MuJoCo 验证结果。各目录内另有截图，后两项还包含 HTTP 和 WebSocket 记录。
- 旧版 Dify 调度原型及四张独立画布可在本地提交 `e77bb3c` 的 `docs/dify/` 中查阅。当前只导入 [local-studio.yml](../dify/local-studio.yml)。

## 复现离线验证

在 robot-agent 目录运行。回放读取同级 InkSteps V12 的 results。若存在 .run/piper 下的历史截图，脚本还会输出对应的 saved 行。后四条命令需要安装 MuJoCo 依赖。

```bash
.venv/bin/python docs/architecture/replay.py
.venv/bin/python docs/architecture/replay.py --holdout
.venv/bin/python docs/architecture/check_resume.py
.venv/bin/python tests/verify_status_mujoco.py
.venv/bin/python tests/verify_pause_resume_mujoco.py
.venv/bin/python tests/verify_lifecycle_mujoco.py
```

前两条命令的历史输出见 [7 张盲测图](results.txt) 和 [34 张留出图](holdout.txt)。后三条默认将新结果写入 .run/，不会覆盖本目录内的历史报告。离线测试使用仿真和视觉替身，无法评估在线模型准确率或真机停稳时间。
