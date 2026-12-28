import {createVoice} from './voice.js'
const $ = id => document.getElementById(id)
const canvas=document.querySelector('canvas'), ctx=canvas.getContext('2d')
const socket=new WebSocket('ws://'+location.host+'/ws')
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
function bubble(text,me=false){
  const p=document.createElement('p')
  p.textContent=text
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
function paint(){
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
  if($('ghost').checked)for(const s of plan.strokes)line(s,Infinity,'#c5d1cb',1.8)
  for(let i=0;i<state.index;i++)line(plan.strokes[i],Infinity,'#183a39',2.35)
  if(state.elapsed>0 && state.index<state.total)line(plan.strokes[state.index],state.elapsed,'#16786b',2.35)
}
function update(){
  const {state:s,index,total,speed,part,teaching}=state
  const active=['drawing','paused'].includes(s)
  $('play').textContent=({drawing:'Ⅱ 暂停',paused:'▶ 继续',completed:'↻ 再画一次'})[s]||'▶ 开始画'
  $('cancel').disabled=!active
  $('file').disabled=$('sample').disabled=active||busy
  $('play').disabled=busy
  $('mode').textContent=teaching?'教学模式':'连续画'
  $('speed').textContent=speed+'×'
  $('badge').textContent=labels[s]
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
    bubble(m.text)
    if(aloud)voice.speak(m.text)
  }
  if(m.type==='plan'){
    plan=m
    voice.configure(m.voice)
    $('title').textContent=m.name
    $('model').textContent=m.provider
    $('network').textContent='● 已连接'
    bubble('今天画「'+m.name+'」，共 '+m.total+' 笔。说“开始画”就能落笔，想跟着学可以切换到教学模式。')
  }
  if(['plan','tick'].includes(m.type)){state=m;update()}
}
socket.onclose=()=>{
  $('network').textContent='已断开，请刷新'
  voice.stop()
  voice.interrupt()
  document.querySelectorAll('button,input').forEach(el=>el.disabled=true)
}
function command(action){voice.interrupt();send({type:'cmd',action})}
$('play').onclick=()=>command(({drawing:'pause',paused:'resume'})[state.state]||'start')
for(const action of ['cancel','faster','slower'])$(action).onclick=()=>command(action)
$('mode').onclick=()=>command(state.teaching?'auto':'teach')
$('sample').onclick=()=>send({type:'load',id:'sample'})
$('ghost').onchange=paint
$('file').onchange=async e=>{
  const file=e.target.files[0]
  if(!file)return
  e.target.value=''
  busy=true
  update()
  $('loading').textContent='正在规划笔画，可以继续聊天…'
  try{
    const res=await fetch('/api/plan?include_trace=false',{method:'POST',headers:{'Content-Type':'image/png'},body:file})
    const result=await res.json()
    if(!res.ok)throw Error(result.detail)
    send({type:'load',id:result.plan_id})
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
