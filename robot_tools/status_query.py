"""Options shared by the model tool and read-only client requests."""
from pydantic import BaseModel, ConfigDict


class StatusQuery(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    include_image: bool = False
    include_robot: bool = False
    include_plan: bool = False


def describe(data):
    """Keep images and raw trajectories out of conversation history."""
    parts = [f"「{data['title']}」已画 {data['index']}/{data['total']} 笔。"]
    if 'robot' in data:
        robot = data['robot']
        if robot is None:
            parts.append('当前执行器没有关节和笔尖遥测。')
        else:
            joints = '、'.join(f'{v:.5f}' for v in robot['joints'])
            tcp = '、'.join(f'{v:.5f}' for v in robot['tcp'])
            parts.append(f"仿真时间 {robot['seconds']} 秒，J1–J6（rad）为 {joints}，笔尖 XYZ（m）为 {tcp}。")
            if robot['fault']:
                parts.append(f"仿真故障：{robot['fault']}。")
    if 'vision' in data:
        parts.append('已获取当前画板快照。' if data['vision']['current_image'] else '当前还没有实际画板快照。')
    if 'plan' in data:
        parts.append(f"还有 {data['total']-data['index']} 笔未完成。")
    return ''.join(parts)
