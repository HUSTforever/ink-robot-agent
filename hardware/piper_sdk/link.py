"""JointCtrl on two Linux python-can virtual endpoints. Never open SocketCAN here."""
from math import degrees, radians, isfinite
from struct import pack, unpack
from uuid import uuid4
from weakref import WeakValueDictionary

from can import Message
from can.interfaces.virtual import VirtualBus
from piper_sdk import C_PiperInterface_V2

COMMAND = (0x155, 0x156, 0x157)
FEEDBACK = (0x2A5, 0x2A6, 0x2A7)


class _VirtualInterface(C_PiperInterface_V2):
    # 0.6.2 keeps one SDK instance per CAN name. Don't pin finished sessions.
    _instances = WeakValueDictionary()


def millidegrees(joints):
    if len(joints) != 6 or not all(isfinite(q) for q in joints):
        raise ValueError('PiPER 需要六个有限关节角')
    return tuple(round(degrees(q) * 1000) for q in joints)


def valid_frame(frame):
    return (frame is not None and not frame.is_extended_id and not frame.is_fd
            and not frame.is_error_frame and not frame.is_remote_frame
            and frame.dlc == len(frame.data) == 8)


def receive(bus, expected):
    frame = bus.recv(0)
    if not valid_frame(frame) or frame.arbitration_id != expected:
        raise RuntimeError(f'PiPER 虚拟 CAN 帧缺失或顺序错误，预期 {expected:#x}')
    return frame


class VirtualLink:
    def __init__(self):
        self.channel = 'inksteps-' + uuid4().hex
        self.sdk = _VirtualInterface(self.channel, judge_flag=False, can_auto_init=False)
        self.sdk.CreateCanBus(self.channel, bustype='virtual', judge_flag=False)
        port = self.sdk.GetCanBus()
        self.host, self.arm = port.send_bus, port.recv_bus
        if self.host is self.arm or not all(isinstance(bus, VirtualBus) for bus in (self.host, self.arm)):
            port.Close()
            raise RuntimeError('PiPER SDK 仿真需要两个独立的虚拟 CAN 端点')
        self.command_frames = self.feedback_frames = 0

    def command(self, joints):
        target = millidegrees(joints)
        self.sdk.JointCtrl(*target)
        received = []
        for can_id in COMMAND:
            received.extend(unpack('>ii', receive(self.arm, can_id).data))
        if tuple(received) != target:
            raise RuntimeError('PiPER SDK 关节指令回读不一致')
        self.command_frames += 3
        return [radians(v / 1000) for v in received]

    def feedback(self, measured):
        # Emulate the device with the physical simulator's measured joint positions.
        values = millidegrees(measured)
        for index, can_id in enumerate(FEEDBACK):
            data = pack('>ii', values[2*index], values[2*index+1])
            self.arm.send(Message(arbitration_id=can_id, is_extended_id=False, data=data))
            self.sdk.ParseCANFrame(receive(self.host, can_id))
        state = self.sdk.GetArmJointMsgs().joint_state
        joints = tuple(getattr(state, f'joint_{i}') for i in range(1, 7))
        if joints != values:
            raise RuntimeError('PiPER SDK 关节反馈解析不一致')
        self.feedback_frames += 3
        return [radians(v / 1000) for v in joints]

    def close(self):
        self.sdk.GetCanBus().Close()
