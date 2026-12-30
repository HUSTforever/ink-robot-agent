"""Validated, task-scoped control requests shared by HTTP and WebSocket adapters."""
import base64

from fastapi import HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

MAX_PNG_BYTES = 10 * 1024**2
PNG_HEADER = 'data:image/png;base64,'


class PrepareRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
    title: str = Field(default='我的画稿', min_length=1, max_length=80)
    image: str = Field(max_length=len(PNG_HEADER) + ((MAX_PNG_BYTES + 2) // 3) * 4)

    def decode(self):
        if not self.image.startswith(PNG_HEADER):
            raise ValueError('需要 PNG data URL')
        png = base64.b64decode(self.image[len(PNG_HEADER):], validate=True)
        if not png or len(png) > MAX_PNG_BYTES:
            raise ValueError('图片为空或过大')
        return png


class TaskRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
    task_id: str = Field(min_length=1, max_length=128)


class StartRequest(TaskRequest):
    def execute(self, session):
        return session.start(task_id=self.task_id)


class CancelRequest(TaskRequest):
    def execute(self, session):
        return session.cancel(task_id=self.task_id)


class PauseRequest(TaskRequest):
    def execute(self, session):
        return session.pause(task_id=self.task_id)


class ResumeRequest(TaskRequest):
    checkpoint_id: str | None = Field(default=None, min_length=1, max_length=128)

    def execute(self, session):
        return session.resume(task_id=self.task_id, checkpoint_id=self.checkpoint_id)


COMMANDS = dict(start=StartRequest, cancel=CancelRequest, pause=PauseRequest, resume=ResumeRequest)


def check_origin(request: Request):
    origin = request.headers.get('origin')
    if origin is not None and origin != f"{request.url.scheme}://{request.headers.get('host')}":
        raise HTTPException(403, '不接受跨站控制请求。')


async def read_png(request: Request):
    if request.headers.get('content-type', '').split(';', 1)[0].strip().lower() != 'image/png':
        raise HTTPException(415, '需要 image/png')
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_PNG_BYTES:
            raise HTTPException(413, '图片不能超过 10 MiB')
        data.extend(chunk)
    return bytes(data)


def control_result(response: Response, result):
    response.headers['Cache-Control'] = 'no-store'
    if not result['accepted']:
        response.status_code = {'invalid_png': 422, 'invalid_trace': 422, 'invalid_title': 422,
                                'unavailable': 503}.get(result.get('error'), 409)
    return result


def control(request: Request, response: Response, session, payload: TaskRequest):
    check_origin(request)
    return control_result(response, payload.execute(session))
