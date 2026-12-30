// Use the session's elapsed time on reconnect, then advance locally between ticks.
export function createActivity(element) {
  let start, timer
  function render() {
    const seconds = Math.floor((performance.now() - start) / 1000)
    const text = '小墨正在思考，已等待 ' + seconds + ' 秒…'
    if (element.textContent !== text) element.textContent = text
  }
  return ({planning, thinking, thinking_ms = 0}) => {
    if (thinking && !planning) {
      start = performance.now() - thinking_ms
      render()
      timer ??= setInterval(render, 1000)
    } else {
      clearInterval(timer)
      timer = null
      element.textContent = planning ? 'InkSteps 正在为「' + planning + '」规划笔画…' : ''
    }
  }
}
