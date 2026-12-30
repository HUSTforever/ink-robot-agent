"""Connection-agnostic drawing session.

One Session owns the Agent, InkSteps planning tasks, the simulator playback loop and
event fan-out. WebSocket and Dify adapters only translate protocol and subscribe to
Session events, so drawing continues even if a browser or Dify request disconnects.
"""
import asyncio
import logging
import time
from uuid import uuid4

from capabilities.drawing.inksteps import prepare as normalize_png
from capabilities.drawing.prompts import PromptCache
from capabilities.drawing.sketch import Sketch
from core.agent import Agent
from core.ink_trial import InkTrial
from core.visual_run import Checkpoint
from providers import dialog, visual
from providers.visual import Verdict
from robot_tools.canvas import png_url
from robot_tools.interrupt import interrupt_action
from robot_tools.status_query import StatusQuery, describe


class Session:
    STEP = 0.04
    TICK_INTERVAL = 0.12

    def __init__(self, cache, *, agent=None, prompt_cache=None):
        self.cache = cache
        self.agent = agent or Agent()
        self.prompt_cache = prompt_cache if prompt_cache is not None else PromptCache()
        self.ink_trial = InkTrial(self)
        self._archives = set()
        self._reviews = set()
        self._review_key = None
        self._review_task = None
        self._subscribers = set()
        self._closed = False
        self.pending = None
        self.planning = None
        self.narration = None
        self._thinking_since = None
        self._runner = None
        self._last_advance = time.monotonic()
        self._last_tick = 0.0

    # -- event bus ---------------------------------------------------------
    def subscribe(self, queue=None):
        q = queue if queue is not None else asyncio.Queue(maxsize=512)
        self._subscribers.add(q)
        self._ensure_runner()
        return q

    def unsubscribe(self, queue):
        self._subscribers.discard(queue)

    def _publish(self, message):
        if self._closed:
            return
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
                try:
                    queue.put_nowait(message)
                except asyncio.QueueFull:
                    pass

    def plan_event(self):
        return self._with_frame(self.agent.plan())

    @property
    def thinking(self):
        return self._thinking_since is not None

    def _with_frame(self, message):
        message['thinking'] = self.thinking
        message['thinking_ms'] = (round((time.monotonic() - self._thinking_since) * 1000)
                                  if self.thinking else 0)
        if hasattr(self.agent.sim, 'telemetry'):
            message['motion'] = self.agent.sim.telemetry()
            if (self.agent.visual and self.agent.sim.canvas and self.agent.visual.phase != 'cancelled'
                    and not self.agent.hand_coop):
                message['ink_trial'] = self.ink_trial.status()
        if self.agent.visual and self.agent.sim.canvas:
            message['frame'] = png_url(self.agent.sim.canvas.image)
        return message

    def tick_event(self):
        return self._with_frame(dict(type='tick', **self.agent.snapshot()))

    def publish_plan(self):
        self.ink_trial.reset()
        self._publish(self.plan_event())

    def publish_answer(self, text):
        if text:
            self._publish(dict(type='answer', text=text))

    def publish_tick(self):
        self._last_tick = time.monotonic()
        self._publish(self.tick_event())

    # -- playback loop -----------------------------------------------------
    def _ensure_runner(self):
        if self._closed:
            return
        if self._runner and not self._runner.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # No running event loop yet (e.g. pure sync unit tests).
            return
        self._runner = loop.create_task(self._run())

    async def _run(self):
        try:
            while not self._closed:
                await asyncio.sleep(self.STEP)
                now = time.monotonic()
                delta = min(0.1, max(0.0, now - self._last_advance))
                self._last_advance = now
                if self.agent.sim.state != 'drawing':
                    continue
                sim, run = self.agent.sim, self.agent.visual
                generation = run.generation if run else None
                remaining = delta * 1000
                while remaining > 0:
                    # Bound synchronous dynamics work so local controls can preempt a long tick.
                    limit = getattr(sim, 'max_batch_ms', None)
                    chunk = min(remaining, limit / sim.speed) if limit else remaining
                    self._advance_chunk(chunk)
                    remaining -= chunk
                    if not remaining or sim.state != 'drawing':
                        break
                    await asyncio.sleep(0)
                    if (self._closed or sim is not self.agent.sim or sim.state != 'drawing'
                            or run is not self.agent.visual or (run and run.generation != generation)):
                        break
        except asyncio.CancelledError:
            raise
        except Exception:
            logging.exception('Session playback loop failed')

    def _advance_chunk(self, ms):
        events = list(self.agent.advance(ms))
        for event in events:
            self._publish(event)
            if event['type'] == 'drawing_completed':
                self._save(event)
        if events or self.agent.sim.state != 'drawing' or time.monotonic() - self._last_tick >= self.TICK_INTERVAL:
            self.publish_tick()
        if self.agent.visual and self.agent.visual.phase == 'checking':
            self._sync_review()
        elif events and (self.agent.sim.state == 'paused' or
                         any(event['type'] == 'group_completed' for event in events)):
            self._start_narration()

    def _save(self, event):
        if self.agent.wiki:
            task = asyncio.create_task(self._archive(self.agent.wiki, event))
            self._archives.add(task)
            task.add_done_callback(self._archives.discard)

    def _checkpoint(self):
        run = self.agent.visual
        if not self._closed and run and run.phase == 'checking':
            return (run, run.generation, self.agent.task_id, run.sim.index, run.sim.elapsed)

    def _sync_review(self):
        key = self._checkpoint()
        if key == self._review_key:
            return
        if self._review_task:
            self._review_task.cancel()
        self._review_key = key
        self._review_task = None
        if key:
            self.ink_trial.reset()
            run = key[0]
            run.review = Checkpoint(run)
            task = asyncio.create_task(self._review(key))
            self._review_task = task
            self._reviews.add(task)
            task.add_done_callback(self._reviews.discard)

    async def _review(self, key):
        run, _, _, index, elapsed = key
        if self._checkpoint() != key:
            return
        sim = run.sim
        review = run.review
        try:
            result = await visual.inspect(review.strokes, index, elapsed, review.frame)
            allowed = {'finish'} if index == len(sim.strokes) else {'draw_group', 'draw_stroke'}
            if result.action not in allowed | {'pause'}:
                raise ValueError('Unexpected visual action')
        except Exception:
            result = Verdict(action='pause', observation='截图核对失败，已暂停。说“继续”重新核对。')
        if self._checkpoint() != key:
            return
        self._review_key = self._review_task = None
        if run.breakpoint and not run.position_matches():
            run.phase = 'paused'
            run.reason = run.observation = '核对期间仿真位置变化，无法继续，请取消并检查。'
            review.resolve(run.reason)
            self.publish_answer(run.reason)
            self.publish_tick()
            return
        at_boundary = run.boundary
        single = run.single
        answer = run.apply(result)
        decision = {'draw_group': '画至组末', 'draw_stroke': '画一笔再看',
                    'pause': '暂停', 'finish': '确认完成'}[result.action]
        if run.phase == 'drawing' and sim.single:
            decision = '画一笔再看'
        if run.phase == 'paused' and result.action != 'pause':
            decision = '核对通过，按要求等待'
        position = f'第 {index+1} 笔中途' if elapsed else f'已画 {index} 笔'
        review.resolve(f'{position} · {decision}。{result.observation}')
        run.history = [*run.history[-19:], f'{index} 笔 · {decision}']
        self._last_advance = time.monotonic()
        if run.phase == 'verified':
            event = dict(type='drawing_completed', stroke_id=index, **self.agent.snapshot())
            self._publish(event)
            self._save(event)
        if at_boundary and not (run.coop or single or run.phase == 'verified' or result.action == 'pause'):
            self._start_narration()
        else:
            self.publish_answer(answer)
        self.publish_tick()

    async def _archive(self, wiki, event):
        try:
            await asyncio.to_thread(wiki.archive, event)
        except Exception:
            logging.exception('Failed to archive drawing')

    def _start_narration(self):
        if self.pending:
            return
        if self.narration and not self.narration.done():
            self.narration.cancel()
        self.narration = asyncio.create_task(self._narrate())

    async def _narrate(self):
        current = asyncio.current_task()
        try:
            text = await self.agent.feedback()
        except asyncio.CancelledError:
            raise
        except Exception:
            logging.exception('Feedback failed')
            return
        if self.narration is current and text:
            self.publish_answer(text)

    def cancel_narration(self):
        if self.narration and not self.narration.done():
            self.narration.cancel()
        self.narration = None

    def cancel_pending(self):
        if self.pending and not self.pending.done():
            self.pending.cancel()
        self.pending = None
        self._thinking_since = None

    def _cancel_planning(self):
        if self.planning and not self.planning.done():
            self.planning.cancel()
        self.planning = None
        self.agent.planning = self.agent.planning_id = None

    def interrupt(self):
        self.cancel_pending()
        self.cancel_narration()
        self.agent.rev += 1

    def set_thinking(self, value):
        if self.thinking != value:
            self._thinking_since = time.monotonic() if value else None
            self.publish_tick()

    # -- actions -----------------------------------------------------------
    def _after_action(self, answer):
        self._sync_review()
        if (self.planning and not self.planning.done()
                and not self.agent.planning):
            self.planning.cancel()
            self.planning = None
        if self.agent.redraw_pending:
            self.agent.redraw_pending = False
            answer = self._start_replan(answer)
        self._last_advance = time.monotonic()
        self.publish_answer(answer)
        self.publish_tick()
        return answer

    def coop_stroke(self, message):
        agent = self.agent
        if (self._closed or not agent.hand_coop or not agent.visual or agent.planning
                or message.get('task_id') != agent.task_id):
            return '画稿或合作模式已更新，请确认当前回合。'
        sim = agent.sim
        index = sim.index
        error = agent.visual.hand_stroke(message.get('checkpoint_id'), message.get('points'))
        if error:
            return error
        self.interrupt()
        events = ['stroke_completed']
        if sim.index == len(sim.strokes) or sim.strokes[index]['group'] != sim.strokes[sim.index]['group']:
            events.append('group_completed')
        for event in agent.stroke_events(index, events):
            self._publish(dict(event, actor='你'))
        self._after_action(None)

    def start(self, *, task_id):
        return self._motion_tool('start', task_id)

    def cancel(self, *, task_id):
        return self._motion_tool('cancel', task_id)

    def pause(self, *, task_id):
        return self._motion_tool('pause', task_id)

    def resume(self, *, task_id, checkpoint_id=None):
        return self._motion_tool('resume', task_id, checkpoint_id)

    def _motion_tool(self, action, task_id, checkpoint_id=None):
        agent = self.agent
        if self._closed:
            return dict(accepted=False, message='会话已关闭。', task_id=agent.task_id,
                        state=agent.sim.state, phase='closed', checkpoint=None)
        result = agent.motion_tool(action, task_id, checkpoint_id)
        if result['accepted']:
            if action == 'cancel':
                self.ink_trial.reset()
            self.cancel_pending()
            self.cancel_narration()
            self._ensure_runner()
            self._after_action(result['message'])
        return result

    def command(self, action):
        if not dialog.valid_action(action, self.agent.skill):
            return '这个动作暂时不可用。'
        skill = self.agent.skill
        control = skill.tool(action).action if skill and skill.has_tool(action) else action
        if control in ('pause', 'resume', 'cancel') or (control == 'start' and self.agent.sim.state == 'ready'):
            result = self._motion_tool(control, self.agent.planning_id or self.agent.task_id)
            if not result['accepted']:
                self.publish_answer(result['message'])
                self.publish_tick()
            return result['message']
        self.cancel_narration()
        self._ensure_runner()
        answer = self.agent.command(action)
        return self._after_action(answer)

    def start_chat(self, text):
        self.cancel_pending()
        self.cancel_narration()
        # Execute local interrupts before a subsequent utterance can cancel this turn.
        action = interrupt_action(text, visual=bool(self.agent.visual))
        if action:
            answer = self.command(action)
            self.agent.remember(text, answer)
            done = asyncio.get_running_loop().create_future()
            done.set_result(None)
            return done
        self.agent.rev += 1
        self._ensure_runner()
        self.set_thinking(True)
        task = asyncio.create_task(self._talk(text))
        self.pending = task
        return task

    async def _talk(self, text):
        current = asyncio.current_task()
        result = None
        try:
            result = await self.agent.talk(text, prompt_cache=self.prompt_cache)
        except asyncio.CancelledError:
            raise
        except Exception:
            result = dialog.MODEL_UNAVAILABLE
        finally:
            if self.pending is current:
                self.pending = None
                self._thinking_since = None
        if result is None:
            self.publish_tick()
            return
        if isinstance(result, StatusQuery):
            data = self.status_snapshot(**result.model_dump())
            self._publish(dict(type='answer', text=describe(data),
                               frame=data.get('vision', {}).get('current_image')))
            self.publish_tick()
            return
        if isinstance(result, Sketch):
            self.load_sketch(result, source=text,
                             ack=f'好主意！我先想一下「{result.title}」怎么画。')
        else:
            self._after_action(result)

    def _begin_plan(self, title, image, *, source=None, fresh=False):
        self._cancel_planning()
        self.interrupt()
        token = uuid4().hex
        self.agent.planning_id = token
        self.agent.planning = title
        task = asyncio.create_task(self._plan(token, title, image, source, fresh))
        self.planning = task
        self.publish_tick()
        return token, task

    async def prepare(self, png, *, title='我的画稿'):
        """Prepare only. The caller must separately start the published task."""
        agent = self.agent

        def rejected(error, message):
            return dict(accepted=False, task_id=agent.planning_id or agent.task_id,
                        state=agent.sim.state, phase='preparing' if agent.planning else agent.sim.state,
                        error=error, message=message)

        if self._closed or agent.planning or agent.sim.state in ('drawing', 'paused'):
            return rejected('busy', '会话已关闭或有未结束的任务，请先取消当前任务。')
        if not isinstance(png, bytes) or not 0 < len(png) <= 10*1024**2:
            return rejected('invalid_png', '请提供 10 MiB 以内的 PNG 图片。')
        if not isinstance(title, str) or not 1 <= len(title.strip()) <= 80:
            return rejected('invalid_title', '请提供 1 至 80 字的画稿名称。')
        token, task = self._begin_plan(title.strip(), png)
        try:
            return await task
        except asyncio.CancelledError:
            if self.planning is task:
                self._cancel_planning()
                self.publish_tick()
            if asyncio.current_task().cancelling():
                raise
            return self._cancelled_plan(token)

    @staticmethod
    def _cancelled_plan(token):
        return dict(accepted=False, task_id=token, state='cancelled', phase='cancelled',
                    error='cancelled', message='已取消规划。')

    def load_sketch(self, sketch, source='', *, ack=None):
        if self.agent.sim.state in ('drawing', 'paused'):
            message = '请先取消当前绘画，再换画稿。'
            self.publish_answer(message)
            self.publish_tick()
            return message
        if ack:
            self.publish_answer(ack)
        self._begin_plan(sketch.title, sketch, source=source or sketch.title)
        return ack or f'正在规划「{sketch.title}」…'

    def accept_user_sketch(self, sketch, source=''):
        return self.load_sketch(sketch, source)

    def _start_replan(self, default):
        png = self.agent.target
        if not png or not self.cache:
            return '已清理之前的状态，但当前没有可用的规划服务。'
        self._begin_plan(self.agent.name, png, source='重新画', fresh=True)
        return default

    async def _plan(self, token, title, image, source, fresh):
        current = asyncio.current_task()

        def live():
            return (not self._closed and self.planning is current
                    and self.agent.planning_id == token)

        def fail(error, message):
            if not live():
                return self._cancelled_plan(token)
            self.planning = self.agent.planning = self.agent.planning_id = None
            self.publish_answer(message)
            self.publish_tick()
            return dict(accepted=False, task_id=token, state='failed', phase='failed',
                        error=error, message=message)

        try:
            if isinstance(image, Sketch):
                png = await asyncio.to_thread(image.png)
            elif fresh:
                png = image
            else:
                png = await asyncio.to_thread(normalize_png, image)
        except ValueError as exc:
            return fail('invalid_png', str(exc))
        except Exception:
            logging.exception('Image preparation failed')
            return fail('invalid_png', '无法读取画稿。')
        if not live():
            return self._cancelled_plan(token)
        try:
            if not self.cache:
                return fail('unavailable', '当前没有可用的规划服务。')
            key, cache_status = await self.cache.get(png, fresh=fresh)
            if not live():
                return self._cancelled_plan(token)
            strokes = self.cache.traces[key]
            try:
                self.agent.load(strokes, title, keep_session=True, target=png, task_id=token)
            except ValueError:
                self.cache.discard(key)
                return fail('invalid_trace', '轨迹校验失败，请重新规划。')
        except (OSError, TimeoutError, RuntimeError):
            return fail('unavailable', 'InkSteps 不可用，请检查推理服务。')
        except Exception:
            logging.exception('Drawing planning failed')
            return fail('invalid_trace', 'InkSteps 未能生成有效轨迹，请检查画稿。')
        self.planning = None
        verb = '重新规划' if fresh else '规划'
        answer = f'「{title}」已{verb}好，共 {len(strokes)} 笔。说“开始画”，模型会核对画板并控制绘制。'
        if source:
            self.agent.remember(source, answer)
        self._last_advance = time.monotonic()
        self.publish_plan()
        self.publish_answer(answer)
        self.publish_tick()
        return dict(accepted=True, task_id=token, state='ready', phase='ready', message=answer,
                    title=title, total=len(strokes), groups=self.agent.total_groups(), cache=cache_status)

    def load_key(self, key):
        if self.agent.sim.state in ('drawing', 'paused'):
            self.publish_answer('请先取消当前绘画。')
            self.publish_tick()
            return
        if key == 'sample':
            self.cancel_narration()
            self._cancel_planning()
            previous = self.agent.sim
            self.agent = Agent(wiki=self.agent.wiki, backend_factory=self.agent.backend_factory,
                               hand_input=self.agent.hand_input)
            if hasattr(previous, 'close'):
                previous.close()
            self._last_advance = time.monotonic()
            self._publish(self.plan_event())
            self.publish_tick()
            return
        if not isinstance(key, str) or key not in self.cache.traces:
            self.publish_answer('画稿已过期，请重新上传。')
            self.publish_tick()
            return
        self.cancel_narration()
        self._cancel_planning()
        self._last_advance = time.monotonic()
        self.agent.load(self.cache.traces[key], '我的画稿', target=self.cache.images.get(key))
        self._publish(self.plan_event())
        self.publish_tick()

    def load_trace(self, strokes, name, *, target=None, source=None, answer=None, keep_session=True):
        if self.agent.sim.state in ('drawing', 'paused'):
            message = '请先取消当前绘画，再换画稿。'
            self.publish_answer(message)
            self.publish_tick()
            return message
        self.cancel_pending()
        self.cancel_narration()
        self._cancel_planning()
        self.agent.rev += 1
        self.agent.load(strokes, name, keep_session=keep_session, target=target)
        if answer is None:
            groups = len({stroke['group'] for stroke in strokes})
            answer = f'「{name}」已规划好，共 {len(strokes)} 笔、{groups} 组。说“开始画”，模型会核对画板并控制绘制。'
        if source is not None:
            self.agent.remember(source, answer)
        self._last_advance = time.monotonic()
        self._publish(self.plan_event())
        self.publish_answer(answer)
        self.publish_tick()
        return answer

    def status_snapshot(self, *, include_image=False, include_robot=False, include_plan=False):
        """Sample this session on its event loop without advancing playback."""
        return self.agent.status(include_image=include_image, include_robot=include_robot,
                                 include_plan=include_plan)

    def status(self, query=None):
        result = f'「{self.agent.name}」{self.agent.command("status")}'
        if query is not None:
            self.agent.remember(query, result)
        return result

    async def close(self):
        self._closed = True
        self.ink_trial.reset()
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(None)
            except asyncio.QueueFull:
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
                try:
                    queue.put_nowait(None)
                except asyncio.QueueFull:
                    pass
        tasks = list(self._reviews) + [task for task in (self.pending, self.planning, self.narration, self._runner)
                 if task is not None]
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.pending = self.planning = self.narration = self._runner = None
        if self._archives:
            await asyncio.gather(*self._archives)
        self.agent.planning = self.agent.planning_id = None
        self.agent.sim.control('cancel')
        if hasattr(self.agent.sim, 'close'):
            self.agent.sim.close()
        self._subscribers.clear()
