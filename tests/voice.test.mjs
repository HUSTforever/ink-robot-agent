import assert from 'node:assert/strict';
import { test } from 'node:test';

import { createVoice } from '../web/voice.js';

const GLOBAL_KEYS = [
  'SpeechRecognition',
  'webkitSpeechRecognition',
  'speechSynthesis',
  'SpeechSynthesisUtterance',
];

function setGlobal(t, key, value) {
  const had = Object.prototype.hasOwnProperty.call(globalThis, key);
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, key);
  if (value === undefined) {
    delete globalThis[key];
  } else {
    Object.defineProperty(globalThis, key, {
      value,
      configurable: true,
      writable: true,
    });
  }
  t.after(() => {
    if (had && descriptor) Object.defineProperty(globalThis, key, descriptor);
    else delete globalThis[key];
  });
}

function makeRecognitionClass() {
  const instances = [];
  class MockRecognition {
    constructor() {
      instances.push(this);
      this.lang = '';
      this.continuous = false;
      this.interimResults = true;
      this.startCalls = 0;
      this.stopCalls = 0;
      this.abortCalls = 0;
    }

    start() {
      this.startCalls += 1;
    }

    stop() {
      this.stopCalls += 1;
      this.onend?.();
    }

    abort() {
      this.abortCalls += 1;
    }

    emitResult(transcript, isFinal = true, resultIndex = 0) {
      const result = Object.assign([{ transcript }], { isFinal });
      this.onresult?.({ resultIndex, results: [result] });
    }

    emitError(error) {
      this.onerror?.({ error });
    }

    emitEnd() {
      this.onend?.({});
    }

    emitSpeechStart() {
      this.onspeechstart?.({});
    }
  }
  return { MockRecognition, instances };
}

function makeSynthesis() {
  return {
    speaking: false,
    spoken: [],
    cancelCalls: 0,
    speak(utterance) {
      this.spoken.push(utterance);
      this.speaking = true;
    },
    cancel() {
      this.cancelCalls += 1;
      this.speaking = false;
    },
  };
}

function installEnv(t, { recognition = true, webkit = false, synthesis = true } = {}) {
  for (const key of GLOBAL_KEYS) setGlobal(t, key, undefined);

  const { MockRecognition, instances } = makeRecognitionClass();
  if (recognition) setGlobal(t, 'SpeechRecognition', MockRecognition);
  if (webkit) setGlobal(t, 'webkitSpeechRecognition', MockRecognition);

  const synth = synthesis ? makeSynthesis() : null;
  if (synthesis) {
    setGlobal(t, 'speechSynthesis', synth);
    class MockUtterance {
      constructor(text) {
        this.text = text;
        this.lang = '';
      }
    }
    setGlobal(t, 'SpeechSynthesisUtterance', MockUtterance);
  }

  return { synth, instances };
}

test('缺少语音 API 时安全降级', (t) => {
  const env = installEnv(t, { recognition: false, synthesis: false });
  const statuses = [];
  const voice = createVoice({
    onText() {},
    onStatus: (message) => statuses.push(message),
    onInterrupt() {},
  });

  assert.equal(voice.supported, false);
  assert.equal(typeof voice.start, 'function');
  assert.equal(typeof voice.stop, 'function');
  assert.equal(typeof voice.speak, 'function');
  assert.equal(typeof voice.interrupt, 'function');

  assert.doesNotThrow(() => voice.start());
  assert.ok(statuses.length >= 1);
  assert.match(statuses[0], /[\u4e00-\u9fff]/);
  assert.equal(env.synth, null);

  assert.doesNotThrow(() => {
    voice.speak('你好');
    voice.interrupt();
    voice.stop();
  });
});

test('缺少识别 API 时仍可由语音合成朗读并提示中文状态', (t) => {
  const env = installEnv(t, { recognition: false, synthesis: true });
  const statuses = [];
  const voice = createVoice({
    onStatus: (message) => statuses.push(message),
  });

  assert.equal(voice.supported, false);
  voice.start();
  assert.match(statuses[0], /[\u4e00-\u9fff]/);

  assert.doesNotThrow(() => voice.speak('你好'));
  assert.equal(env.synth.spoken.length, 1);
  assert.equal(env.synth.spoken[0].text, '你好');
  assert.equal(env.synth.spoken[0].lang, 'zh-CN');

  assert.equal(env.instances.length, 0);
  assert.doesNotThrow(() => voice.interrupt());
  assert.doesNotThrow(() => voice.stop());
});

test('配置中文连续识别，start 幂等，stop 停止识别', (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const env = installEnv(t);
  const voice = createVoice({});
  const recognition = env.instances[0];

  assert.equal(voice.supported, true);
  assert.equal(recognition.lang, 'zh-CN');
  assert.equal(recognition.continuous, true);
  assert.equal(recognition.interimResults, false);

  voice.start();
  assert.equal(recognition.startCalls, 1);
  voice.start();
  assert.equal(recognition.startCalls, 1);

  voice.stop();
  assert.equal(recognition.stopCalls, 1);

  recognition.emitEnd();
  t.mock.timers.tick(10000);
  assert.equal(recognition.startCalls, 1);
});

test('仅处理最终识别结果并调用 onText', (t) => {
  const env = installEnv(t);
  const texts = [];
  const voice = createVoice({
    onText: (text) => texts.push(text),
  });
  const recognition = env.instances[0];
  voice.start();

  const interim = Object.assign([{ transcript: '暂停' }], { isFinal: false });
  recognition.onresult?.({ resultIndex: 0, results: [interim] });
  assert.deepEqual(texts, []);

  recognition.emitResult('  暂停  ', true);
  assert.deepEqual(texts, ['暂停']);

  const first = Object.assign([{ transcript: '继续' }], { isFinal: true });
  const second = Object.assign([{ transcript: '吧' }], { isFinal: true });
  recognition.onresult?.({ resultIndex: 0, results: [first, second] });
  assert.deepEqual(texts, ['暂停', '继续', '吧']);

  recognition.emitResult('   ', true);
  assert.deepEqual(texts, ['暂停', '继续', '吧']);

  const old = Object.assign([{ transcript: '旧' }], { isFinal: true });
  const fresh = Object.assign([{ transcript: '新' }], { isFinal: true });
  recognition.onresult?.({ resultIndex: 1, results: [old, fresh] });
  assert.deepEqual(texts, ['暂停', '继续', '吧', '新']);
});

test('onspeechstart 打断朗读，仅原先正在朗读时调用 onInterrupt', (t) => {
  const env = installEnv(t);
  let interrupts = 0;
  const voice = createVoice({
    onInterrupt: () => {
      interrupts += 1;
    },
  });
  const recognition = env.instances[0];
  const synth = env.synth;

  recognition.emitSpeechStart();
  assert.equal(interrupts, 0);
  assert.equal(synth.cancelCalls, 1);

  voice.speak('你好');
  assert.equal(synth.spoken.length, 1);
  assert.equal(synth.spoken[0].text, '你好');
  assert.equal(synth.spoken[0].lang, 'zh-CN');
  assert.equal(synth.speaking, true);

  recognition.emitSpeechStart();
  assert.equal(synth.cancelCalls, 2);
  assert.equal(synth.speaking, false);
  assert.equal(interrupts, 1);

  // 朗读已结束，再次开口不应再视为打断。
  synth.speaking = true;
  synth.spoken[0].onend?.();
  synth.speaking = false;
  recognition.emitSpeechStart();
  assert.equal(interrupts, 1);
});

test('interrupt 停止朗读且不触发 onInterrupt', (t) => {
  const env = installEnv(t);
  let interrupts = 0;
  const voice = createVoice({
    onInterrupt: () => {
      interrupts += 1;
    },
  });
  const synth = env.synth;

  voice.speak('第一句');
  const utterance = synth.spoken[0];
  assert.equal(synth.speaking, true);

  voice.interrupt();
  assert.equal(synth.cancelCalls, 1);
  assert.equal(synth.speaking, false);
  assert.equal(interrupts, 0);

  assert.doesNotThrow(() => utterance.onend?.());
  voice.speak('第二句');
  assert.equal(synth.spoken.length, 2);
  assert.equal(synth.spoken[1].text, '第二句');
});

test('权限失败时停止识别，仅提示一次中文状态且不自动重启', (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const env = installEnv(t);
  const statuses = [];
  const voice = createVoice({
    onStatus: (message) => statuses.push(message),
  });
  const recognition = env.instances[0];

  voice.start();
  recognition.emitError('not-allowed');

  assert.equal(statuses.length, 1);
  assert.match(statuses[0], /[\u4e00-\u9fff]/);
  assert.match(statuses[0], /权限/);
  assert.equal(recognition.stopCalls, 1);

  recognition.emitError('not-allowed');
  assert.equal(statuses.length, 1);

  recognition.emitEnd();
  t.mock.timers.tick(10000);
  assert.equal(recognition.startCalls, 1);
});

test('service-not-allowed 同样按权限失败处理', (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const env = installEnv(t);
  const statuses = [];
  const voice = createVoice({
    onStatus: (message) => statuses.push(message),
  });
  const recognition = env.instances[0];

  voice.start();
  recognition.emitError('service-not-allowed');

  assert.equal(statuses.length, 1);
  assert.match(statuses[0], /权限/);
  recognition.emitEnd();
  t.mock.timers.tick(10000);
  assert.equal(recognition.startCalls, 1);
});

test('stop 清除待重启定时器', (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const env = installEnv(t);
  const voice = createVoice({});
  const recognition = env.instances[0];

  voice.start();
  recognition.emitEnd();
  assert.equal(recognition.startCalls, 1);

  t.mock.timers.tick(100);
  assert.equal(recognition.startCalls, 1);

  voice.stop();
  t.mock.timers.tick(10000);
  assert.equal(recognition.startCalls, 1);
});

test('异常结束后按退避延时重启，重复结束不造成重启风暴', (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const env = installEnv(t);
  const voice = createVoice({});
  const recognition = env.instances[0];

  voice.start();
  assert.equal(recognition.startCalls, 1);

  recognition.emitEnd();
  assert.equal(recognition.startCalls, 1);
  t.mock.timers.tick(199);
  assert.equal(recognition.startCalls, 1);
  t.mock.timers.tick(1);
  assert.equal(recognition.startCalls, 2);

  recognition.emitEnd();
  t.mock.timers.tick(399);
  assert.equal(recognition.startCalls, 2);
  t.mock.timers.tick(1);
  assert.equal(recognition.startCalls, 3);

  recognition.emitEnd();
  recognition.emitEnd();
  t.mock.timers.tick(799);
  assert.equal(recognition.startCalls, 3);
  t.mock.timers.tick(1);
  assert.equal(recognition.startCalls, 4);
  t.mock.timers.tick(100000);
  assert.equal(recognition.startCalls, 4);

  recognition.emitResult('继续');
  recognition.emitEnd();
  t.mock.timers.tick(200);
  assert.equal(recognition.startCalls, 5);
});

test('支持 webkitSpeechRecognition 前缀实现', (t) => {
  const env = installEnv(t, { recognition: false, webkit: true });
  const voice = createVoice({});
  const recognition = env.instances[0];

  assert.equal(voice.supported, true);
  assert.equal(recognition.lang, 'zh-CN');
  assert.equal(recognition.continuous, true);

  voice.start();
  assert.equal(recognition.startCalls, 1);
});

test('缺少语音合成时识别与打断安全降级', (t) => {
  const env = installEnv(t, { synthesis: false });
  let interrupts = 0;
  const voice = createVoice({
    onInterrupt: () => {
      interrupts += 1;
    },
  });

  assert.equal(voice.supported, true);
  assert.doesNotThrow(() => voice.speak('你好'));
  assert.doesNotThrow(() => env.instances[0].emitSpeechStart());
  assert.equal(interrupts, 0);
  assert.doesNotThrow(() => voice.interrupt());
});
