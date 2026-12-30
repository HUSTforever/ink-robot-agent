"""Listen for one complete PiPER joint feedback cycle on an existing CAN interface."""
import argparse
import json
from math import radians
from time import monotonic

import can
from piper_sdk import C_PiperParserV2, PiperMessage

from .link import FEEDBACK, valid_frame


def read_joints(bus, *, timeout=2.0):
    parser, msg = C_PiperParserV2(), PiperMessage()
    deadline = monotonic() + timeout
    started = 0.0
    index = 0
    while (remaining := deadline - monotonic()) > 0:
        frame = bus.recv(remaining)
        if frame is None:
            break
        if frame.arbitration_id not in FEEDBACK:
            continue
        if frame.arbitration_id == FEEDBACK[0]:
            index = 0
            started = monotonic()
        if (not valid_frame(frame) or frame.arbitration_id != FEEDBACK[index]
                or monotonic() - started > .1 or not parser.DecodeMessage(frame, msg)):
            index = 0
            continue
        index += 1
        if index == len(FEEDBACK):
            return [radians(getattr(msg.arm_joint_feedback, f'joint_{i}') / 1000) for i in range(1, 7)]
    raise TimeoutError('未收到完整的 PiPER 六轴关节反馈')


def main():
    args = argparse.ArgumentParser(description='只读 PiPER 关节反馈，不发送指令，不配置设备')
    args.add_argument('--channel', required=True)
    channel = args.parse_args().channel
    filters = [dict(can_id=n, can_mask=0x7FF, extended=False) for n in FEEDBACK]
    try:
        with can.Bus(interface='socketcan', channel=channel, can_filters=filters, ignore_config=True) as bus:
            print(json.dumps(dict(channel=channel, joints=read_joints(bus), units='rad')))
    except (OSError, can.CanError) as error:
        args.exit(1, f'{channel} 只读检查失败，{error}\n')


if __name__ == '__main__':
    main()
