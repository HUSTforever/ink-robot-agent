import {createActivity} from './activity.js'
import {createVoice} from './voice.js'
const $ = id => document.getElementById(id)
const updateActivity=createActivity($('activity'))
const canvas=document.querySelector('canvas'), ctx=canvas.getContext('2d')
const room=new URLSearchParams(location.search).get('dify')
if(room){
  document.body.classList.add('viewer')
  document.querySelector('footer').textContent='Dify 实时画板　·　在原对话中发送开始、暂停、继续、全部画完或取消'
}
const socket=new WebSocket('ws://'+location.host+'/ws'+(room?'/dify/'+encodeURIComponent(room):''))
const send = msg => {if(socket.readyState===1) socket.send(JSON.stringify(msg))}
let plan, state, listening=false, aloud=false, busy=false
const voice=createVoice({
  onText:t=>{if(listening) chat(t)},
  onStatus:t=>{
    $('status').textContent=t
    if(t.includes('停止语音')) setMic(false)
  },
  onInterrupt:()=>send({type:'interrupt'})
})
const labels={ready:'待开始',drawing:'绘制中',paused:'已暂停',completed:'已完成',cancelled:'已取消'}
function bubble(text,me=false,snapshot=null){
  const p=document.createElement('p')
  p.textContent=text
  if(snapshot){
    const image=document.createElement('img')
    image.alt='查询时的实际画板'
    image.src=snapshot
    image.style.cssText='display:block;width:100%;max-width:240px;margin-top:8px'
    p.append(image)
  }
  if(me)p.className='me'
  const log=$('log')
  log.append(p)
  if(log.children.length>60)log.firstChild.remove()
  log.scrollTop=log.scrollHeight
}
function chat(text){
  if(!text.trim())return
  voice.interrupt()
  bubble(text,true)
  send({type:'chat',text:text.trim()})
}
let frameId=0
function paint(){
  const id=++frameId
  if(!plan)return
  ctx.setTransform(3,0,0,3,0,0)
  ctx.clearRect(0,0,360,360)
  ctx.lineCap=ctx.lineJoin='round'
  function line(s,ms,color,width){
    ctx.strokeStyle=color
    ctx.lineWidth=width
    ctx.beginPath()
    ctx.moveTo(...s.points[0])
    for(let j=1;j<s.points.length;j++){
      if(s.ms[j]>ms){
        const f=(ms-s.ms[j-1])/(s.ms[j]-s.ms[j-1])
        const [x,y]=s.points[j-1], [u,v]=s.points[j]
        const px=x+(u-x)*f,py=y+(v-y)*f
        ctx.lineTo(px,py)
        ctx.fillStyle='#e6793d'
        ctx.fillRect(px-2.3,py-2.3,4.6,4.6)
        break
      }
      ctx.lineTo(...s.points[j])
    }
    ctx.stroke()
  }
  if($('ghost').checked){
    for(const s of plan.strokes.slice(state.frame?state.index:0))line(s,Infinity,'#c5d1cb',1.8)
    if(state.visual?.waiting_hand)line(plan.strokes[state.index],Infinity,'#ed8b38',3)
  }
  if(state.frame){
    const frame=new Image()
    frame.onload=()=>{
      if(id!==frameId)return
      ctx.save()
      ctx.globalCompositeOperation='multiply'
      ctx.drawImage(frame,0,0,360,360)
      ctx.restore()
    }
    frame.src=state.frame
    return
  }
  for(let i=0;i<state.index;i++)line(plan.strokes[i],Infinity,'#183a39',2.35)
  if(state.elapsed>0 && state.index<state.total)line(plan.strokes[state.index],state.elapsed,'#16786b',2.35)
}
function update(){
  updatePen()
  const {state:s,index,total,speed,part,teaching}=state
  const active=['drawing','paused'].includes(s)
  const v=state.visual, checking=v?.phase==='checking'
  const visualActive=active && !!v
  const coop=!room && state.skill==='coop', hand=coop && v?.waiting_hand
  $('coop').disabled=busy||!!state.planning||(!coop && (active||state.thinking))
  $('coop').textContent=coop?'退出合作':'一人一笔'
  $('coop').setAttribute('aria-pressed',String(coop))
  $('relay').hidden=!coop
  document.querySelector('.board').classList.toggle('hand',!!hand)
  if(coop){
    const target='第 '+(index+1)+' 笔 · '+part
    $('turn').textContent=hand?'轮到你 · '+target:checking?'正在核对画板':
      s==='drawing'?'小墨在画 · '+target:s==='completed'?'合作画完成':'合作画 · '+labels[s]
    $('hint').textContent=hand?($('ghost').checked?'沿橙线画一笔，松手换人':'在画板上画一笔，松手换人'):
      checking?'核对通过后自动继续':s==='drawing'?'小墨画完这一笔就停':
      s==='paused'?'点击继续，重新核对画板':'点击重新画，再来一轮'
  }
  $('mode').hidden=coop
  $('mode').disabled=visualActive
  $('play').textContent=checking?'Ⅱ 暂停':({drawing:'Ⅱ 暂停',paused:'▶ 继续',completed:'▶ 重新画',cancelled:'▶ 重新画'})[s]||'▶ 开始画'
  if(hand)$('play').textContent='让小墨代画'
  const phases={checking:'核对截图中',drawing:'视觉绘画',paused:hand?'等你落笔':'已暂停',verified:'已核对完成',cancelled:'已取消'}
  $('phase').textContent=v?phases[v.phase]+' · 已核对 '+v.checked+'/'+total+' 笔':'视觉绘画'
  if(state.motion?.backend==='mujoco'){
    $('phase').textContent+=' · PiPER 仿真 '+state.motion.normal_n.toFixed(2)+' N'
  }
  $('observation').textContent=checking?'画笔已停，正在对比当前笔迹与预期图。':
    v?.phase==='cancelled'?'本轮已结束。':
    v?.phase==='paused'&&!v.observation?'当前笔迹已保留，继续时会重新核对。':
    v?.observation||'模型将核对虚拟画板截图并控制绘画。可随时暂停和继续。'
  const waiting=state.planning || (!active && state.thinking)
  $('cancel').disabled=!active&&!waiting&&s!=='ready'
  $('cancel').textContent=state.planning?'取消规划':'取消'
  updateActivity(state)
  $('file').disabled=$('sample').disabled=active||busy||!!waiting
  $('play').disabled=busy||!!waiting
  $('mode').textContent=visualActive?'视觉核对':teaching?'分组等待':'连续绘画'
  $('speed').textContent=speed+'×'
  $('badge').textContent=hand?'请落笔':checking?'核对中':labels[s]
  $('part').textContent=s==='completed'?'完成':part
  $('count').textContent=index+' / '+total+' 笔'
  const progress=document.querySelector('progress')
  progress.max=total
  progress.value=index
  paint()
}
socket.onmessage=({data})=>{
  const m=JSON.parse(data)
  if(m.type==='answer'){
    bubble(m.text,false,m.frame)
    if(aloud)voice.speak(m.text)
  }
  if(m.type==='plan'){
    const planBefore=plan
    plan=m
    voice.configure(m.voice)
    $('title').textContent=m.name
    $('model').textContent=m.provider
    $('network').textContent='● 已连接'
    if(room)bubble('正在查看 Dify 会话中的「'+m.name+'」。请在 Dify 中控制画笔。')
    else if(m.skill==='coop')bubble(m.visual?.waiting_hand?'轮到你了。在画板上画一笔，松手换人。':'已连接到合作画。')
    else if(!planBefore)bubble('你想画什么？可以说“画一只小猫”，再说“开始画”让我逐组画完。')
    else if(!m.generated)bubble('「'+m.name+'」已准备好，共 '+m.total+' 笔。说“开始画”开始逐组核对。')
  }
  if(['plan','tick'].includes(m.type)){state=m;update()}
}
socket.onclose=()=>{
  clearDrag()
  canvas.classList.remove('marking')
  updateActivity({})
  $('network').textContent='已断开，请刷新'
  voice.stop()
  voice.interrupt()
  document.querySelectorAll('button,input').forEach(el=>el.disabled=true)
}
function command(action){
  voice.interrupt()
  const msg={type:'cmd',action}
  if(['pause','resume','cancel'].includes(action)||(action==='start'&&state.state==='ready')){
    msg.task_id=state.task_id
    if(action==='resume'&&state.visual?.checkpoint_id)msg.checkpoint_id=state.visual.checkpoint_id
  }
  send(msg)
}
$('coop').onclick=()=>command(state.skill==='coop'?'skill:off':'skill:coop')
$('play').onclick=()=>command(state.visual?.waiting_hand?'coop_swap':state.visual?.phase==='checking'?'pause':({drawing:'pause',paused:'resume'})[state.state]||'start')
for(const action of ['cancel','faster','slower'])$(action).onclick=()=>command(action)
$('mode').onclick=()=>command(state.teaching?'auto':'teach')
$('sample').onclick=()=>send({type:'load',id:'sample'})
$('ghost').onchange=()=>{if(state)update()}
$('file').onchange=async e=>{
  const file=e.target.files[0]
  if(!file)return
  e.target.value=''
  busy=true
  update()
  $('loading').textContent='正在规划笔画，可以继续聊天…'
  try{
    const res=await fetch('/api/prepare',{method:'POST',headers:{'Content-Type':'image/png'},body:file})
    const result=await res.json()
    if(!res.ok && result.error!=='cancelled')throw Error(result.message||result.detail||'备画失败')
    $('loading').textContent=''
  }catch(err){$('loading').textContent=err.message}
  finally{busy=false;update()}
}
document.querySelector('form').onsubmit=e=>{e.preventDefault();chat($('text').value);$('text').value=''}
document.querySelectorAll('.chips button').forEach(b=>b.onclick=()=>chat(b.textContent))
function setMic(active){
  listening=active
  $('mic').classList.toggle('active',active)
  $('mic').textContent=active?'停止语音':'开启语音'
}
$('mic').onclick=()=>{
  if(listening){voice.stop();setMic(false);$('status').textContent=''}
  else if(voice.start()){setMic(true);$('status').textContent='正在听…'}
}
if(!voice.supported){$('mic').disabled=true;$('status').textContent='浏览器不支持识别，可输入文字'}
$('audio').onclick=()=>{
  aloud=!aloud
  $('audio').textContent=aloud?'朗读开':'朗读关'
  if(aloud)voice.speak('你好，我是小墨。');else voice.interrupt()
}
$('hush').onclick=()=>{voice.interrupt();send({type:'interrupt'})}

// Keep in-progress pointer feedback separate from the last authoritative frame.
const preview=document.createElement('canvas')
preview.id='preview'
preview.width=preview.height=1080
canvas.after(preview)
const brush=preview.getContext('2d')
brush.scale(3,3)
brush.strokeStyle='#a34721'
brush.lineWidth=4
brush.lineCap='round'
let marking=false, drag=null
function clearDrag(){
  drag=null
  brush.clearRect(0,0,360,360)
}
function updatePen(){
  const trial=state.ink_trial
  const hand=!room && state.visual?.waiting_hand
  if(drag && (drag.task!==state.task_id || drag.checkpoint!==(hand?state.visual.checkpoint_id:null)))clearDrag()
  $('trial').hidden=room!==null || !trial
  const locked=!trial || trial.checking || state.visual?.phase==='checking'
  if(locked){
    marking=false
    if(!hand)clearDrag()
  }
  canvas.classList.toggle('marking',!!hand || marking)
  $('pen').setAttribute('aria-pressed',String(marking))
  $('pen').textContent=marking?'退出添笔':'手动添笔'
  if(!trial)return
  $('pen').disabled=locked
  $('erase').disabled=locked || !trial.count
  $('inspect').disabled=locked || state.state==='drawing'
  $('marks').textContent='添笔 '+trial.count+' 条'
  $('finding').textContent=trial.checking?'视觉模型正在对比两张画板…':
    trial.result || (state.state==='drawing'?'可直接添笔，组末自动核对。暂停后可单独核对。':
    marking?'在画板上拖动鼠标或触控笔，松开后提交。':'可在画板上添线，单独核对不会启动机械臂。')
}
$('pen').onclick=()=>{marking=!marking;clearDrag();updatePen()}
for(const [id,action] of [['inspect','check'],['erase','clear']]){
  $(id).onclick=()=>{clearDrag();send({type:'ink_trial',action,task_id:state.task_id})}
}
function boardPoint(e){
  const r=canvas.getBoundingClientRect(), size=Math.min(r.width,r.height)
  return [180+(e.clientX-r.left-r.width/2)*360/size,
          180+(e.clientY-r.top-r.height/2)*360/size]
}
canvas.onpointerdown=e=>{
  if(!canvas.classList.contains('marking') || drag || e.button!==0)return
  const p=boardPoint(e)
  if(p.some(v=>v<0 || v>360))return
  canvas.setPointerCapture(e.pointerId)
  const checkpoint=state.visual?.waiting_hand?state.visual.checkpoint_id:null
  brush.lineWidth=checkpoint?3:4
  drag={id:e.pointerId,task:state.task_id,checkpoint,points:[p]}
}
canvas.onpointermove=e=>{
  if(!drag || drag.id!==e.pointerId || drag.points.length>=2048)return
  const p=boardPoint(e).map(v=>Math.max(0,Math.min(360,v)))
  brush.beginPath()
  brush.moveTo(...drag.points.at(-1))
  brush.lineTo(...p)
  brush.stroke()
  drag.points.push(p)
}
canvas.onpointerup=e=>{
  if(!drag || drag.id!==e.pointerId)return
  canvas.onpointermove(e)
  if(drag.checkpoint){
    canvas.classList.remove('marking')
    send({type:'coop_stroke',task_id:drag.task,checkpoint_id:drag.checkpoint,points:drag.points})
  }else send({type:'ink_trial',action:'add',task_id:drag.task,points:drag.points})
  clearDrag()
}
canvas.onlostpointercapture=canvas.onpointercancel=e=>{if(drag?.id===e.pointerId)clearDrag()}
