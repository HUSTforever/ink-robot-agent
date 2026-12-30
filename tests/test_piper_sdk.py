"""Exercise the installed AgileX SDK. All CAN traffic stays in memory."""
import asyncio
import importlib.util
from math import degrees, radians
import struct
import unittest
from unittest.mock import patch

from core.agent import Agent
from providers.visual import Verdict
from settings import Robot, config


@unittest.skipUnless(importlib.util.find_spec('piper_sdk') and importlib.util.find_spec('mujoco'),
                     'requires hardware/piper_sdk/requirements.txt')
class SdkTests(unittest.TestCase):
    def agent(self):
        with patch.object(config.robot, 'backend', 'piper_sdk_sim'):
            agent = Agent()
        self.addCleanup(lambda: agent.sim.close())
        return agent

    def test_reloading_sample_releases_old_virtual_channel(self):
        from can import CanOperationError
        from core.session import Session
        session = Session(None, agent=self.agent())
        self.addCleanup(lambda: asyncio.run(session.close()))
        old = session.agent.sim.link
        session.load_key('sample')
        self.assertNotEqual(old.channel, session.agent.sim.link.channel)
        with self.assertRaises(CanOperationError):
            old.arm.recv(0)

    def test_backend_selection_and_feedback(self):
        agent = self.agent()
        self.assertEqual(Robot(backend='piper_sdk_sim').backend, 'piper_sdk_sim')
        agent.command('start')
        self.assertEqual(agent.sim.telemetry()['command_frames'], 0)
        agent.visual.apply(Verdict(action='draw_group', observation='一致'))
        list(agent.advance(80))
        status = agent.status(include_robot=True)['robot']
        self.assertEqual(status['transport'], 'piper_sdk_virtual')
        self.assertEqual(status['command_frames'], 240)
        self.assertEqual(status['feedback_frames'], 240)
        for q, measured in zip(status['joints'], agent.sim.data.qpos, strict=True):
            self.assertLessEqual(abs(degrees(q-measured)), .000501)
        agent.command('pause')
        frozen = agent.sim.telemetry()
        list(agent.advance(1000))
        self.assertEqual(agent.sim.telemetry(), frozen)
        agent.command('resume')
        agent.visual.apply(Verdict(action='draw_group', observation='一致'))
        list(agent.advance(1))
        self.assertEqual(agent.sim.telemetry()['command_frames'], 243)
        agent.command('cancel')
        list(agent.advance(100))
        self.assertEqual(agent.sim.telemetry()['command_frames'], 243)

    def test_signed_angles_and_frame_order(self):
        from can.interfaces.virtual import VirtualBus
        link = self.agent().sim.link
        angles = [radians(x) for x in (10, 90, -45, 5.0004, 20, -3)]
        with VirtualBus(channel=link.channel) as peer:
            received = link.command(angles)
            frames = [peer.recv(0) for _ in range(3)]
            self.assertEqual([m.arbitration_id for m in frames], [0x155, 0x156, 0x157])
            self.assertEqual([struct.unpack('>ii', m.data) for m in frames],
                             [(10000, 90000), (-45000, 5000), (20000, -3000)])
            self.assertAlmostEqual(degrees(received[3]), 5)
            self.assertIsNone(peer.recv(0))

    def test_unexpected_frame_stops_before_motion(self):
        from can import Message
        from can.interfaces.virtual import VirtualBus
        agent = self.agent()
        agent.command('start')
        agent.visual.apply(Verdict(action='draw_group', observation='一致'))
        with VirtualBus(channel=agent.sim.link.channel) as peer:
            peer.send(Message(arbitration_id=0x157, data=bytes(8), is_extended_id=False))
            self.assertEqual(list(agent.advance(40)), [])
        self.assertTrue(agent.sim.fault)
        self.assertEqual(agent.sim.state, 'paused')
        self.assertEqual(agent.sim.data.time, 0)

    def test_passive_probe_needs_complete_feedback_and_sends_nothing(self):
        from can import Message
        from can.interfaces.virtual import VirtualBus
        from hardware.piper_sdk.probe import read_joints
        with VirtualBus('probe') as peer, VirtualBus('probe') as receiver:
            for i, pair in enumerate([(1000, 90000), (-45000, 5000), (20000, -3000)]):
                peer.send(Message(arbitration_id=0x2A5+i, data=struct.pack('>ii', *pair),
                                  is_extended_id=False))
            angles = read_joints(receiver, timeout=.2)
            self.assertEqual([round(degrees(q), 3) for q in angles], [1, 90, -45, 5, 20, -3])
            peer.send(Message(arbitration_id=0x2A5, data=bytes(8), is_extended_id=False))
            with self.assertRaises(TimeoutError):
                read_joints(receiver, timeout=.01)
            self.assertIsNone(peer.recv(0))
