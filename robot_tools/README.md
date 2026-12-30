# 机器人端工具

当前默认运行 Simulator。这里没有机械臂 SDK、设备地址或实际电机指令。

| 文件 | 职责 |
| --- | --- |
| interrupt.py | 识别“停！画错了”“等一下”“别画了”等本地暂停短语。网页和 Dify 共用 fastpath，Dify 在 prepare 阶段先执行暂停，control 取回回执。 |
| backend.py | Backend 接口和 InkSteps 逻辑坐标、时间戳校验。 |
| player.py | 模拟单笔 stroke、单组 step、整图 finish、暂停恢复和逐点线性插值。 |
| vision.py | rectify 使用已标定的八个逆变换系数校正画面。observe_canvas 先计算灰度变化比例，再叠加可选的目标笔画虚线。结果只表示画面变化，无法判定笔画是否正确。 |

## 接入流程

1. 在本目录实现 Backend，使用 Agent(backend_factory=ArmBackend) 注入。工厂接收已校验的 strokes，加载和重画都会重新构造实例。构造时保持静止。硬件连接及独占权由独立设备服务管理，避免多个网页或 Dify 会话争用同一台设备。
2. control(action) 接收命令。暂停要抢占普通队列，保留当前笔和时间偏移。取消后禁止 resume 自动重启。底层负责真实抬落笔、完成后的避让、故障停机与设备确认。将 control 和 junction 的设备映射与标定保存在驱动侧。
3. advance(ms) 在模拟器中推进时间。真机适配器应非阻塞地读取设备回执，按序返回 stroke_completed、group_completed、drawing_completed。index 表示已完成笔数，elapsed 表示当前笔经过的毫秒数。只有确认设备完成后才能报告完成。组末回执驱动现有 Session 本地讲解。不要用网页或 Session 的刷新周期驱动电机。
4. 在相机工作线程中使用退让后的基准帧和孩子画完后的对齐帧调用 observe_canvas。guide 参数为目标笔画的 points。当前未连接相机和视觉评估模型。
5. 联调前独立验证物理工作空间、限速、力控、碰撞保护、断联停机及硬件急停。0 到 360 是画板逻辑坐标。软件关键词暂停没有硬实时保证，未测量从收音到设备停稳的时间。

在 robot-agent 根目录执行以下测试。

```bash
LLM_API_KEY= .venv/bin/python -m unittest discover -s tests -p 'test_robot_tools.py'
LLM_API_KEY= .venv/bin/python -m unittest discover -s tests -p 'test_memory_session.py'
```
