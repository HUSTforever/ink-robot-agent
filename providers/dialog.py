"""通用交互模型网关与本地快路径。

对话请求使用文字、语义大纲和工具定义。视觉控制器单独通过同一个
OpenAI 兼容接口发送预期图和实时画板截图。运动坐标仅在执行端使用。
"""
import json
import os
import re
from pathlib import Path

import httpx

from capabilities.drawing.sketch import Sketch, offline_sketch
from providers import skills, memory_tools
from robot_tools.interrupt import interrupt_action
from settings import config
from robot_tools.status_query import StatusQuery

KEY = config.key.get_secret_value()
MODEL = config.model.name
PROMPT = (Path(__file__).resolve().parents[1]/'skills/teaching.md').read_text()

# 统一后模型可见的核心工具；旧动作名只保留给本地规则与兼容层。
DRAW_ACTIONS = dict(
    start='开始绘制当前画稿；暂停中则继续',
    pause='暂停当前绘制',
    resume='继续被暂停的绘制',
    cancel='停止并取消当前绘制',
    draw_all='关闭逐组停顿，一次画完当前画稿',
    stroke='只画当前一笔，完成后暂停',
    step='开启逐组教学并画到下一组结束',
    teach='开启逐组教学，每画完一组等待',
    auto='关闭逐组停顿，连续绘制',
    faster='加快画笔速度',
    slower='减慢画笔速度',
)
CORE_TOOLS = dict(
    draw_control='控制当前画笔：开始、暂停、继续、取消、一次画完、逐组教学、调速',
    state='查看当前绘画状态、进度和语义大纲',
    redraw='清除当前进度和技能状态，重新规划当前画稿',
)
# 旧动作名仍可被本地解析器、旧 Dify 调用和兼容端点接受，但不再出现在模型提示中。
LEGACY_TOOLS = dict(
    start='开始或继续绘制当前画稿', stop='停止并取消当前绘制',
    finish='跳过停顿，一次画完当前画稿', pause='暂停', resume='继续',
    cancel='取消', faster='加快', slower='减慢', teach='每组后等待',
    stroke='只画当前一笔，完成后暂停',
    step='开启逐组教学并画到下一组结束', auto='连续画', status='进度',
)
TOOLS = {**LEGACY_TOOLS, **CORE_TOOLS}
RULES = dict(pause='暂停|等一下|等等|停一下|停|先停下?', resume='继续|接着画|恢复',
             cancel='取消|结束绘画|停止绘画',
             redraw='重新画|重新规划|重新开始|重新开始画|清空重画',
             start='开始|开始画|从头画|重画|再画一次',
             faster='快一?点|加速', slower='慢一?点|减速', teach='教学模式',
             stroke='只画一笔|画一笔|下一笔',
             step='画第一步|画第?一?步|只画第一步|先画第一步|只画一步|画一步|'
                  '一步一步画|一步步画|一步一步来|分步画|单步画|单步',
             auto='自动模式|连续画',
             finish='全部(?:都)?画完|全部画出来|全部画好|全部画|一口气画完|直接画完|画到底|'
                    '把剩下的(?:都)?画完|剩下的(?:都)?画完|全都画完',
             status='进度|画到哪了|画到哪里了|现在画什么|画完了吗')

SKETCH_GUIDE = '''画布 360×360，左上角为原点，x 向右增大，y 向下增大。坐标和圆半径都是整数，每个数字和圆外沿都必须在 8 至 352 以内（小圆半径至少 8）。shapes 为 1 至 32 个一维整数数组；长度为 3 的数组只能是圆 [圆心x,圆心y,半径]；其余为偶数长度、4 至 48 个数字的折线 [x1,y1,x2,y2,...]，闭合时重复首点。每个图形只出现一次，禁止重复坐标数组，不要用重复圆堆叠。
作画时只保留最有辨识度的特征。用连续折线表达轮廓与尖角，点睛处用小圆，避免大圆互相穿插。一般使用 3 至 14 个图形。输出前检查每个部件的位置、尺寸和连接关系，尤其是用户要求的配饰。以下仅为 shapes 构图参考，根据用户指定的特征调整：
小猫头像（尖耳轮廓、双眼、鼻子、嘴和两侧胡须）可用 [[70,130,62,38,133,84,227,84,298,38,290,130,304,177,268,216,222,230,138,230,92,216,56,177,70,130],[129,141,11],[231,141,11],[166,170,194,170,180,182,166,170],[155,193,170,192,180,182,190,192,205,193],[118,172,25,158],[118,184,26,202],[242,172,335,158],[242,184,334,202]]。需要围巾时，在头下方加一圈窄长领巾和一条垂下来的尾巾。
小鱼（鱼身、尾巴、眼睛、鳃）可用 [[48,180,110,113,190,108,264,180,190,252,110,247,48,180],[264,180,322,126,322,234,264,180],[104,164,10],[135,131,152,180,135,228]]。
小屋可用 [[40,155,180,48,320,155,40,155],[68,155,68,305,292,305,292,155],[158,305,158,222,202,222,202,305],[115,201,20],[245,201,20]]。
太阳（圆脸加八条短光芒）可用 [[180,180,62],[180,112,180,78],[248,180,282,180],[180,248,180,282],[112,180,78,180],[226,134,250,110],[226,226,250,250],[134,226,110,250],[134,134,110,110]]。'''


def _env(*names):
    return next((os.environ[name] for name in names if os.environ.get(name)), None)


def _url():
    return _env('LLM_URL', 'CHAT_URL', 'MODEL_URL') or config.model.url


def _model():
    return _env('LLM_MODEL', 'DEEPSEEK_MODEL', 'MODEL_NAME') or MODEL


def _local_url(url):
    try:
        host = (httpx.URL(url).host or '').lower()
    except ValueError:
        return False
    return host in ('localhost', '127.0.0.1', '::1', '[::1]')


def available():
    """本地模型网关是否可用：有密钥，或 URL 指向本机 OpenAI 兼容服务。"""
    return bool(KEY) or _local_url(_url())


def fastpath(text, skill=None, *, visual=False):
    """本地快路径：短指令、技能触发词、离线示例，不经过通用模型。"""
    interrupt = interrupt_action(text, visual=visual)
    if interrupt:
        if skill:
            for tool in skill.tools:
                if tool.action == interrupt:
                    return tool.name
        return interrupt
    if re.fullmatch(r'(?:请|开始|帮我)?(?:视觉绘画|视觉画完|自主绘画|自主画完|自动绘画|自动画完)[吧。！! ]*', text.strip()):
        return 'visual'
    if _tool_allowed('state', skill):
        query = text.strip().rstrip('。？?！!')
        if re.fullmatch(r'(?:查看|获取|看看)?(?:当前|实时)?(?:机器人|机械臂)?(?:关节位置|关节角度|笔尖位置)', query):
            return StatusQuery(include_robot=True)
        if re.fullmatch(r'(?:查看|获取|看看)?(?:当前|实时)?(?:画板)?快照(?:和关节位置)?', query):
            return StatusQuery(include_image=True, include_robot='关节' in query)
    action = local(text, skill)
    if action:
        return action
    stripped = (text or '').strip()
    if stripped.startswith('示例'):
        sketch = offline_sketch('画' + stripped[2:])
        if sketch:
            return sketch
    if not available():
        # 模型网关不可用时，独立网页和 Dify 都落到同一套离线图形。
        sketch = offline_sketch(stripped)
        if sketch:
            return sketch
    return None


def local(text, skill=None):
    if re.search('不要|别|不用|不想|不能|不需要', text):
        return None
    if re.fullmatch(r'(?:我)?(?:跟不上|太快)(?:了)?[，, ]*(?:能)?慢一点吗?[？?。]*', text):
        return 'slower'
    if '不' in text:
        return None
    if skill:
        for name, rule in skill.local.items():
            if re.fullmatch(r'(?:请|帮我|先|麻烦你|等一下，先)?(?:'+rule+r')(?:画|绘画|一下)?[吧啊呀啦了。！？，!?. ]*', text.strip()):
                return name
    for name, rule in RULES.items():
        if re.fullmatch(r'(?:请|帮我|先|麻烦你|等一下，先)?(?:'+rule+r')(?:画|绘画|一下)?[吧啊呀啦了。！？，!?. ]*', text.strip()):
            return name
    return skills.match(text)


def _draw_action(action):
    return 'finish' if action == 'draw_all' else action


def _allowed_tools(skill):
    if not skill or not skill.allowed_tools:
        return None
    return set(skill.allowed_tools) | {tool.name for tool in skill.tools} | {'use_skill'}


def _canonical_name(name):
    if name in ('sketch', 'use_skill', 'draw_control', 'redraw', 'state'):
        return name
    if name == 'status':
        return 'state'
    if name in DRAW_ACTIONS or name in LEGACY_TOOLS:
        return 'draw_control'
    return name


def _tool_allowed(name, skill):
    allowed = _allowed_tools(skill)
    if allowed is None:
        return True
    if name == 'use_skill' or (skill and skill.has_tool(name)):
        return True
    return _canonical_name(name) in allowed


def decode(msg, skill=None):
    calls = msg.get('tool_calls') or []
    if not calls:
        return None, str(msg.get('content') or '请再说一次。')[:350]
    if len(calls) != 1:
        raise ValueError('每次只允许一个工具')
    if not isinstance(calls[0], dict) or not isinstance(calls[0].get('function'), dict):
        raise ValueError('无效指令')
    f = calls[0]['function']
    name = f.get('name')
    args = f.get('arguments') or '{}'
    if name == 'sketch':
        if not _tool_allowed(name, skill):
            raise ValueError('当前技能不允许这个工具')
        return None, Sketch.model_validate_json(args)
    if not isinstance(name, str):
        raise ValueError('无效指令')
    if not _tool_allowed(name, skill):
        raise ValueError('当前技能不允许这个工具')
    data = json.loads(args)
    if not isinstance(data, dict):
        raise ValueError('无效参数')
    if name == 'use_skill':
        if set(data) != {'name'} or not isinstance(data['name'], str):
            raise ValueError('无效技能')
        skill_name = data['name'].strip()
        if skill_name.lower() in ('', 'off', 'exit', 'none'):
            return 'skill:off', ''
        target = skills.by_name(skill_name)
        if not target:
            raise ValueError('未知技能')
        return 'skill:' + target.name, ''
    if name == 'draw_control':
        if set(data) != {'action'} or data['action'] not in DRAW_ACTIONS:
            raise ValueError('无效画笔动作')
        return _draw_action(data['action']), ''
    if name in ('state', 'status') and data:
        return 'state', StatusQuery.model_validate(data)
    if name in ('state', 'redraw') and data == {}:
        return name, ''
    if name in TOOLS or (skill and skill.has_tool(name)):
        if data != {}:
            raise ValueError('无效指令')
        return name, ''
    raise ValueError('无效指令')


def valid_action(action, skill=None):
    """Whitelist local/UI/Dify actions without eagerly loading every skill tool file."""
    if not isinstance(action, str):
        return False
    if action in ('pause', 'cancel', 'visual'):
        return True
    if action == 'draw_control':
        return False
    if action == 'skill:off':
        return True
    if action.startswith('skill:'):
        return bool(skills.get(action[6:]))
    if skill and skill.has_tool(action):
        return True
    if skill and skill.allowed_tools:
        return _canonical_name(action) in (_allowed_tools(skill) or set())
    return action in TOOLS or action in DRAW_ACTIONS


async def complete(messages, **options):
    url = _url()
    host = httpx.URL(url).host
    bypass = ','.join(filter(None, (os.getenv('no_proxy'), os.getenv('NO_PROXY')))).replace('[', '').replace(']', '')
    names = [item.strip().lower() for item in bypass.split(',') if item.strip()]
    use_proxy = host and not _local_url(url) and not any(name == '*' or host == name.lstrip('.')
                                 or host.endswith('.' + name.lstrip('.')) for name in names)
    key = 'https' if url.startswith('https://') else 'http'
    proxy = (os.getenv(key+'_proxy') or os.getenv(key.upper()+'_PROXY')
             or os.getenv('all_proxy') or os.getenv('ALL_PROXY')) if use_proxy else None
    headers = {'Authorization': 'Bearer ' + KEY} if KEY else {}
    async with httpx.AsyncClient(timeout=config.model.timeout, trust_env=False, proxy=proxy) as client:
        res = await client.post(url, headers=headers,
            json=dict(model=_model(), messages=messages, **options))
        res.raise_for_status()
        return res.json()['choices'][0]['message']


def _tool(name, description, parameters=None):
    return dict(type='function', function=dict(
        name=name, description=description,
        parameters=parameters or dict(type='object', properties={})))


def _draw_tool():
    return _tool(
        'draw_control',
        '控制当前画笔。动作：' + '；'.join(f'{name}={desc}' for name, desc in DRAW_ACTIONS.items()),
        dict(type='object',
             properties={'action': dict(type='string', enum=list(DRAW_ACTIONS))},
             required=['action'], additionalProperties=False))


def intent_payload(text, context, history, skill=None, wiki=None):
    """统一模型可见工具 schema；独立网页、Dify 与测试都使用这一套。"""
    tools = [_draw_tool(),
             _tool('state', CORE_TOOLS['state'], StatusQuery.model_json_schema()),
             _tool('redraw', CORE_TOOLS['redraw'])]
    if skill:
        tools.extend(skill.schema())
    tools.append(_tool('sketch', '根据新绘画需求生成简笔画，交给 InkSteps 规划，等待确认。',
                       Sketch.model_json_schema()))
    names = ', '.join(f'{item.name}({item.title})' for item in skills.all())
    if names:
        tools.append(_tool(
            'use_skill',
            f'启用技能包，name 传技能 id 或标题；传 off 退出当前技能包。可用：{names}',
            dict(type='object', properties={'name': dict(type='string')}, required=['name'])))
    if wiki:
        for name, (key, description) in memory_tools.TOOLS.items():
            tools.append(_tool(name, description, dict(
                type='object', properties={key: dict(type='string', maxLength=160)},
                required=[key], additionalProperties=False)))
    allowed = _allowed_tools(skill)
    if allowed is not None:
        tools = [tool for tool in tools if tool['function']['name'] in allowed]
    prompt = PROMPT + '\n\n' + SKETCH_GUIDE
    if names:
        prompt += '\n\n可用技能包（Anthropic SKILL.md，按需加载；用 use_skill 启用）：'
        prompt += '\n' + '\n'.join(
            f'- {item.name}（{item.title}）：{item.description}' for item in skills.all())
    if skill:
        prompt += f'\n\n【当前技能包：{skill.title}（{skill.name}）】\n{skill.body}'
    if allowed is not None:
        prompt += '\n\n当前技能通过 allowed-tools 限制工具，只允许：' + '、'.join(sorted(allowed)) + '。'
    messages = [dict(role='system', content=prompt + json.dumps(context, ensure_ascii=False)),
                *history[-8:], dict(role='user', content=text)]
    return dict(messages=messages, tools=tools)


async def model_turn(text, context, history, skill=None, wiki=None, current=None):
    if not config.memory.allow_remote and not _local_url(_url()):
        wiki = None
    payload = intent_payload(text, context, history, skill, wiki)
    return await memory_tools.run(complete, payload, wiki, current)


async def chat(text, context, history, skill=None, wiki=None, current=None):
    if not available():
        return None, offline_sketch(text) or '本地可以画小猫、太阳、小屋、小鱼和花，也可以上传 PNG。'
    return decode(await model_turn(text, context, history, skill, wiki, current), skill)


async def narrate(report):
    """可选云端/网关增强讲解。默认不调用；本地讲解优先使用 trace 的 text。"""
    messages = [
        dict(role='system', content=(
            '你是小墨。根据虚拟机器人回执，用一句简短中文和学画人互动。'
            'completed_part 刚画完，part 为当前部件。连续绘制时参考 hint 讲解下一步，'
            '暂停时提示说“继续”，全部完成时祝贺。只使用回执事实，不预测进度。')),
        dict(role='user', content=json.dumps(report, ensure_ascii=False)),
    ]
    msg = await complete(messages)
    return (msg.get('content') or '').strip()[:120]
