const RECOGNITION_LANG = 'zh-CN';
const RESTART_DELAY_MIN = 200;
const RESTART_DELAY_MAX = 5000;
const STABLE_SESSION_MS = 10000;

function getGlobal(name) {
  if (typeof globalThis[name] !== 'undefined') return globalThis[name];
  const win = globalThis.window;
  if (win && typeof win[name] !== 'undefined') return win[name];
  return undefined;
}

export function createVoice({ onText, onStatus, onInterrupt } = {}) {
  const Recognition = getGlobal('SpeechRecognition') || getGlobal('webkitSpeechRecognition');

  let recognition = null;
  if (typeof Recognition === 'function') {
    try {
      recognition = new Recognition();
    } catch {
      recognition = null;
    }
  }
  const supported = Boolean(recognition);

  let shouldListen = false;
  let permissionDenied = false;
  let active = false;
  let startedAt = 0;
  let restartTimer = null;
  let restartDelay = RESTART_DELAY_MIN;
  let speaking = false;
  let currentUtterance = null;
  let synthesisUnavailableNotified = false;

  function emitText(text) {
    if (typeof onText === 'function') onText(text);
  }

  function emitStatus(message) {
    if (typeof onStatus === 'function') onStatus(message);
  }

  function emitInterrupt() {
    if (typeof onInterrupt === 'function') onInterrupt();
  }

  function clearRestartTimer() {
    if (restartTimer !== null) {
      clearTimeout(restartTimer);
      restartTimer = null;
    }
  }

  function stopRecognitionInstance() {
    if (!recognition) return;
    try {
      if (typeof recognition.stop === 'function') recognition.stop();
      else if (typeof recognition.abort === 'function') recognition.abort();
    } catch {
      // 识别实例可能已经结束，忽略停止时的状态异常。
    }
  }

  function cancelSpeech() {
    speaking = false;
    currentUtterance = null;
    const synth = getGlobal('speechSynthesis');
    if (synth && typeof synth.cancel === 'function') {
      try {
        synth.cancel();
      } catch {
        // 语音合成不可用时保持静默降级。
      }
    }
  }

  function startRecognition() {
    if (!supported || !shouldListen || permissionDenied || !recognition || active) return;
    active = true;
    try {
      recognition.start();
    } catch {
      active = false;
      scheduleRestart();
    }
  }

  function scheduleRestart() {
    if (!supported || !shouldListen || permissionDenied || restartTimer !== null) return;
    const delay = restartDelay;
    restartDelay = Math.min(restartDelay * 2, RESTART_DELAY_MAX);
    restartTimer = setTimeout(() => {
      restartTimer = null;
      if (!shouldListen || permissionDenied) return;
      startRecognition();
    }, delay);
  }

  function handleStart() {
    active = true;
    startedAt = Date.now();
  }

  function handleEnd() {
    active = false;
    if (startedAt && Date.now() - startedAt >= STABLE_SESSION_MS) {
      restartDelay = RESTART_DELAY_MIN;
    }
    startedAt = 0;
    if (shouldListen && !permissionDenied) scheduleRestart();
  }

  function handleResult(event) {
    if (!event || !event.results) return;
    const results = event.results;
    const start = typeof event.resultIndex === 'number' ? event.resultIndex : 0;
    for (let index = start; index < results.length; index += 1) {
      const result = results[index];
      if (!result || !result.isFinal) continue;
      const alternative = result[0];
      const transcript = alternative && typeof alternative.transcript === 'string'
        ? alternative.transcript.trim()
        : '';
      if (!transcript) continue;
      restartDelay = RESTART_DELAY_MIN;
      emitText(transcript);
    }
  }

  function handleError(event) {
    const error = event && event.error;
    if (error !== 'not-allowed' && error !== 'service-not-allowed' && error !== 'audio-capture') {
      return;
    }
    if (permissionDenied) return;
    permissionDenied = true;
    shouldListen = false;
    active = false;
    startedAt = 0;
    clearRestartTimer();
    if (error === 'audio-capture') {
      emitStatus('未检测到可用麦克风，已停止语音识别。');
    } else {
      emitStatus('麦克风权限被拒绝，已停止语音识别。');
    }
    stopRecognitionInstance();
  }

  function handleSpeechStart() {
    const synth = getGlobal('speechSynthesis');
    let wasSpeaking = speaking;
    if (synth && typeof synth.speaking === 'boolean') {
      wasSpeaking = synth.speaking;
    }
    cancelSpeech();
    if (wasSpeaking) emitInterrupt();
  }

  if (recognition) {
    recognition.lang = RECOGNITION_LANG;
    recognition.continuous = true;
    recognition.interimResults = false;
    recognition.onstart = handleStart;
    recognition.onend = handleEnd;
    recognition.onresult = handleResult;
    recognition.onerror = handleError;
    recognition.onspeechstart = handleSpeechStart;
  }

  function configure({language, rate}) {
    if (recognition && !active) recognition.lang = language
    speechLanguage = language
    speechRate = rate
  }
  let speechLanguage = RECOGNITION_LANG, speechRate = 1
  function start() {
    if (!supported) {
      emitStatus('当前浏览器不支持语音识别，请使用文字输入。');
      return false;
    }
    if (active) return true;
    shouldListen = true;
    permissionDenied = false;
    restartDelay = RESTART_DELAY_MIN;
    clearRestartTimer();
    startRecognition();
    return true;
  }

  function stop() {
    shouldListen = false;
    const wasActive = active;
    active = false;
    startedAt = 0;
    clearRestartTimer();
    if (supported && wasActive) stopRecognitionInstance();
  }

  function speak(text) {
    const value = text == null ? '' : String(text).trim();
    if (!value) return false;
    const synth = getGlobal('speechSynthesis');
    const Utterance = getGlobal('SpeechSynthesisUtterance');
    if (!synth || typeof synth.speak !== 'function' || typeof Utterance !== 'function') {
      if (!synthesisUnavailableNotified) {
        synthesisUnavailableNotified = true;
        emitStatus('当前浏览器不支持语音朗读，请使用文字查看。');
      }
      return false;
    }
    let utterance = null;
    try {
      utterance = new Utterance(value);
      utterance.lang = speechLanguage;
      utterance.rate = speechRate;
      utterance.onstart = () => {
        if (currentUtterance === utterance) speaking = true;
      };
      const finish = () => {
        if (currentUtterance === utterance) {
          speaking = false;
          currentUtterance = null;
        }
      };
      utterance.onend = finish;
      utterance.onerror = finish;
      currentUtterance = utterance;
      speaking = true;
      synth.speak(utterance);
      return true;
    } catch {
      if (currentUtterance === utterance) {
        speaking = false;
        currentUtterance = null;
      }
      return false;
    }
  }

  function interrupt() {
    cancelSpeech();
  }

  return { configure, supported, start, stop, speak, interrupt };
}
