"""Manage only this project's own Linux services."""
import argparse
import asyncio
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from urllib.request import build_opener, ProxyHandler

ROOT = Path(__file__).resolve().parent
RUN = ROOT/'.run'


def identity(pid):
    path = Path('/proc')/str(pid)
    try:
        fields = (path/'stat').read_text().rsplit(')',1)[1].split()
        if fields[0]!='Z' and (path/'cwd').resolve()==ROOT:
            return fields[19]
    except OSError:
        pass


def record(name):
    file = RUN/f'{name}.json'
    if file.exists():
        info = json.loads(file.read_text())
        if info['born'] and identity(info['pid'])==info['born']:
            return info


def details(name,info):
    if name=='agent':
        url = f"http://127.0.0.1:{info['port']}"
        with build_opener(ProxyHandler({})).open(url+'/api/health',timeout=1) as response:
            data = json.load(response)
        if data['pid']!=info['pid']:
            raise OSError('端口被占用')
        return f"{url}  对话模式 {data['model']}"
    from capabilities.drawing.inksteps import request_worker
    data = asyncio.run(request_worker())
    if data['pid']:
        state = '推理中' if data['busy'] else '等待请求'
        return f"模型 PID {data['pid']}  {state}"
    return '等待重启' if data['restarting'] else '模型已卸载，按需启动'


def status(name):
    info = record(name)
    if not info:
        print(name,'已停止')
        return
    try:
        detail = details(name,info)
    except Exception:
        detail = '健康检查失败，请查看日志'
    print(name,'PID',info['pid'],detail)


def stop(name):
    info = record(name)
    if not info:
        return
    os.kill(info['pid'],signal.SIGTERM)
    for _ in range(200):
        if not record(name):
            (RUN/f'{name}.json').unlink(missing_ok=True)
            print(name,'已停止')
            return
        time.sleep(.1)
    raise SystemExit(f'{name} 尚未退出，请检查 .run/{name}.log')


def start(name):
    if record(name):
        status(name)
        return
    from settings import config
    port = config.server.port
    args = ['ink_service.py'] if name=='ink' else [
        '-m','uvicorn','main:app','--host','127.0.0.1','--port',str(port)]
    log = RUN/f'{name}.log'
    with log.open('ab') as f:
        proc = subprocess.Popen([sys.executable,*args],cwd=ROOT,stdin=subprocess.DEVNULL,
                                stdout=f,stderr=f,start_new_session=True)
    info = dict(pid=proc.pid,born=identity(proc.pid),port=port)
    (RUN/f'{name}.json').write_text(json.dumps(info))
    for _ in range(100):
        if proc.poll() is not None:
            break
        try:
            detail = details(name,info)
            print(name,'PID',proc.pid,detail)
            return
        except (OSError,ValueError):
            time.sleep(.1)
    if proc.poll() is None:
        stop(name)
    raise SystemExit(f'{name} 启动失败，请检查 {log}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action',choices=['start','restart','stop','status'])
    parser.add_argument('target',choices=['ink','agent','all'],nargs='?',default='all')
    args = parser.parse_args()
    os.umask(0o077)
    RUN.mkdir(exist_ok=True)
    names = ['ink','agent'] if args.target=='all' else [args.target]
    with (RUN/'lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        if args.action in ('start','restart'):
            from settings import config
        if args.action in ('stop','restart'):
            for name in reversed(names):
                stop(name)
        if args.action!='stop':
            for name in names:
                (status if args.action=='status' else start)(name)
