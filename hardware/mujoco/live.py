"""Read-only MuJoCo desktop view of the web session. No dynamics or commands."""
import argparse
import base64
import io
import json
import time
from pathlib import Path
from xml.etree import ElementTree as ET

import mujoco as mj
import numpy as np
from PIL import Image
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

from .backend import SCALE


def display_model():
    path = Path(__file__).with_name('scene.xml')
    root = ET.parse(path).getroot()
    compiler = root.find('compiler')
    compiler.set('meshdir', str((path.parent/compiler.get('meshdir')).resolve()))
    asset = root.find('asset')
    ET.SubElement(asset, 'texture', name='ink', type='2d', builtin='flat',
                  width='360', height='360', rgb1='1 1 1')
    ET.SubElement(asset, 'material', name='ink', texture='ink', rgba='.99 .99 .97 1')
    paper = root.find(".//geom[@name='paper']")
    x, y, z = map(float, paper.get('pos').split())
    top = z + float(paper.get('size').split()[2])
    half = SCALE*180
    ET.SubElement(root.find('worldbody'), 'geom', name='drawing', type='box',
                  pos=f'{x} {y} {top+.000025}', size=f'{half} {half} .000025',
                  material='ink', contype='0', conaffinity='0')
    m = mj.MjModel.from_xml_string(ET.tostring(root, encoding='unicode'))
    m.geom_size[m.geom_type == mj.mjtGeom.mjGEOM_PLANE, :2] = 10
    m.vis.headlight.ambient[:] = .48
    m.vis.headlight.diffuse[:] = .48
    return m


def paint(m, url):
    tex = m.tex_data.reshape(360, 360, 3)
    tex[:] = 255
    if url:
        raw = base64.b64decode(url.split(',', 1)[1])
        with Image.open(io.BytesIO(raw)) as image:
            ink = np.asarray(image.convert('L')) < 128
        tex[ink] = [17, 52, 129]


def update(m, d, msg):
    motion = msg['motion']
    d.qpos[:] = motion['joints']
    d.ctrl[:] = d.qpos
    d.time = motion['seconds']
    mj.mj_forward(m, d)
    phase = (msg.get('visual') or {}).get('phase', msg['state'])
    if msg.get('planning'):
        phase = 'planning'
    return (f"PiPER   /   {phase.upper()}\n"
            f"Strokes    {msg['index']} / {msg['total']}\n"
            f"Time        {d.time:.2f} s\n"
            f"Force       {motion['normal_n']:.2f} N")


def main():
    import mujoco.viewer as viewer
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=8766)
    args = parser.parse_args()
    m = display_model()
    d = mj.MjData(m)
    mj.mj_resetDataKeyframe(m, d, 0)
    mj.mj_forward(m, d)
    previous = None
    with viewer.launch_passive(m, d, show_left_ui=False, show_right_ui=False) as view:
        with view.lock():
            view.cam.lookat[:] = (.18, 0, .16)
            view.cam.distance, view.cam.elevation, view.cam.azimuth = .92, -39, 108
            view.opt.geomgroup[3] = 0
        while view.is_running():
            try:
                with connect(f'ws://127.0.0.1:{args.port}/ws', open_timeout=2,
                             close_timeout=1, max_size=32 << 20) as ws:
                    while view.is_running():
                        try:
                            msg = json.loads(ws.recv(timeout=.25))
                        except TimeoutError:
                            continue
                        if msg.get('type') not in ('plan', 'tick'):
                            continue
                        if (msg.get('motion') or {}).get('backend') != 'mujoco':
                            raise SystemExit('该端口未启用 MuJoCo，请连接 PiPER 仿真服务。')
                        frame = msg.get('frame')
                        with view.lock():
                            status = update(m, d, msg)
                            if frame != previous:
                                paint(m, frame)
                        if frame != previous:
                            view.update_texture(m.texture('ink').id)
                            previous = frame
                        view.set_texts((mj.mjtFont.mjFONT_NORMAL, None, status, ''))
                        view.sync()
            except (OSError, ConnectionClosed, TimeoutError):
                view.set_texts((mj.mjtFont.mjFONT_NORMAL, None, 'Disconnected - retrying', ''))
                time.sleep(1)


if __name__ == '__main__':
    main()
