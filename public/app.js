// voice-notes 프론트엔드.
// 녹음은 기본적으로 실시간 스트리밍(AudioWorklet → 16kHz PCM → WebSocket /ws/stream)으로 한다.
// 서버가 말하는 대로 텍스트를 확정해서 보내주고, 끝나면 전체를 다시 정밀 처리한 결과로 교체된다.
// AudioWorklet/WebSocket을 못 쓰는 환경에서는 예전 방식(녹음 후 업로드)으로 동작한다.

const TARGET_RATE = 16000;
const RECONNECT_LIMIT_MS = 110000; // 서버는 끊긴 세션을 120초 동안 기다린다

let activeViewId = null;
let rec = null; // 진행 중인 녹음 상태 (stream 또는 legacy)

const recBtns = document.querySelectorAll(".rec-btn");
const statusEls = document.querySelectorAll(".status-el");
const spkSelects = document.querySelectorAll(".spk-select");
const transcriptEl = document.querySelector(".result-transcript");
const summaryEl = document.querySelector(".result-summary");
const resultSpkEl = document.querySelector(".result-spk");
const resultSpkSelect = document.querySelector(".result-spk-select");
const histListEl = document.querySelector(".hist-list");
const histListMobileEl = document.querySelector(".hist-list-mobile");
const resultViewsEl = document.querySelector(".result-views");
const activityEls = document.querySelectorAll(".live-activity");

// ---------------------------------------------------------------------------
// 녹음 중 활동 표시: 마이크 음량 막대(클라이언트에서 바로)와 받아쓰기 상태(서버가 tick마다 알려 줌)
// ---------------------------------------------------------------------------
const LIVE_STATE = { listening: "듣는 중", transcribing: "받아쓰는 중", silence: "조용해요 · 듣는 중" };
let meterTimer = null;
function setLiveState(state) {
  activityEls.forEach(el => {
    const t = el.querySelector(".live-state");
    t.textContent = LIVE_STATE[state] || LIVE_STATE.listening;
    t.classList.toggle("on", state === "transcribing");
  });
}
function showActivity(on) {
  activityEls.forEach(el => el.hidden = !on);
  clearInterval(meterTimer);
  meterTimer = null;
  if (!on) return;
  setLiveState("listening");
  // 초당 약 12번만 그린다 (발열·배터리). 조용한 사무실(RMS 0.002)도 조금 움직이게 dB(log) 눈금: -70dB→0, -20dB→가득
  const recordOnly = rec && rec.recordOnly;
  meterTimer = setInterval(() => {
    if (!rec || rec.mode !== "stream") return;
    const db = 20 * Math.log10(Math.max(rec.level || 0, 1e-5));
    const pct = Math.max(0, Math.min(1, (db + 70) / 50)) * 100;
    activityEls.forEach(el => el.querySelector(".level-meter i").style.width = pct.toFixed(0) + "%");
    rec.level = (rec.level || 0) * 0.6;  // 다음 프레임이 없으면 천천히 내려간다
    if (recordOnly) {
      // 저전력: "● 녹음 중 경과 · 서버 저장 위치". 끊기면 다시 연결 중
      // 연결이 끊긴 걸 브라우저가 늦게 알 때가 있어서, 저장 위치가 3초 넘게 밀려도 끊긴 것으로 보여 준다
      const lag = (rec.produced - rec.acked) / TARGET_RATE;
      const saved = rec.ws && lag < 3 ? `서버에 저장됨 · ${fmtTime(rec.acked / TARGET_RATE)}까지`
        : `다시 연결 중 (녹음은 계속돼요) · 저장 ${fmtTime(rec.acked / TARGET_RATE)}까지`;
      activityEls.forEach(el => el.querySelector(".live-state").innerHTML =
        `<span class="rec-dot">●</span> 녹음 중 ${fmtTime(rec.produced / TARGET_RATE)} · ${saved}`);
    }
  }, recordOnly ? 200 : 80);
}

// 정밀 처리 진행 막대. 워커가 알려 준 받아쓴 초/받아쓸 초(말소리 구간만)로 그리고, 모르면 움직이는 막대만 보인다
function progressHtml(data) {
  const p = data.progress;
  if (!p || p.stage === "queued") {
    const why = p ? "GPU 차례를 기다리는 중" : "다듬는 중";
    return `<div class="progress indet"><i></i></div><div class="progress-text">${why}...</div>`;
  }
  if (p.stage === "diarize") {
    return `<div class="progress"><i style="width:97%"></i></div><div class="progress-text">화자를 나누는 중...</div>`;
  }
  const pct = p.total ? Math.min(95, Math.round(p.done / p.total * 95)) : 0;
  return `<div class="progress"><i style="width:${pct}%"></i></div>` +
    `<div class="progress-text">다듬는 중 ${pct}% (말소리 ${Math.round(p.total)}초 중 ${Math.round(p.done)}초)</div>`;
}
const transcriptCard = document.querySelector(".card-transcript");
const summaryCard = document.querySelector(".card-summary");

// 끝난 녹음은 요약만 먼저 보이고, 화자별 대화 줄과 화자 수 맞추기는 "대화 내용"에서 본다.
// 녹음 중(실시간 글자)과 녹음 후 업로드 중에는 둘 다 그대로 보인다.
let resultView = "summary";
let viewedId = null;
function applyResultView(recordShown) {
  resultViewsEl.hidden = !recordShown;
  transcriptCard.hidden = recordShown && resultView !== "transcript";
  summaryCard.hidden = recordShown && resultView !== "summary";
  resultViewsEl.querySelectorAll(".rv-btn").forEach(b => {
    b.classList.toggle("active", b.dataset.view === resultView);
    b.setAttribute("aria-selected", String(b.dataset.view === resultView));
  });
}
function setResultView(view) {
  resultView = view;
  applyResultView(true);
  resultViewsEl.scrollIntoView({ behavior: "smooth", block: "nearest" });
}
resultViewsEl.querySelectorAll(".rv-btn").forEach(b => b.addEventListener("click", () => setResultView(b.dataset.view)));

const SPEAKER_COLORS = ["#2563eb", "#16a34a", "#db2777", "#eab308", "#7c3aed",
                        "#0891b2", "#ea580c", "#4f46e5", "#65a30d", "#be123c"];

function setStatus(text) {
  statusEls.forEach(el => el.textContent = text || "");
}

function setRecordingUi(isRecording) {
  recBtns.forEach(btn => {
    btn.textContent = isRecording ? "녹음 중지" : "녹음 시작";
    btn.classList.toggle("recording", isRecording);
    btn.disabled = false;
  });
  spkSelects.forEach(s => s.disabled = isRecording);
  if (isRecording) {
    resultSpkEl.style.display = "none";
    viewedId = null;
    applyResultView(false);
  }
}

// 사이드바/모바일 두 곳의 화자 수 선택을 같은 값으로 맞춘다
spkSelects.forEach(sel => sel.addEventListener("change", () => {
  spkSelects.forEach(other => other.value = sel.value);
  // 끝난 녹음을 보고 있을 때 위쪽 칸을 바꾸면 그 녹음은 바뀌지 않는다: 결과 카드의 칸을 쓰라고 알려 준다
  if (resultSpkEl.style.display !== "none") {
    setStatus("이 값은 다음 녹음에 써요. 지금 결과는 '대화 내용'의 '화자 수 맞추기'에서 바꿔요.");
    setResultView("transcript");
    resultSpkEl.classList.add("flash");
    resultSpkEl.scrollIntoView({ behavior: "smooth", block: "center" });
    setTimeout(() => resultSpkEl.classList.remove("flash"), 2500);
  }
}));
const numSpeakers = () => Number(spkSelects[0]?.value || 0);

// 녹음 방식: live(실시간 받아쓰기) | record(저전력, 녹음만 하고 멈춘 뒤 한 번에 받아씀). 마지막에 고른 값을 기억한다
const modeSelects = document.querySelectorAll(".mode-select");
const recMode = () => modeSelects[0]?.value === "record" ? "record" : "live";
modeSelects.forEach(sel => {
  sel.value = localStorage.getItem("vn.mode") === "record" ? "record" : "live";
  sel.addEventListener("change", () => {
    modeSelects.forEach(o => o.value = sel.value);
    localStorage.setItem("vn.mode", sel.value);
  });
});
const fmtTime = sec => {
  sec = Math.floor(sec);
  const h = Math.floor(sec / 3600), m = Math.floor(sec / 60) % 60, s2 = String(sec % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${s2}` : `${m}:${s2}`;
};

// 단계마다 시간 제한을 둔다. 안드로이드 Chrome/Edge는 처음 권한 창을 거치면 소리 장치 준비가 끝나지 않고
// 멈춘 채로 남을 때가 있어서(버튼 반응 없음), 멈추면 화면에 이유를 보여 주고 다른 방식으로 넘어간다.
const STEP_TIMEOUT_MS = 4000;
function withTimeout(promise, ms, what) {
  let timer;
  return Promise.race([
    promise,
    new Promise((_, reject) => { timer = setTimeout(() => reject(new Error(`${what} 시간 초과`)), ms); }),
  ]).finally(() => clearTimeout(timer));
}

// 소리 장치(AudioContext)는 버튼을 누른 직후(첫 await 전)에 만들고 깨운다. 권한 창을 거친 뒤에 만들면
// 브라우저가 사용자 동작으로 보지 않아 resume()이 끝나지 않을 수 있다.
function createAudioContext() {
  if (!window.AudioContext) return null;
  let ctx;
  try { ctx = new AudioContext({ sampleRate: TARGET_RATE }); } catch (e) { ctx = new AudioContext(); }
  ctx.resume().catch(() => {});
  return ctx;
}

recBtns.forEach(btn => btn.addEventListener("click", async () => {
  if (rec) {
    recBtns.forEach(b => b.disabled = true);
    if (rec.mode === "stream") await stopStream();
    else rec.mediaRecorder.stop();
    return;
  }
  if (recBtns[0].disabled) return; // 준비 중에 또 누름
  recBtns.forEach(b => b.disabled = true);
  setStatus("마이크 준비 중...");
  const useStream = !!(window.AudioWorkletNode && window.WebSocket);
  const ctx = useStream ? createAudioContext() : null;
  let stream;
  try {
    // 대면 대화 + 스피커로 재생되는 소리(라디오 등)까지 잡아야 해서, 브라우저의 에코 캔슬링/잡음
    // 억제를 끈다. 켜져 있으면 "내 스피커에서 나는 소리"로 인식해 오히려 지워버린다.
    stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false },
    });
  } catch (e) {
    if (ctx) ctx.close().catch(() => {});
    recBtns.forEach(b => b.disabled = false);
    setStatus("마이크 접근 권한이 필요해요: " + e.message);
    return;
  }
  activeViewId = null;
  if (useStream && ctx) {
    try {
      await startStream(stream, ctx);
      return;
    } catch (e) {
      console.warn("실시간 모드를 쓸 수 없어 녹음 후 업로드 방식으로 전환:", e);
      ctx.close().catch(() => {});
      if (rec) { try { rec.ws && rec.ws.close(); rec.audio.ctx.close(); } catch (_) {} rec = null; }
      setStatus(`실시간 변환을 시작하지 못했어요 (${e.message}). 녹음 후 변환 방식으로 녹음해요.`);
      startLegacy(stream, true);
      return;
    }
  }
  startLegacy(stream);
}));

// ---------------------------------------------------------------------------
// 실시간 스트리밍
// ---------------------------------------------------------------------------

const WORKLET_SRC = `
class PcmCapture extends AudioWorkletProcessor {
  constructor() { super(); this.parts = []; this.len = 0; }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (ch) {
      this.parts.push(new Float32Array(ch)); this.len += ch.length;
      if (this.len >= sampleRate / 10) {              // 약 100ms마다 메인 스레드로
        const out = new Float32Array(this.len); let o = 0;
        for (const p of this.parts) { out.set(p, o); o += p.length; }
        this.port.postMessage(out, [out.buffer]); this.parts = []; this.len = 0;
      }
    }
    return true;
  }
}
registerProcessor("pcm-capture", PcmCapture);`;

// 브라우저가 16kHz AudioContext를 못 만들 때만 쓰는 선형 보간 리샘플러 (프레임 사이 위치를 이어서 기억)
function makeResampler(inRate) {
  if (inRate === TARGET_RATE) return x => x;
  const step = inRate / TARGET_RATE;
  let t = 0, prev = 0;
  return x => {
    const n = Math.max(0, Math.floor((x.length - 1 - t) / step) + 1);
    const out = new Float32Array(n);
    for (let k = 0; k < n; k++) {
      const p = t + k * step, i = Math.floor(p), f = p - i;
      const a = i < 0 ? prev : x[i];
      const b = i + 1 < x.length ? x[i + 1] : x[x.length - 1];
      out[k] = a + (b - a) * f;
    }
    t = t + n * step - x.length;
    prev = x[x.length - 1];
    return out;
  };
}

function toInt16(f32) {
  const out = new Int16Array(f32.length);
  for (let i = 0; i < f32.length; i++) {
    const v = Math.max(-1, Math.min(1, f32[i]));
    out[i] = v < 0 ? v * 32768 : v * 32767;
  }
  return out;
}

async function openAudio(stream, ctx) {
  // 가능하면 브라우저가 16kHz로 바로 리샘플링하게 한다 (품질이 더 좋음). 안 되면 기본 샘플레이트 + 직접 변환.
  // ctx는 클릭 직후 만든 것 (createAudioContext). 16kHz ctx에 마이크를 못 붙이는 브라우저만 여기서 새로 만든다.
  let source;
  try {
    source = ctx.createMediaStreamSource(stream);
  } catch (e) {
    ctx.close().catch(() => {});
    ctx = new AudioContext();
    source = ctx.createMediaStreamSource(stream);
  }
  const url = URL.createObjectURL(new Blob([WORKLET_SRC], { type: "application/javascript" }));
  try {
    await withTimeout(ctx.audioWorklet.addModule(url), STEP_TIMEOUT_MS, "소리 처리 장치 불러오기");
  } finally {
    URL.revokeObjectURL(url);
  }
  const node = new AudioWorkletNode(ctx, "pcm-capture");
  source.connect(node);
  // 일부 브라우저는 출력에 연결되지 않은 노드를 돌리지 않아서, 무음으로 출력에 붙여둔다
  const mute = ctx.createGain();
  mute.gain.value = 0;
  node.connect(mute).connect(ctx.destination);
  if (ctx.state !== "running") await withTimeout(ctx.resume(), STEP_TIMEOUT_MS, "소리 장치 켜기");
  return { ctx, node, resample: makeResampler(ctx.sampleRate) };
}

function wsUrl(params) {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const q = new URLSearchParams(params).toString();
  return `${proto}://${location.host}/ws/stream${q ? "?" + q : ""}`;
}

async function requestWakeLock() {
  try {
    if (navigator.wakeLock && rec) rec.wakeLock = await navigator.wakeLock.request("screen");
  } catch (e) { /* 지원 안 하면 무시 */ }
}
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && rec && rec.mode === "stream") requestWakeLock();
});

async function startStream(stream, ctx) {
  const audio = await openAudio(stream, ctx);
  const recordOnly = recMode() === "record";
  rec = {
    mode: "stream", stream, audio, recordOnly,
    id: null, ws: null,
    queue: [],        // 서버가 아직 받았다고 확인하지 않은 프레임 {start, end, data(Int16Array)}
    produced: 0,      // 지금까지 만든 샘플 수
    acked: 0,         // 서버가 받았다고 확인한 샘플 수
    lines: [], open: { speaker: null, text: "" }, tentative: "",
    stopping: false, finalMsg: null, disconnectedAt: null, wakeLock: null,
  };
  audio.node.port.onmessage = e => onAudioFrame(audio.resample(e.data));

  setStatus("서버에 연결하는 중...");
  await connect(recordOnly ? { num_speakers: numSpeakers(), mode: "record" } : { num_speakers: numSpeakers() }, true);
  setRecordingUi(true);
  showActivity(true);
  if (recordOnly) {
    setStatus("녹음 중 · 저전력 (받아쓰기는 멈춘 뒤에)");
    transcriptEl.innerHTML = `<div class="empty-hint">저전력 모드예요. 녹음만 하고, 멈추면 한 번에 받아써요.</div>`;
    summaryEl.innerHTML = `<div class="empty-hint">녹음이 끝나면 받아쓰고 정리해요.</div>`;
  } else {
    setStatus("녹음 중 · 실시간 변환");
    renderLive();
  }
  requestWakeLock();
}

function onAudioFrame(f32) {
  if (!rec || rec.mode !== "stream" || rec.stopping || !f32.length) return;
  let sum = 0;
  for (let i = 0; i < f32.length; i++) sum += f32[i] * f32[i];
  rec.level = Math.max(rec.level || 0, Math.sqrt(sum / f32.length));
  const data = toInt16(f32);
  const frame = { start: rec.produced, end: rec.produced + data.length, data };
  rec.produced = frame.end;
  rec.queue.push(frame);
  if (rec.ws && rec.ws.readyState === WebSocket.OPEN && rec.id) rec.ws.send(data.buffer);
}

function dropAcked(received) {
  rec.acked = Math.max(rec.acked, received);
  while (rec.queue.length && rec.queue[0].end <= rec.acked) rec.queue.shift();
}

function resendPending() {
  // 재연결 직후: 서버가 받은 지점 이후의 오디오를 순서대로 다시 보낸다
  for (const f of rec.queue) {
    const data = f.start < rec.acked ? f.data.subarray(rec.acked - f.start) : f.data;
    if (data.length) rec.ws.send(data.slice().buffer);
  }
}

function connect(params, first) {
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(wsUrl(params));
    ws.binaryType = "arraybuffer";
    let opened = false;
    const timer = setTimeout(() => { if (!opened) { ws.close(); reject(new Error("연결 시간 초과")); } }, 5000);

    ws.onmessage = ev => {
      const m = JSON.parse(ev.data);
      if (m.type === "session") {
        opened = true;
        clearTimeout(timer);
        rec.ws = ws;
        rec.id = m.id;
        rec.disconnectedAt = null;
        dropAcked(m.received);
        resendPending();
        if (!first) setStatus("녹음 중 · 다시 연결됨");
        resolve();
      } else if (m.type === "ack") {
        dropAcked(m.received);
      } else if (m.type === "update") {
        rec.lines.splice(m.from, rec.lines.length - m.from, ...m.lines);
        rec.open = m.open;
        rec.tentative = m.tentative;
        renderLive();
      } else if (m.type === "state") {
        setLiveState(m.state);
      } else if (m.type === "warning") {
        setStatus(m.message);
      } else if (m.type === "final") {
        rec.finalMsg = m;
      } else if (m.type === "error") {
        setStatus(m.message);
      }
    };
    ws.onclose = () => {
      clearTimeout(timer);
      if (!opened) { reject(new Error("연결 실패")); return; }
      if (!rec || rec.ws !== ws) return;
      rec.ws = null;
      if (rec.finalMsg) return;        // 정상 종료
      scheduleReconnect();
    };
  });
}

function scheduleReconnect() {
  if (!rec || rec.mode !== "stream") return;
  if (rec.disconnectedAt === null) rec.disconnectedAt = Date.now();
  const elapsed = Date.now() - rec.disconnectedAt;
  if (elapsed > RECONNECT_LIMIT_MS) {
    setStatus("서버와 연결이 끊겼어요. 연결 전까지 녹음된 부분은 저장돼 있어요.");
    abortStream();
    return;
  }
  setStatus("연결이 끊겨서 다시 연결하는 중... (녹음은 계속돼요)");
  const delay = Math.min(5000, 1000 * Math.pow(2, Math.floor(elapsed / 3000)));
  setTimeout(async () => {
    if (!rec || rec.ws) return;
    try {
      await connect({ resume: rec.id }, false);
    } catch (e) {
      scheduleReconnect();
    }
  }, delay);
}

function releaseAudio() {
  showActivity(false);
  try { rec.audio.node.port.onmessage = null; rec.audio.ctx.close(); } catch (e) {}
  rec.stream.getTracks().forEach(t => t.stop());
  if (rec.wakeLock) rec.wakeLock.release().catch(() => {});
}

function abortStream() {
  const id = rec.id;
  releaseAudio();
  rec = null;
  setRecordingUi(false);
  if (id) pollRecording(id);
}

// ---------------------------------------------------------------------------
// 용어집
// ---------------------------------------------------------------------------

const glChipsEl = document.querySelector(".gl-chips");
const glHistoryEl = document.querySelector(".gl-history");
const glCountEl = document.querySelector(".gl-count");
const glForm = document.querySelector(".gl-form");

const GL_STATUS = { ok: "갱신", skipped: "건너뜀", error: "실패" };

function renderGlossary(g) {
  const inPrompt = new Set(g.prompt.split(", ").filter(Boolean));
  glCountEl.textContent = `· 힌트 ${inPrompt.size}개 / 전체 ${g.terms.length}개`;
  glChipsEl.innerHTML = g.terms.map(t => {
    const cls = ["gl-chip", t.source === "manual" ? "manual" : t.source === "ai" ? "ai" : "", inPrompt.has(t.term) ? "" : "out"].join(" ");
    const tip = [`${t.count}회 등장`, t.misheard_as.length ? `잘못 받아쓴 표기: ${t.misheard_as.join(", ")}` : ""].filter(Boolean).join(" · ");
    return `<span class="${cls}" title="${escapeHtml(tip)}">${escapeHtml(t.term)}<button data-term="${escapeHtml(t.term)}" title="삭제">×</button></span>`;
  }).join("") || `<div class="empty-hint">아직 용어가 없어요.</div>`;
  glChipsEl.querySelectorAll("button[data-term]").forEach(b => b.addEventListener("click", async () => {
    renderGlossary(await safeFetchJson(`/api/glossary/terms/${encodeURIComponent(b.dataset.term)}`, { method: "DELETE" }));
  }));
  const hist = g.history.slice(0, 5).map(h => {
    const what = h.status === "ok"
      ? [h.added.length ? `추가 ${h.added.join(", ")}` : "", h.confirmed.length ? `확인 ${h.confirmed.length}개` : ""].filter(Boolean).join(" · ") || "변화 없음"
      : h.note;
    return `${h.at.replace("T", " ").slice(5, 16)} ${GL_STATUS[h.status] || h.status}: ${escapeHtml(what)}`;
  });
  glHistoryEl.innerHTML = (g.ai_enabled ? "" : "AI 자동 갱신 꺼짐: .env에 ANTHROPIC_API_KEY를 넣으면 켜져요.<br>") + hist.join("<br>");
}

async function loadGlossary() {
  try { renderGlossary(await safeFetchJson("/api/glossary")); } catch (e) { /* 다음에 다시 */ }
}

glForm.addEventListener("submit", async e => {
  e.preventDefault();
  const term = glForm.term.value.trim();
  if (!term) return;
  const form = new FormData();
  form.append("term", term);
  renderGlossary(await safeFetchJson("/api/glossary/terms", { method: "POST", body: form }));
  glForm.term.value = "";
});

loadGlossary();

async function stopStream() {
  rec.stopping = true;
  releaseAudio();
  setStatus("마무리하는 중...");
  // 연결이 끊겨 있으면 다시 붙을 때까지 기다렸다가(남은 오디오를 먼저 보낸 뒤) 종료를 알린다
  const deadline = Date.now() + 30000;
  while (!(rec.ws && rec.ws.readyState === WebSocket.OPEN) && Date.now() < deadline) {
    await new Promise(r => setTimeout(r, 300));
  }
  const id = rec.id;
  if (rec.ws && rec.ws.readyState === WebSocket.OPEN) {
    rec.ws.send(JSON.stringify({ type: "stop" }));
    const waitUntil = Date.now() + 60000;
    while (!rec.finalMsg && Date.now() < waitUntil) await new Promise(r => setTimeout(r, 100));
  }
  if (rec.finalMsg) {
    rec.lines = rec.finalMsg.lines;
    rec.open = { speaker: null, text: "" };
    rec.tentative = "";
    renderLive();
  }
  rec = null;
  setRecordingUi(false);
  loadHistory();
  if (id) pollRecording(id);
}

function lineHtml(speaker, html, pending) {
  const label = speaker ? `화자 ${speaker}` : "…";
  const color = speaker ? speakerColorByNum(speaker) : "#9ca3af";
  return `<div class="transcript-line">
    <div class="avatar${pending ? " pending" : ""}" style="background:${color}">${speaker || "…"}</div>
    <div><div class="name" style="color:${color}">${escapeHtml(label)}</div><div class="text">${html}</div></div>
  </div>`;
}

function renderLive() {
  if (!rec || rec.recordOnly) return;
  const atBottom = transcriptEl.getBoundingClientRect().bottom <= window.innerHeight + 80;
  let html = rec.lines.map(l => lineHtml(l.speaker, escapeHtml(l.text), false)).join("");
  const openText = rec.open.text ? escapeHtml(rec.open.text) : "";
  const tent = rec.tentative ? `<span class="tentative">${openText ? " " : ""}${escapeHtml(rec.tentative)}</span>` : "";
  if (openText || tent) {
    const last = rec.lines[rec.lines.length - 1];
    // 화자가 아직 안 정해졌으면 직전 화자 자리에 흐리게 표시
    html += lineHtml(rec.open.speaker || (openText ? null : last && last.speaker), openText + tent, true);
  }
  transcriptEl.innerHTML = html || `<div class="empty-hint">듣는 중...</div>`;
  summaryEl.innerHTML = `<div class="empty-hint">녹음이 끝나면 정리하고 요약해요.</div>`;
  if (atBottom && rec.lines.length) transcriptEl.lastElementChild?.scrollIntoView({ block: "end" });
}

// ---------------------------------------------------------------------------
// 예전 방식: 녹음 후 업로드 (실시간 모드를 못 쓰는 브라우저용)
// ---------------------------------------------------------------------------

function pickMimeType() {
  const candidates = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4"];
  return candidates.find(t => window.MediaRecorder && MediaRecorder.isTypeSupported(t)) || "";
}

function startLegacy(stream, fellBack = false) {
  const mimeType = pickMimeType();
  const mediaRecorder = new MediaRecorder(stream, mimeType ? { mimeType } : undefined);
  rec = { mode: "legacy", stream, mediaRecorder, chunks: [] };
  mediaRecorder.ondataavailable = e => { if (e.data.size) rec.chunks.push(e.data); };
  mediaRecorder.onstop = onLegacyStop;
  mediaRecorder.start(1000);
  setRecordingUi(true);
  setStatus(fellBack ? "녹음 중 · 실시간 변환을 켜지 못해 멈추면 한 번에 변환해요" : "녹음 중... (멈추면 변환해요)");
  const why = fellBack ? "실시간 변환을 시작하지 못해서" : "이 브라우저는 실시간 변환을 지원하지 않아서";
  transcriptEl.innerHTML = `<div class="empty-hint">녹음 중이에요. ${why}, 멈추면 한 번에 변환해요.</div>`;
}

async function onLegacyStop() {
  const { stream, mediaRecorder, chunks } = rec;
  rec = null;
  stream.getTracks().forEach(t => t.stop());
  setRecordingUi(false);

  const blob = new Blob(chunks, { type: mediaRecorder.mimeType || "audio/webm" });
  setStatus("업로드 중...");
  renderResult({ status: "transcribing", transcript: null, summary: null });

  const form = new FormData();
  const ext = blob.type.includes("mp4") ? "mp4" : "webm";
  form.append("audio", blob, `recording.${ext}`);
  form.append("num_speakers", String(numSpeakers()));

  try {
    const data = await safeFetchJson("/api/recordings", { method: "POST", body: form });
    await pollRecording(data.id);
  } catch (e) {
    setStatus("업로드 실패 (네트워크 확인 후 다시 녹음해주세요): " + e.message);
  }
}

// ---------------------------------------------------------------------------
// 결과 조회/표시
// ---------------------------------------------------------------------------

const STATUS_LABEL = {
  recording: "녹음 중",
  transcribing: "텍스트 변환 중...",
  summarizing: "요약 중...",
  queued: "다시 처리 대기 중",
  done: "완료",
  error: "처리 실패",
};

function statusLabel(data) {
  if (data.live && data.status === "transcribing") return "더 정확하게 다듬는 중...";
  return STATUS_LABEL[data.status] || data.status;
}

// 무료 터널 특성상 응답이 간헐적으로 HTML 에러 페이지로 올 때가 있어서, 실패하면 몇 번 더 시도해본다.
async function safeFetchJson(url, options, retries = 2) {
  for (let i = 0; i <= retries; i++) {
    try {
      const res = await fetch(url, options);
      const contentType = res.headers.get("content-type") || "";
      if (!contentType.includes("application/json")) throw new Error("일시적 연결 문제");
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "요청 실패");
      return data;
    } catch (e) {
      if (i === retries) throw e;
      await new Promise(r => setTimeout(r, 1000 * (i + 1)));
    }
  }
}

async function pollRecording(id) {
  activeViewId = id;
  for (;;) {
    if (activeViewId !== id) return; // 사용자가 다른 기록을 보러 이동함 - 화면 덮어쓰기 중단
    let data;
    try {
      data = await safeFetchJson(`/api/recordings/${id}`);
    } catch (e) {
      if (activeViewId !== id) return;
      setStatus("연결 불안정, 재확인 중...");
      await new Promise(r => setTimeout(r, 2000));
      continue;
    }
    if (activeViewId !== id) return;
    setStatus(statusLabel(data));
    renderResult(data);
    if (data.status === "done" || data.status === "error") {
      loadHistory();
      return;
    }
    await new Promise(r => setTimeout(r, 1500));
  }
}

async function retryRecording(id) {
  setStatus("다시 시도하는 중...");
  try {
    const data = await safeFetchJson(`/api/recordings/${id}/retry`, { method: "POST" });
    await pollRecording(data.id);
  } catch (e) {
    setStatus("재시도 요청 실패, 버튼을 다시 눌러주세요.");
  }
}

function escapeHtml(s) {
  return s.replace(/[&<>]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c]));
}

function speakerColorByNum(n) {
  return SPEAKER_COLORS[(Number(n) - 1 + SPEAKER_COLORS.length) % SPEAKER_COLORS.length];
}

function speakerColor(name) {
  const num = name.replace(/[^0-9]/g, "");
  if (num) return speakerColorByNum(num);
  const idx = [...name].reduce((a, c) => a + c.charCodeAt(0), 0) % SPEAKER_COLORS.length;
  return SPEAKER_COLORS[idx];
}

function renderTranscript(text) {
  const lines = text.split("\n").filter(l => l.trim());
  const speakerLine = /^\[(.+?)\]\s*(.*)$/;
  const matched = lines.map(l => l.match(speakerLine));
  if (lines.length && matched.every(Boolean)) {
    return matched.map(m => {
      const [, speaker, body] = m;
      const color = speakerColor(speaker);
      const initial = speaker.replace(/[^0-9]/g, "") || speaker[0];
      return `<div class="transcript-line">
        <div class="avatar" style="background:${color}">${escapeHtml(initial)}</div>
        <div><div class="name" style="color:${color}">${escapeHtml(speaker)}</div><div class="text">${escapeHtml(body)}</div></div>
      </div>`;
    }).join("");
  }
  return `<div class="transcript-line"><div class="text">${escapeHtml(text)}</div></div>`;
}

function glossaryAddedHtml(data) {
  const g = data.glossary_update;
  if (!g || g.status !== "ok" || !(g.added || []).length) return "";
  return `<div class="gl-added">이번 녹음으로 용어집에 추가: ${g.added.map(escapeHtml).join(", ")}</div>`;
}

// 녹음 후 화자 수 선택: 정밀 처리가 찾은 목소리 묶음(data.voices개)을 고른 인원수로 다시 묶는다.
// 처리 중이거나 목소리 묶음 정보가 없는 예전 기록이면 숨긴다.
function renderSpeakerPicker(data) {
  if (rec || data.status !== "done" || !data.voices) {
    resultSpkEl.style.display = "none";
    return;
  }
  const opts = [`<option value="0">자동</option>`];
  for (let n = 1; n <= data.voices; n++) opts.push(`<option value="${n}">${n}명</option>`);
  resultSpkSelect.innerHTML = opts.join("");
  // 녹음 전에 목소리 묶음 수보다 많은 인원을 골랐으면 합칠 것이 없으니 묶음 수로 보여준다
  resultSpkSelect.value = String(Math.min(data.num_speakers || 0, data.voices));
  resultSpkSelect.disabled = false;
  resultSpkSelect.dataset.id = data.id;
  resultSpkEl.querySelector(".result-spk-hint").textContent =
    `지금 ${data.speakers || 1}명 · 찾은 목소리 ${data.voices}개`;
  resultSpkEl.style.display = "";
}

resultSpkSelect.addEventListener("change", async () => {
  const id = resultSpkSelect.dataset.id;
  const form = new FormData();
  form.append("num_speakers", resultSpkSelect.value);
  resultSpkSelect.disabled = true;
  setStatus("화자를 다시 묶는 중...");
  try {
    const data = await safeFetchJson(`/api/recordings/${id}/speakers`, { method: "POST", body: form }, 0);
    if (activeViewId !== id) return;
    setStatus(statusLabel(data));
    renderResult(data);
    loadHistory();
    if (data.status === "summarizing") pollRecording(id);
  } catch (e) {
    setStatus("화자 수 변경 실패: " + e.message);
    resultSpkSelect.disabled = false;
  }
});

function renderResult(data) {
  if (data.id !== viewedId) resultView = "summary"; // 다른 기록을 열면 요약부터
  viewedId = data.id || null;
  applyResultView(!!data.id && !rec);
  renderSpeakerPicker(data);
  const refining = data.live && (data.status === "transcribing" || data.status === "summarizing");
  if (data.transcript) {
    transcriptEl.innerHTML = renderTranscript(data.transcript) +
      (refining && data.status === "transcribing"
        ? `<div class="refine-hint">실시간 결과예요. 전체를 다시 들으며 더 정확하게 다듬는 중이에요.</div>${progressHtml(data)}` : "");
  } else if (data.status === "recording") {
    transcriptEl.innerHTML = `<div class="empty-hint">녹음 중인 기록이에요.</div>`;
  } else {
    transcriptEl.innerHTML = `<div class="empty-hint">${data.status === "transcribing" ? "텍스트 변환 중..." : "아직 녹음된 내용이 없어요."}</div>`;
  }

  const openBtn = label => data.transcript ? `<button class="btn btn-ghost open-transcript">${label}</button>` : "";
  if (data.status === "summarizing") {
    summaryEl.innerHTML = `<div class="empty-hint">요약 처리 중...</div>` + openBtn("대화 내용 보기");
  } else if (data.status === "done") {
    summaryEl.innerHTML = (data.summary
      ? `<pre class="summary-body">${escapeHtml(data.summary)}</pre>`
      : `<div class="empty-hint">요약이 없어요 (ANTHROPIC_API_KEY를 넣으면 자동으로 요약해요).</div>` + openBtn("대화 내용 보기"))
      + glossaryAddedHtml(data);
    loadGlossary();
  } else if (data.status === "error") {
    summaryEl.innerHTML = `
      <p class="error-text">처리 실패: ${escapeHtml(data.error || "알 수 없는 오류")}</p>
      <button class="retry-btn" id="retryBtn">다시 시도</button>`;
    const retryBtn = document.getElementById("retryBtn");
    if (retryBtn) retryBtn.addEventListener("click", () => retryRecording(data.id));
  } else if (data.status === "transcribing" && data.id) {
    summaryEl.innerHTML = `<div class="empty-hint">${data.live ? "녹음 전체를 다시 들으며 더 정확하게 다듬는 중이에요." : "텍스트로 바꾸는 중이에요."}
      끝나면 요약해요.</div>` + progressHtml(data) + openBtn(data.live ? "대화 내용 보기 (실시간 결과)" : "대화 내용 보기");
  } else {
    summaryEl.innerHTML = `<div class="empty-hint">전사가 끝나면 자동으로 요약돼요.</div>`;
  }
  if (data.status === "queued") {
    summaryEl.innerHTML = `<div class="empty-hint">다시 처리 차례를 기다리는 중이에요. 실시간 받아쓰기 중인 녹음이 끝나면 시작해요.</div>` +
      progressHtml({}) + openBtn("대화 내용 보기 (지금 결과)");
  }
  if ((data.status === "done" || data.status === "error") && data.id) {
    // 지금 용어집·거르기로 처음부터 다시 받아쓰기. 덮어쓰기 전 결과는 하나 보관해 되돌릴 수 있다
    summaryEl.insertAdjacentHTML("beforeend", `<div class="reproc-row">
      <button class="btn btn-ghost reproc-btn">다시 처리</button>
      ${data.prev ? `<button class="btn btn-ghost restore-btn">이전 결과로 되돌리기</button>` : ""}</div>`);
    summaryEl.querySelector(".reproc-btn").addEventListener("click", () => reprocessRecording(data.id));
    const rb = summaryEl.querySelector(".restore-btn");
    if (rb) rb.addEventListener("click", () => restoreRecording(data.id));
  }
  const ob = summaryEl.querySelector(".open-transcript");
  if (ob) ob.addEventListener("click", () => setResultView("transcript"));
}

async function reprocessRecording(id) {
  if (!confirm("지금 용어집과 설정으로 처음부터 다시 받아쓸까요? 지금 결과는 하나 보관해서 되돌릴 수 있어요.")) return;
  try {
    await safeFetchJson(`/api/recordings/${id}/reprocess`, { method: "POST" }, 0);
    setStatus("다시 처리 대기 중");
    loadHistory();
    pollRecording(id);
  } catch (e) {
    setStatus("다시 처리 요청 실패: " + e.message);
  }
}

async function restoreRecording(id) {
  if (!confirm("다시 처리하기 전 결과로 되돌릴까요?")) return;
  try {
    const data = await safeFetchJson(`/api/recordings/${id}/restore`, { method: "POST" }, 0);
    setStatus("이전 결과로 되돌렸어요");
    renderResult(data);
    loadHistory();
  } catch (e) {
    setStatus("되돌리기 실패: " + e.message);
  }
}

// 처리 중인 기록이 목록에 남아 있으면 끝날 때까지 목록을 스스로 다시 읽는다.
// 결과 화면 폴링(pollRecording)은 다른 기록을 보러 가면 멈춰서, 그것만 믿으면 목록이 "텍스트 변환 중"에 머물렀다.
const PENDING = new Set(["transcribing", "summarizing", "queued"]);  // recording은 비정상 종료로 남을 수 있어 넣지 않는다
let historyTimer = null;

async function loadHistory() {
  clearTimeout(historyTimer);
  historyTimer = null;
  let items;
  try {
    items = await safeFetchJson("/api/recordings");
  } catch (e) {
    historyTimer = setTimeout(loadHistory, 5000);
    return;
  }
  if (items.some(i => PENDING.has(i.status))) historyTimer = setTimeout(loadHistory, 3000);
  const label = i => (STATUS_LABEL[i.status] && i.status !== "done") ? STATUS_LABEL[i.status].replace("...", "") : (i.status === "done" ? "완료" : i.status);
  const rowsHtml = items.map(i => `
    <div class="hist-item-src" data-id="${i.id}">
      <span>${i.created_at.replace("T", " ").slice(5, 16)}</span>
      <span class="meta">${label(i)}${i.speakers ? ` · ${i.speakers}명` : ""}</span>
    </div>
  `).join("") || "<div class='empty-hint'>아직 기록이 없어요.</div>";

  histListEl.innerHTML = rowsHtml.replaceAll('class="hist-item-src"', 'class="hist-item"');
  histListMobileEl.innerHTML = (items.map(i => `
    <div class="row" data-id="${i.id}"><span>${i.created_at.replace("T", " ").slice(5, 16)}</span><span class="badge">${label(i)}</span></div>
  `).join("")) || "<div class='empty-hint'>아직 기록이 없어요.</div>";

  [...histListEl.querySelectorAll("[data-id]"), ...histListMobileEl.querySelectorAll("[data-id]")].forEach(el => {
    el.addEventListener("click", async () => {
      if (rec) return; // 녹음 중에는 화면을 바꾸지 않는다
      activeViewId = el.dataset.id; // 다른 녹음을 보러 이동 - 기존 폴링이 이 화면을 덮어쓰지 않게 함
      const data = await safeFetchJson(`/api/recordings/${el.dataset.id}`);
      if (activeViewId !== el.dataset.id) return; // 그 사이 또 다른 항목을 클릭했으면 무시
      setStatus(statusLabel(data));
      renderResult(data);
      if (data.status === "transcribing" || data.status === "summarizing") {
        pollRecording(el.dataset.id);
      }
      // 스크롤은 창이 아니라 .main 안에서 일어난다 (폰에서 아래쪽 "지난 기록"을 누르면 결과가 위에 있어 안 보였다)
      document.querySelector(".main").scrollTo({ top: 0, behavior: "smooth" });
    });
  });
}

// 기능 탭 전환. 녹음 중에도 바꿀 수 있고, 탭을 바꿔도 녹음과 화면 갱신은 계속된다.
document.querySelectorAll(".tab").forEach(tab => tab.addEventListener("click", () => {
  document.querySelectorAll(".tab").forEach(t => {
    t.classList.toggle("active", t === tab);
    t.setAttribute("aria-selected", String(t === tab));
  });
  document.querySelectorAll(".tab-panel").forEach(p => p.hidden = p.dataset.panel !== tab.dataset.tab);
}));

loadHistory();
