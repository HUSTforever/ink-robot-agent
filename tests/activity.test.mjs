import assert from 'node:assert/strict'
import {test} from 'node:test'
import {createActivity} from '../web/activity.js'

test('elapsed time advances without socket messages, survives refresh and stops for planning', t => {
  t.mock.timers.enable({apis:['setInterval']})
  let now=0
  t.mock.method(performance,'now',()=>now)
  const output={textContent:''}
  const update=createActivity(output)
  update({thinking:true,thinking_ms:14600})
  assert.match(output.textContent,/14 秒/)
  now=1000
  t.mock.timers.tick(1000)
  assert.match(output.textContent,/15 秒/)
  update({planning:'小恐龙'})
  now=5000
  t.mock.timers.tick(4000)
  assert.match(output.textContent,/小恐龙/)
  update({thinking:true,thinking_ms:0})
  assert.match(output.textContent,/0 秒/)
  update({})
  t.mock.timers.tick(2000)
  assert.equal(output.textContent,'')
})
