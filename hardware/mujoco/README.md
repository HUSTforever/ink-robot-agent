# 使用 PiPER 动力学仿真画图

从 robot-agent 目录运行。已有 Agent 使用 Python 3.12，独立实验使用 Python 3.11，两者使用各自的 MuJoCo 4.2.0 包。无需移动 Conda 目录。

```bash
./run.sh ink
.venv/bin/python -m pip install -r hardware/mujoco/requirements.txt
LLM_TIMEOUT=60 ROBOT_BACKEND=mujoco .venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8766
```

访问 http://127.0.0.1:8766 ，输入“画一个三角形路标外框”，规划完成后说“开始画”。页面显示实际接触墨迹和法向力。独立端口与原服务共享 InkSteps、模型配置和记忆目录。前台运行时按 Ctrl+C 停止。若要让原网页和 Dify 共同改用仿真，将 config.yaml 的 robot.backend 改为 mujoco 并运行 `./run.sh restart agent`，重启会清空原会话。默认 simulator 保留轻量画板。

需要在桌面窗口里直接推机械臂时，在同一条启动命令前加上 `MUJOCO_VIEWER=1`（或把 config.yaml 的 `robot.viewer` 设为 true），详见下文[桌面实时三维窗口](#桌面实时三维窗口与扰动)。

## 数据流

1. 对话模型生成 Sketch，已配置的快捷指令和缓存仍按原逻辑生效。InkSteps 从 PNG 生成各笔 points 和 ms。视觉模型对比期望画板与实际画板，授权下一笔或一组。
2. 360 × 360 画板按每像素 0.32 mm 映射至 A4 中央 115.2 mm 方形，图像 Y 轴反向。笔轴竖直，沿用书写实验的六轴位置伺服、速度前馈及重力补偿。末端移动到笔画起点上方 15 mm，落笔预压指令 0.25 mm。相邻点按原时间插值，运笔目标速度上限 35 mm/s。速度倍率改变仿真时间推进速度。
3. 每个会话独立维护动力学状态。笔尖与纸张法向力超过 0.02 N 时，按实际 TCP 投影写入画板。网页的 plan 和 tick 通过 motion 提供仿真秒数、关节弧度、TCP 米坐标、法向力、峰值力、接触采样数及故障。只把画板图片交给视觉核对流程。
4. 抬笔后回报笔画结束。无接触、额外碰撞、越界或抬笔失败会暂停，须取消后再开始。用户中途暂停冻结仿真时间，继续前重新核对。最后一组也需模型确认才能完成。画板为接触点重建图，未模拟相机、墨水或纸张变形。此模块不控制真机。

## 纸面添笔干扰测试

MuJoCo 会话进入视觉绘画（绘制中、暂停或完成后）时，网页画板下方会显示「手动添笔」「核对画板」「清除添笔」。

1. 点击「手动添笔」，在网页画板上拖动鼠标或触控笔，松开后提交。添笔叠加在服务器画板上，网页和三维窗口同步显示，不改变机械臂动力学或底稿。
2. 绘制中可直接添笔，组末自动核对；暂停或完成后点击「核对画板」，会单独把当前带添笔的画板与原计划预期图发给视觉模型，不会启动机械臂。
3. 模型发现多笔时显示「模型建议暂停」及观察说明；「清除添笔」会恢复原画板并清除本次结论。模型接口异常（例如 HTTP 500、超时或返回格式异常）时显示核对失败，稍后重试即可，日志会记录异常类型。
4. 专用联调脚本需要另一个已完成并核对完成的 MuJoCo 实例，避免改动正在使用的会话：

```bash
.venv/bin/python tests/live_ink_trial.py --port 8766
```

脚本依次执行未添笔对照、添加斜线、模型核对、清除并验证画板帧恢复；结果保存在 `.run/piper/ink-live/`。可用 `--port 8767` 指向独立测试实例。单元测试不调用真实模型：

```bash
LLM_API_KEY= .venv/bin/python -m unittest discover -s tests -p test_ink_trial.py -v
```

## 验证

```bash
.venv/bin/python -m unittest discover -s tests -p test_mujoco.py -v
# 另开终端，确保 8766 是空闲的专用仿真实例
.venv/bin/python tests/live_mujoco.py
```

联调脚本会替换该实例的空闲画稿，调用已配置模型并按配置归档。结果在 .run/piper/，包含计划、接触图、按网页刷新频率采样的状态、视觉结论。测试需可用的对话和图像输入能力。使用远程模型时，测试提示及画板会发送至所配置的服务。

## 桌面实时三维窗口与扰动

在图形桌面的第二个终端进入 robot-agent，用带窗口的模式启动 8766 网页服务：

```bash
ROBOT_BACKEND=mujoco MUJOCO_VIEWER=1 .venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8766
```

窗口由 8766 进程自己打开，和正在步进的那台机械臂共用同一套模型：窗口里的关节、纸面墨迹和网页画板同步，约 30 次/秒刷新。窗口启动时已选好笔尖所在的连杆，直接操作即可：

1. **推机械臂**：按住 **Ctrl + 鼠标右键拖动**（平移）或 **Ctrl + 左键拖动**（旋转）。窗口算出扰动力并送进接下来的物理步进，位置伺服会抵抗；待开始、绘制中和完成后都有效。绘制中施力会把笔尖推偏，画板墨迹随之偏移，组末视觉核对可能因此暂停。松开后机械臂回到保持姿态。
2. **纸面添笔**：仍用网页上的「手动添笔」「核对画板」「清除添笔」，叠加笔迹不需要窗口。
3. 想换一个受力点时，先双击目标连杆，再用 Ctrl 拖动。暂停状态（含组间停在断点、等待视觉核对）按设计冻结仿真，拖动不会改变姿态，继续后恢复响应。窗口关闭不影响服务，下次规划时会重新打开。

旧的只读镜像窗口仍保留，只能看不能推：

```bash
.venv/bin/python -m hardware.mujoco.live --port 8766
```

它单独订阅网页状态，不参与动力学，也无法把拖拽回灌给仿真；需要扰动时用上面的 `MUJOCO_VIEWER=1`。直接用 MuJoCo 打开 scene.xml 只能查看独立场景。

## 通过 ROS 2 控制（仿真与真机共用接口）

也可让机器人后端通过 ROS 2 话题/服务控制 MuJoCo 机械臂，接口与 `skill-frame` 的 `Ros2PiperBackend`/`agx_arm_ctrl` 对齐，便于以后替换为真机驱动。ROS 2 Humble 安装在工作区 `/home/zdl/cx/ros2`，详见 [`/home/zdl/cx/ros2/README.md`](/home/zdl/cx/ros2/README.md) 和 [`hardware/ros2/README.md`](../ros2/README.md)。

```bash
# 终端 A：MuJoCo ROS 2 节点
source /home/zdl/cx/ros2/env.sh
ros2 run inksteps_piper_sim piper_sim_node
# 终端 B：Web 服务（使用 ROS 2 的 Python 3.10 环境）
cd /home/zdl/cx/ink-steps/robot-agent
source /home/zdl/cx/ros2/env.sh
ROBOT_BACKEND=ros2 python3 -m uvicorn main:app --host 127.0.0.1 --port 8766
```

标准契约验证：`source /home/zdl/cx/ros2/env.sh && python3 -m inksteps_piper_sim.control_demo`；机器人侧测试：`python3 -m unittest tests.test_ros2_backend -v`。`/sim/*` 服务只用于仿真的逐毫秒同步，接真机时需按 `hardware/ros2/README.md` 换成基于标准接口的后端。
