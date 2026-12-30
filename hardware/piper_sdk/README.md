# 松灵 PiPER SDK 接入测试

`piper_sdk_sim` 在 Linux 进程内使用[松灵官方 SDK](https://github.com/agilexrobotics/piper_sdk) 和 python-can 的 VirtualBus。它直接在 MuJoCo 仿真中运行，无需启动 ROS 2。默认画板配置保持不变。

## 复现

从 robot-agent 目录运行。使用项目已有的 Python 3.12 环境和 InkSteps V12 数据。

```bash
.venv/bin/python -m pip install -r hardware/piper_sdk/requirements.txt
LLM_API_KEY= .venv/bin/python -m unittest discover -s tests -p test_piper_sdk.py -v
LLM_API_KEY= .venv/bin/python tests/verify_lifecycle_mujoco.py --sdk
```

最后一条命令对圆窗小屋 PNG 做真实 CPU 推理，视觉复核使用离线批准替身。首次绘制作暂停、继续和取消测试，第二次完整绘制 20 笔，核对每笔、组末、完成事件及指令和反馈帧计数。查看 `.run/piper-sdk-check/summary.json` 和同目录画板截图。省略 `--sdk` 可运行原来的 MuJoCo 测试作为对照。

## 通过网页试用

```bash
./run.sh ink
ROBOT_BACKEND=piper_sdk_sim .venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8768
```

打开 http://127.0.0.1:8768 ，加载示例画稿后开始绘制。网页沿用项目配置的视觉模型，使用远端模型会发送画板截图。访问 `/api/status?include_robot=true` 查看 `robot.transport=piper_sdk_virtual`、`command_frames` 和 `feedback_frames`。关节角使用弧度，开始运动后来自 SDK 解码的仿真反馈。

## 测试边界

1. 每个任务独占随机命名的内存通道。SDK 关闭 CAN 自动初始化，只创建 virtual 接口。仿真没有物理 CAN 发送路径。
2. 每个仿真步将六轴逆解从弧度转换为千分之一度，调用 `C_PiperInterface_V2.JointCtrl`。虚拟设备读取 0x155、0x156、0x157，校验帧序和数值，再用收到的量化关节目标驱动 MuJoCo。
3. 虚拟设备将 MuJoCo 实际关节位置打包为 0x2A5、0x2A6、0x2A7。SDK 使用 `ParseCANFrame` 和 `GetArmJointMsgs` 还原关节反馈。收发不一致会暂停并报告故障。
4. 仿真按 1 ms 步长执行。虚拟 CAN 不模拟物理总线仲裁、带宽或真机控制器。帧数和仿真时间不能作为真机控制频率或制动性能的依据。轨迹、逆解、接触和抬笔检查沿用项目实现。

## 只读检查现有 CAN 接口

```bash
.venv/bin/python -m hardware.piper_sdk.probe --channel can0
```

将 can0 换成主机上已有的接口名。命令只监听标准关节反馈，使用 SDK 协议解析器输出六轴弧度值。要求按顺序在 100 ms 内收齐一组，最多等 2 秒。接口不存在或超时会返回非零退出码。工具不配置总线、不使能机械臂、不发送运动指令。收到数据仅能说明关节反馈可读，尚未验证实体设备运控。
