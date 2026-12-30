# 通过 ROS 2 控制 MuJoCo PiPER（robot-agent 对接）

`robot-agent` 的 `robot.backend` 除 `simulator`、`mujoco` 外新增 `ros2`：

- `simulator`：轻量逻辑画板，无物理；
- `mujoco`：进程内直接调用 MuJoCo（原实现，保持不变）；
- `ros2`：通过 ROS 2 服务控制 `/home/zdl/cx/ros2` 中的 `inksteps_piper_sim` MuJoCo 节点，控制链路只走 ROS 2。

ROS 2 环境、节点参数和话题/服务契约见 [`/home/zdl/cx/ros2/README.md`](/home/zdl/cx/ros2/README.md)。

## 启动步骤

ROS 2 Humble 绑定 Python 3.10，所以 ROS 2 模式使用 `/home/zdl/cx/ros2/venv`，不要用 `robot-agent/.venv`（Python 3.12）。

### 终端 A：启动 MuJoCo 仿真节点

```bash
source /home/zdl/cx/ros2/env.sh
ros2 run inksteps_piper_sim piper_sim_node
```

### 终端 B：启动 Web 服务

```bash
cd /home/zdl/cx/ink-steps/robot-agent
source /home/zdl/cx/ros2/env.sh
ROBOT_BACKEND=ros2 python3 -m uvicorn main:app --host 127.0.0.1 --port 8766
```

访问 http://127.0.0.1:8766 ，流程与 MuJoCo 模式一致：输入指令 → 规划 → 开始画。`ROBOT_BACKEND=ros2` 等价于在 `config.yaml` 设置：

```yaml
robot:
  backend: ros2
```

需要在同一个绘画仿真进程里实时观察/手动控制机械臂时，在终端 A 给节点打开 MuJoCo 交互窗口：

```bash
source /home/zdl/cx/ros2/env.sh
ros2 run inksteps_piper_sim piper_sim_node --ros-args -p viewer:=true
```

在窗口左侧 Control 面板拖动关节滑块即可接管；拖动会自动把网页绘画置为暂停。也可用 `/sim/manual`（`std_srvs/SetBool`）进出接管模式，或向 `/sim/joint_target`（`sensor_msgs/JointState`，`joint1..joint6`）发布实时关节目标角。退出接管后网页可继续或取消当前任务。

### 终端 C：桌面实时三维窗口（可选）

窗口只订阅网页 WebSocket，仍可用 robot-agent 原有 3.12 虚拟环境：

```bash
cd /home/zdl/cx/ink-steps/robot-agent
.venv/bin/python -m hardware.mujoco.live --port 8766
```

网页的 `motion.backend` 仍为 `mujoco`（兼容现有网页的手动添笔与三维窗口），额外带 `motion.transport: "ros2"` 表明控制经由 ROS 2。

## 实现方式

- `hardware/ros2/backend.py`：`Ros2Piper(Simulator)` 同步客户端。每个新画稿构造时通过 `/sim/load` 把笔画装入节点；`control()`、`advance()` 通过 `/sim/control`、`/sim/advance` 推进节点内同一份 MuJoCo 物理；接触产生的像元列表返回后在本进程重绘画板，因此手动添笔、截图、状态查询逻辑保持不变。
- 节点复用 `hardware.mujoco.backend.Piper` 与 `scene.xml`；`hardware/mujoco/backend.py` 只增加了一个向后兼容的 `ink_log` 钩子（默认 `None`，直接 MuJoCo 行为不变），用于把接触像元传给 ROS 2 客户端。
- 暂停时不再调用 `/sim/advance`，节点不推进 MuJoCo 时钟；继续时重新同步断点位置与遥测，与直接 MuJoCo 模式语义一致。
- `Agent()` 选择后端、`Agent.load/redraw` 与 `Session.close` 会在替换或关闭时销毁旧 ROS 2 客户端节点。
- `robot_tools/aio.py` 为 Python 3.10（ROS 2 Humble）提供 `asyncio.timeout` 兼容实现，本机 3.12 直接使用标准库。

## 验证

```bash
source /home/zdl/cx/ros2/env.sh
cd /home/zdl/cx/ink-steps/robot-agent

# 1) ROS 2 后端对照直接 MuJoCo + 暂停恢复 + skill-frame 标准契约演示
python3 -m unittest tests.test_ros2_backend -v

# 2) 20 笔样例连续/暂停恢复对照，输出 .run/pause-check-ros2/summary.json
python3 tests/verify_pause_resume_ros2.py
```

测试会在隔离的 `ROS_DOMAIN_ID` 下自行启动 `piper_sim_node`；无需手动先开节点。在未 source ROS 2 的 `.venv`（Python 3.12）中，该测试自动跳过，`mujoco`/`simulator` 模式的原有测试保持原命令运行。

## 接真机时要改什么

- 标准 `skill-frame` 契约（`/control/move_j|move_p|move_l`、`/feedback/*`、`/enable_agx_arm`、`/move_home`、`/emergency_stop`）已经由 `inksteps_piper_sim` 节点实现并可通过 `python3 -m inksteps_piper_sim.control_demo` 验证；真机驱动（如 `agx_arm_ctrl`）接入后直接替换节点启动命令。
- `/sim/*` 是仿真专用确定性扩展，真机驱动不提供。真实绘画需要新增一个基于标准 `/control/*` + `/feedback/*` 的 `Backend`（参考 `robot_tools/backend.py`、`robot_tools/README.md` 与 `skill-frame` 的 `Ros2PiperBackend`），并完成纸面/笔尖/TCP、限位与急停、以及可选的相机—画板标定。
