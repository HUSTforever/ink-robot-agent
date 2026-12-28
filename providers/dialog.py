import json
import os
import re
from pathlib import Path

import httpx

from settings import config

KEY = config.key.get_secret_value()
MODEL = config.model.name
PROMPT = (Path(__file__).resolve().parents[1]/'skills/teaching.md').read_text()
TOOLS = dict(start='从头绘制当前画稿', pause='暂停', resume='继续', cancel='取消',
             faster='加快', slower='减慢', teach='每组后等待', auto='连续画', status='进度')
RULES = dict(pause='暂停|等一下|等等|停一下|停|先停下?', resume='继续|接着画|恢复',
             cancel='取消|结束绘画|停止绘画', start='开始|开始画|画小房子|画小屋|重画|再画一次',
             faster='快一?点|加速', slower='慢一?点|减速', teach='教学模式|一步一步画',
             auto='自动模式|连续画', status='进度|画到哪了|画到哪里了|现在画什么|画完了吗')


def local(text):
    if re.search('不要|别|不用|不想|不能|不需要', text):
        return None
    if re.fullmatch(r'(?:我)?(?:跟不上|太快)(?:了)?[，, ]*(?:能)?慢一点吗?[？?。]*',text):
        return 'slower'
    if '不' in text:
        return None
    for name, rule in RULES.items():
        if re.fullmatch(r'(?:请|帮我|先|麻烦你|等一下，先)?(?:'+rule+r')(?:画|绘画|一下)?[吧啊呀啦了。！？，!?. ]*', text.strip()):
            return name


def decode(msg):
    calls = msg.get('tool_calls') or []
    if not calls:
        return None, str(msg.get('content') or '请再说一次。')[:350]
    f = calls[0]['function']
    if len(calls)!=1 or f['name'] not in TOOLS or json.loads(f['arguments']) != {}:
        raise ValueError('无效指令')
    return f['name'], ''


async def chat(text, context, history):
    if not KEY:
        return None, '本地模式支持“开始画”“暂停”“继续”“快一点”和“画到哪了”。换画稿请上传 PNG。'
    tools = [dict(type='function',function=dict(name=k,description=v,
             parameters=dict(type='object',properties={}))) for k,v in TOOLS.items()]
    messages = [dict(role='system',content=PROMPT + json.dumps(context,ensure_ascii=False)),
                *history[-8:],dict(role='user',content=text)]
    async with httpx.AsyncClient(timeout=config.model.timeout) as client:
        res = await client.post(os.getenv('CHAT_URL',config.model.url),
            headers={'Authorization':'Bearer '+KEY},
            json=dict(model=MODEL,messages=messages,tools=tools))
        res.raise_for_status()
        return decode(res.json()['choices'][0]['message'])
