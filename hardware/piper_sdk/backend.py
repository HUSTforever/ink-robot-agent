"""PiPER SDK protocol in the MuJoCo execution path. No hardware control."""
import numpy as np
from can import CanError

from hardware.mujoco.backend import Piper
from .link import VirtualLink


class SdkPiper(Piper):
    def __init__(self, strokes):
        super().__init__(strokes)
        self.link = VirtualLink()

    def reset_motion(self):
        super().reset_motion()
        self.previous_command = self.ref.qpos.copy()
        self.measured = self.data.qpos.tolist()
        if hasattr(self, 'link'):
            self.link.command_frames = self.link.feedback_frames = 0

    def joint_control(self, q, prev):
        # Use the quantized targets for both position and velocity feedforward.
        target = np.asarray(self.link.command(q))
        super().joint_control(target, self.previous_command)
        self.previous_command = target

    def step(self, xyz):
        try:
            super().step(xyz)
            self.measured = self.link.feedback(self.data.qpos)
        except CanError as exc:
            raise RuntimeError(f'PiPER 虚拟 CAN 通信失败：{exc}') from exc

    def telemetry(self):
        status = super().telemetry()
        status.update(transport='piper_sdk_virtual', joints=self.measured.copy(),
                      command_frames=self.link.command_frames, feedback_frames=self.link.feedback_frames)
        return status

    def close(self):
        super().close()
        self.link.close()
