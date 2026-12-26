// voice-notes 프론트엔드.
// 녹음은 기본적으로 실시간 스트리밍(AudioWorklet → 16kHz PCM → WebSocket /ws/stream)으로 한다.
// 서버가 말하는 대로 텍스트를 확정해서 보내주고, 끝나면 전체를 다시 정밀 처리한 결과로 교체된다.
// AudioWorklet/WebSocket을 못 쓰는 환경에서는 예전 방식(녹음 후 업로드)으로 동작한다.

const TARGET_RATE = 16000;
// 서버는 끊긴 세션을 실시간 120초, 저전력 600초 동안 기다린다 (STREAM_RESUME_SEC / STREAM_RECORD_RESUME_SEC)
const reconnectLimitMs = recordOnly => recordOnly ? 590000 : 110000;

// ---------------------------------------------------------------------------
// 휴대폰 진단 기록: 녹음 시작이 어느 단계에서 멈추는지 휴대폰 밖에서 알 수 없어서, 단계마다 서버에 짧게 남긴다
// (data/client_log.jsonl). 단계 이름·페이지 열린 뒤 시간(ms)·에러 이름만 보낸다
// ---------------------------------------------------------------------------
const PAGE_ID = Math.random().toString(36).slice(2, 10);
let clogQueue = [], clogTimer = null;
function clog(ev, extra) {
  clogQueue.push({ ev, t: Math.round(performance.now()), ...extra });
  if (!clogTimer) clogTimer = setTimeout(flushClog, 1000);
}
function flushClog(beacon) {
  clearTimeout(clogTimer);
  clogTimer = null;
  if (!clogQueue.length) return;
  const body = JSON.stringify({ page: PAGE_ID, events: clogQueue.splice(0, 50) });
  try {
    if (beacon && navigator.sendBeacon) navigator.sendBeacon("/api/client-log", new Blob([body], { type: "application/json" }));
    else fetch("/api/client-log", { method: "POST", body, headers: { "Content-Type": "application/json" }, keepalive: true }).catch(() => {});
  } catch (e) { /* 진단 기록 실패는 무시 */ }
  if (clogQueue.length) clogTimer = setTimeout(flushClog, 1000);
}
const errName = e => (e && (e.name || "") + (e.message ? ": " + e.message : "")) || String(e);
clog("load", {
  nav: (performance.getEntriesByType && performance.getEntriesByType("navigation")[0] || {}).type
    || ["navigate", "reload", "back_forward"][performance.navigation && performance.navigation.type] || "unknown",
  vis: document.visibilityState, worklet: !!window.AudioWorkletNode, active: !!localStorage.getItem("vn.active"),
});
document.addEventListener("visibilitychange", () => clog("visibility", { vis: document.visibilityState, rec: !!rec }));
window.addEventListener("pagehide", e => { clog("pagehide", { persisted: e.persisted, rec: !!rec }); flushClog(true); });
window.addEventListener("pageshow", e => clog("pageshow", { persisted: e.persisted }));
document.addEventListener("freeze", () => { clog("freeze"); flushClog(true); });
document.addEventListener("resume", () => clog("resume"));
window.addEventListener("error", e => clog("js_error", { msg: e.message, line: e.lineno }));
window.addEventListener("unhandledrejection", e => clog("js_reject", { msg: errName(e.reason) }));

let activeViewId = null;
let rec = null; // 진행 중인 녹음 상태 (stream 또는 legacy)

let page = "new";  // 지금 보는 화면 (showTab)
const newBtn = document.querySelector(".new-btn");
const recBtns = document.querySelectorAll(".rec-btn");
const statusEls = document.querySelectorAll(".status-el");
const spkSelects = document.querySelectorAll(".spk-select");
const transcriptEl = document.querySelector(".result-transcript");
const summaryEl = document.querySelector(".result-summary");
const resultSpkEl = document.querySelector(".result-spk");
const resultSpkSelect = document.querySelector(".result-spk-select");
const histListEl = document.querySelector(".hist-list");
const activityEls = document.querySelectorAll(".live-activity");

// ---------------------------------------------------------------------------
// 녹음 중 활동 표시: 마이크 음량 막대(클라이언트에서 바로)와 받아쓰기 상태(서버가 tick마다 알려 줌)
// ---------------------------------------------------------------------------
const LIVE_STATE = { preparing: "받아쓰기 준비 중…", offline: "녹음 중 · 받아쓰기는 준비하지 못했어요", listening: "듣는 중", transcribing: "받아쓰는 중", silence: "조용해요 · 듣는 중" };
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

// ---------- 진행 막대 ----------
// pct를 알 때만 채우고, 모르면 움직이기만 한다 (어림한 %를 지어내지 않는다). 몇 초마다 다시 그려도 움직임이 이어지게 시작 위치를 시각에 맞춘다
const pctOf = (done, total) => Math.min(100, Math.floor(done / total * 100));
function barHtml(what, pct = null) {
  const name = escapeHtml(what).replace(/"/g, "&quot;");
  return pct == null ? `<div class="progress indet" role="progressbar" aria-label="${name}"><i style="animation-delay:-${Date.now() % 1400}ms"></i></div>`
    : `<div class="progress" role="progressbar" aria-label="${name}" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${pct}"><i style="width:${pct}%"></i></div>`;
}
// 지난 시간. 1초마다 아래에서 글자만 바꾼다 (화면 읽기 프로그램이 초마다 읽지 않게 감춘다)
const sinceText = at => { const s = Math.max(0, Math.floor((Date.now() - at) / 1000)); return (s < 60 ? `${s}초` : `${Math.floor(s / 60)}분 ${s % 60}초`) + " 지남"; };
const sinceHtml = at => ` <span class="since" data-since="${at}" aria-hidden="true">· ${sinceText(at)}</span>`;
setInterval(() => document.querySelectorAll("[data-since]").forEach(e => { e.textContent = "· " + sinceText(Number(e.dataset.since)); }), 1000);

// 오래 걸릴 수 있는 일 하나의 막대. 1초 안에 끝나면 아예 보이지 않는다. 끝나면 end()를 부르고, 완료나 실패는 부른 쪽이 글로 알린다
// at: 막대를 둘 곳 (after면 그 바로 아래). ask: 1초마다 {text, pct, at}을 묻는다. cancel: [취소]를 눌렀을 때
function busyBar(at, text, { after = false, ask = null, cancel = null } = {}) {
  const box = document.createElement("div"), from = Date.now();
  box.className = "busy";
  let timer, over = false, stopping = false, now = { text };
  const draw = () => {
    const t = stopping ? "취소하는 중" : now.text, pct = stopping || now.pct == null ? null : now.pct;
    box.querySelector(".busy-now").innerHTML = `${barHtml(t, pct)}<div class="progress-text">${escapeHtml(t)}${pct == null ? "" : ` ${pct}%`}${sinceHtml(now.at || from)}</div>`;
  };
  const tick = async () => {
    if (ask && !stopping) {
      try { const n = await ask(); if (n) now = n; } catch { /* 다음에 다시 묻는다 */ }
      if (over || !box.isConnected) return;
      draw();
    }
    if (ask) timer = setTimeout(tick, 1000);
  };
  timer = setTimeout(() => {
    if (!at.isConnected) return;  // 그 사이 화면이 바뀌었다
    box.innerHTML = `<div class="busy-now"></div>${cancel ? `<button type="button" class="btn busy-stop">취소</button>` : ""}`;
    draw();
    if (after) at.after(box); else at.append(box);
    const b = box.querySelector(".busy-stop");
    if (b) b.addEventListener("click", async () => {
      b.disabled = stopping = true;
      draw();
      try { await cancel(); } catch (e) { if (!over) { stopping = false; now = { text: e.message, at: now.at }; draw(); } }
    });
    tick();
  }, 1000);
  return () => { over = true; clearTimeout(timer); box.remove(); };
}
// 상태 글이 있는 곳마다 같은 막대를 둔다
function statusBar(text) {
  const ends = [...statusEls].map(e => busyBar(e, text, { after: true }));
  return () => ends.forEach(f => f());
}

// 보고 있는 녹음의 일이 시작된 때. 새로고침해도 이어지게 서버가 준 지난 시간으로 세고, 서버가 모르면 처음 본 때부터 센다
let stepRun = {};
function stepSince(data) {
  const at = Date.now() - (data.running_sec || 0) * 1000, known = data.running_sec != null;
  if (stepRun.id !== data.id || (known ? Math.abs(stepRun.at - at) > 3000 : stepRun.st !== data.status)) stepRun = { id: data.id, st: data.status, at };
  return sinceHtml(stepRun.at);
}

// 정밀 처리 진행 막대. 워커가 알려 준 받아쓴 초/받아쓸 초(말소리 구간만)로 그리고, 모르면 움직이는 막대만 보인다
function progressHtml(data) {
  const p = data.progress, pct = p && p.total && ["stt", "voices"].includes(p.stage) && !data.waking ? pctOf(p.done, p.total) : null;
  const what = data.waking ? "받아쓰기 프로그램을 켜는 중" : !p ? "다듬는 중" : p.stage === "queued" ? "GPU 차례를 기다리는 중" : p.stage === "diarize" ? "화자를 나누는 중"
    : p.stage === "voices" ? "등록한 목소리와 견주는 중" : "받아쓰는 중";
  return `${barHtml(what, pct)}<div class="progress-text">${what}${pct == null ? "" : ` ${pct}%`}${pct != null && p.stage === "stt" ? ` (말소리 ${Math.round(p.total)}초 중 ${Math.round(p.done)}초)` : ""}${stepSince(data)}</div>`;
}
const transcriptCard = document.querySelector(".card-transcript");
const summaryCard = document.querySelector(".card-summary");
const colsEl = document.querySelector(".cols");
const resultViewsEl = document.querySelector(".views");
const taskHost = document.querySelector(".task-host");  // ⋯ 메뉴에서 연 칸(텍스트 다시 만들기)이 들어간다

// 넓은 화면은 대화와 요약을 나란히, 좁은 화면(860px 이하)은 탭으로 하나씩 보여 준다 (어느 쪽을 감출지는 CSS가 정한다)
let resultView = "summary";
let viewedId = null;
let viewedStage = null;
const PENDING = new Set(["transcribing", "summarizing", "queued", "converting", "finishing"]);  // finishing: 종료를 누른 뒤 저장 중. recording은 비정상 종료로 남을 수 있어 넣지 않는다
function applyResultView(recordShown) {
  const one = recordShown && colsEl.classList.contains("one");  // 글이 아직 없으면 요약 칸도 없다
  resultViewsEl.hidden = !recordShown || one;
  colsEl.dataset.view = !recordShown || one ? "transcript" : resultView;
  resultViewsEl.querySelectorAll(".rv-btn").forEach(b => {
    b.classList.toggle("active", b.dataset.view === resultView);
    b.setAttribute("aria-selected", String(b.dataset.view === resultView));
  });
  drawSplit();
}

// 넓은 화면: 요약을 한쪽에 두고 펼쳐서 대화를 덮거나(요약만) 접어서 띠로 둔다(대화만). 고른 것과 너비는 이 브라우저에 기억한다
const SUMMARY_SIDE = "left";  // "right"로 바꾸면 요약이 오른쪽에 온다
const SPLIT_W = 46;  // 나란히 볼 때 요약의 너비(%)
const wideScreen = window.matchMedia("(min-width: 861px)");
const splitEl = document.querySelector(".split"), stripEl = document.querySelector(".sum-strip"), splitSeg = document.querySelector(".split-seg");
let split = { mode: "both", w: SPLIT_W };
let splitNow = null;  // 이 회의에서만 잠깐 다르게 {id, mode}. 요약이 없으면 접어 두지만 펼쳐 볼 수는 있다
colsEl.classList.toggle("flip", SUMMARY_SIDE === "right");
const sumToShow = () => !!viewedData && (hasSummary(viewedData) || !!viewedData.summary_error);
function drawSplit() {
  const off = !viewedId || !!rec || colsEl.classList.contains("one");
  const mode = off ? "" : splitNow && splitNow.id === viewedId ? splitNow.mode : sumToShow() ? split.mode : "talk";
  colsEl.dataset.split = mode;
  colsEl.classList.toggle("has-sum", !off);
  colsEl.style.setProperty("--w", split.w + "%");
  splitEl.hidden = stripEl.hidden = splitSeg.hidden = off;
  splitEl.setAttribute("aria-valuenow", Math.round(split.w));
  splitSeg.querySelectorAll("button").forEach(b => { b.classList.toggle("active", b.dataset.mode === mode); b.setAttribute("aria-pressed", String(b.dataset.mode === mode)); });
  stripEl.firstElementChild.textContent = off || sumToShow() ? "요약 펼치기" : viewedData.status === "summarizing" ? "요약 만드는 중" : "요약 없음";
  transcriptCard.inert = wideScreen.matches && mode === "sum";  // 덮인 칸에 키보드가 들어가지 않게
}
function setSplit(mode, w) {
  if (w != null) split.w = Math.max(22, Math.min(78, w));
  if (sumToShow()) { split.mode = mode; splitNow = null; } else splitNow = { id: viewedId, mode };
  localStorage.setItem("vn.split", JSON.stringify(split));
  drawSplit();
}
splitSeg.addEventListener("click", e => { if (e.target.dataset.mode) setSplit(e.target.dataset.mode); });
stripEl.addEventListener("click", () => setSplit("both"));
splitEl.addEventListener("dblclick", () => setSplit("both", SPLIT_W));
splitEl.addEventListener("keydown", e => {
  const step = { ArrowLeft: -3, ArrowRight: 3 }[e.key];
  if (!step) return;
  e.preventDefault();
  setSplit("both", split.w + (SUMMARY_SIDE === "right" ? -step : step));
});
splitEl.addEventListener("pointerdown", e => {
  e.preventDefault();
  splitEl.focus({ preventScroll: true });
  splitEl.setPointerCapture(e.pointerId);
  const box = colsEl.getBoundingClientRect();
  let w = split.w;
  colsEl.classList.add("resizing");
  const move = m => {
    w = (SUMMARY_SIDE === "right" ? box.right - m.clientX : m.clientX - box.left) / box.width * 100;
    colsEl.style.setProperty("--w", Math.max(4, Math.min(96, w)) + "%");
  };
  const end = () => {
    splitEl.removeEventListener("pointermove", move);
    colsEl.classList.remove("resizing");
    // 끝까지 끌면 대화를 다 덮거나(요약만) 요약을 접는다(대화만). 나란히 볼 때의 너비는 그대로 기억한다
    if (w > 88) setSplit("sum"); else if (w < 12) setSplit("talk"); else setSplit("both", w);
  };
  splitEl.addEventListener("pointermove", move);
  splitEl.addEventListener("lostpointercapture", end, { once: true });
});
wideScreen.addEventListener("change", () => drawSplit());
function setResultView(view) {
  resultView = view;
  if (view !== "transcript") stopPick();
  if (wideScreen.matches && colsEl.dataset.split === (view === "summary" ? "talk" : "sum")) setSplit("both");  // 덮이거나 접힌 쪽을 보여 준다
  applyResultView(true);
  document.querySelectorAll(".line-editor textarea").forEach(autoGrow);  // 감춰진 동안에는 높이를 못 잰다
}
resultViewsEl.querySelectorAll(".rv-btn").forEach(b => b.addEventListener("click", () => setResultView(b.dataset.view)));

// ---------------------------------------------------------------------------
// 제목과 메모: 새 녹음·녹음 중 화면의 칸은 "다음에 녹음할·지금 녹음 중인" 회의, 회의 화면 머리글은 "보고 있는" 녹음의 것이다.
// 적는 대로 저장한다: 먼저 이 브라우저(localStorage)에 남기고 서버로 보낸다. 서버가 받으면 지운다 (새로고침·연결 끊김 대비)
// ---------------------------------------------------------------------------
const noteCard = document.querySelector(".note-card");
const stepBar = document.querySelector(".step-bar");
const hintHost = document.querySelector(".hint-host");
const nextNoteEls = [...document.querySelectorAll(".next-note")];
const noteVals = el => ({ title: el.querySelector(".nf-title").value, note: el.querySelector(".nf-note").value });
const readStore = (k, d) => { try { return JSON.parse(localStorage.getItem(k)) || d; } catch { return d; } };
const savedSplit = readStore("vn.split", {});
if (["talk", "both", "sum"].includes(savedSplit.mode)) split.mode = savedSplit.mode;
if (savedSplit.w >= 22 && savedSplit.w <= 78) split.w = savedSplit.w;
let noteTarget = null;  // 새 녹음 칸이 가리키는 녹음 id. null이면 아직 시작하지 않은 다음 녹음
let noteTimer = null, noteSending = false;

function setNextNote(v) {
  nextNoteEls.forEach(el => {
    el.querySelector(".nf-title").value = v.title || "";
    el.querySelector(".nf-note").value = v.note || "";
    el.querySelector(".note-state").textContent = "";
  });
}
function bindNextNote(id, vals) {  // id의 녹음이 새 녹음 칸을 쓴다. id가 없으면 다음 녹음을 위해 비운다
  noteTarget = id || null;
  if (!id) localStorage.removeItem("vn.nextnote");
  if (!id || vals) setNextNote(vals || {});
}
// 녹음이 시작됐다: 미리 적어 둔 제목·내용을 이 녹음에 붙인다
function attachNextNote(id) {
  if (noteTarget) setNextNote({});  // 이어 붙이지 않은 앞 녹음의 글이 떠 있었다
  const v = noteVals(nextNoteEls[0]);
  noteTarget = id;
  if (v.title.trim() || v.note.trim()) queueNote(id, v);
  localStorage.removeItem("vn.nextnote");
}

function queueNote(id, changed) {
  const q = readStore("vn.notes", {});
  q[id] = { ...q[id], ...changed };
  localStorage.setItem("vn.notes", JSON.stringify(q));
  clearTimeout(noteTimer);
  noteTimer = setTimeout(flushNotes, 600);
}
function noteState(id, text) {
  if (id === noteTarget) nextNoteEls.forEach(el => el.querySelector(".note-state").textContent = text);
  if (id === viewedId) noteCard.querySelector(".note-state").textContent = text;
}
async function flushNotes() {
  clearTimeout(noteTimer);
  if (noteSending) { noteTimer = setTimeout(flushNotes, 300); return; }
  noteSending = true;
  let retry = false;
  for (const [id, v] of Object.entries(readStore("vn.notes", {}))) {
    let r = null;
    try {
      r = await fetch(`/api/recordings/${encodeURIComponent(id)}/note`,
        { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(v), keepalive: true });
    } catch { /* 아래에서 다시 보낸다 */ }
    if (!r || (!r.ok && r.status !== 404 && r.status !== 422)) { retry = true; noteState(id, "저장 대기 중"); continue; }
    const q = readStore("vn.notes", {});
    for (const k of Object.keys(v)) if (q[id] && q[id][k] === v[k]) delete q[id][k];  // 보내는 동안 더 적은 것은 남긴다
    if (q[id] && !Object.keys(q[id]).length) delete q[id]; else if (q[id]) retry = true;
    localStorage.setItem("vn.notes", JSON.stringify(q));
    if (r.ok) {
      noteState(id, "저장됨");
      if ("title" in v) loadHistory();
    }
  }
  noteSending = false;
  if (retry) noteTimer = setTimeout(flushNotes, 3000);
}
window.addEventListener("online", flushNotes);
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "hidden") flushNotes(); });

nextNoteEls.forEach(el => el.addEventListener("input", e => {
  const key = e.target.classList.contains("nf-title") ? "title" : "note";
  nextNoteEls.forEach(o => { if (o !== el) o.querySelector(".nf-" + key).value = e.target.value; });
  if (noteTarget) { noteState(noteTarget, ""); queueNote(noteTarget, { [key]: e.target.value }); }
  else localStorage.setItem("vn.nextnote", JSON.stringify(noteVals(el)));
}));
setNextNote(readStore("vn.nextnote", {}));

let viewedData = null;
const titleEl = noteCard.querySelector(".nf-title");
noteCard.addEventListener("input", e => {
  if (!viewedId) return;
  const key = e.target === titleEl ? "title" : "note";
  if (key === "title" && /\n/.test(e.target.value)) e.target.value = e.target.value.replace(/\s*\n\s*/g, " ");  // 붙여 넣은 줄바꿈
  noteState(viewedId, "");
  if (viewedData) viewedData[key] = e.target.value.trim();
  if (key === "title") {  // 제목을 적으면 요약이 지은 제목은 감춘다 (제목은 한 곳에만)
    const h = summaryEl.querySelector(".sum-title");
    if (h) h.hidden = !!e.target.value.trim();
  }
  autoGrow(e.target);
  queueNote(viewedId, { [key]: e.target.value });
});
titleEl.addEventListener("keydown", e => { if (!e.isComposing && (e.key === "Enter" || e.key === "Escape")) { e.preventDefault(); titleEl.blur(); } });
window.addEventListener("resize", () => autoGrow(titleEl));
// 메모는 접어 둔다. 적은 글은 적는 대로 저장하므로 접어도 남는다
function foldMemo(box, fold = true) {
  box.querySelector(".memo").hidden = fold;
  box.querySelector(".memo-btn").textContent = fold ? "메모 보기" : "메모 닫기";
}
document.querySelectorAll(".memo-btn").forEach(b => b.addEventListener("click", () => {
  const box = b.closest(".note-card, .next-note"), memo = box.querySelector(".memo");
  foldMemo(box, !memo.hidden);
  if (!memo.hidden) { const t = memo.querySelector("textarea"); autoGrow(t); t.focus(); }
}));
// 머리글: 제목(눌러서 고치기), 날짜·길이·언어·사람 수, 메모, 복사·공유·⋯
function drawNoteCard(data, changed) {
  noteCard.hidden = !data.id || !!rec;
  if (noteCard.hidden) return;
  if (changed) {
    noteCard.querySelector(".note-state").textContent = "";
    foldMemo(noteCard);
  }
  const langs = data.mode === "translate" ? (data.langs || []) : data.stt_langs || ["ko"];
  noteCard.querySelector(".note-meta").innerHTML = [dayStamp(data.created_at), data.duration && fmtDur(data.duration),
    langs.map(l => LANG_NAME[l] || l).join("+"), data.mode === "translate" && "번역 녹음", data.filename, data.audio_deleted && "음성 삭제됨", ""]
    .filter((x, i, all) => x || i === all.length - 1).map(x => escapeHtml(x)).join(" · ");
  const s = hasSummary(data);
  noteCard.querySelector(".head-share").hidden = !s;
  const mine = { title: data.title, note: data.note, ...readStore("vn.notes", {})[data.id] };
  for (const key of ["title", "note"]) {
    const f = noteCard.querySelector(".nf-" + key);
    if (!changed && document.activeElement === f) continue;  // 적는 중에는 건드리지 않는다
    f.value = mine[key] || "";
    autoGrow(f);
  }
}

// 이름 앞 동그라미에만 쓴다. 단추의 파랑과 녹음 중 빨강과는 다른 색으로
const SPEAKER_COLORS = ["#e8710a", "#1e8e5a", "#8e4ec6", "#d6407f", "#0b94a3",
                        "#b58900", "#5c6bc0", "#8c4a2f", "#6b8e23", "#6e6e73"];

// 알림: 새 녹음·녹음 중 화면에는 글로 남고, 다른 화면에서는 아래에 잠깐 떴다가 사라진다
const toastEl = document.querySelector(".toast");
let toastTimer = null;
function setStatus(text) {
  statusEls.forEach(el => el.textContent = text || "");
  clearTimeout(toastTimer);
  toastEl.hidden = !text || page === "new" || page === "translate" || (page === "notes" && !!rec);
  toastEl.textContent = text || "";
  if (text) toastTimer = setTimeout(() => { toastEl.hidden = true; }, Math.min(12000, 3000 + text.length * 70));
}
toastEl.addEventListener("click", () => { toastEl.hidden = true; });

function setRecordingUi(isRecording) {
  document.body.classList.toggle("recording", isRecording);
  recBtns.forEach(btn => {
    btn.textContent = isRecording ? "■ 녹음 중지" : "● 녹음 시작";
    btn.classList.toggle("recording", isRecording);
    btn.disabled = false;
  });
  spkSelects.forEach(s => s.disabled = isRecording);
  langSelects.forEach(s => s.disabled = isRecording);
  if (isRecording) langUsed = true;
  else if (langUsed) { langUsed = false; setSttLangs("ko"); }  // 다음 녹음은 다시 한국어부터
  trRecBtn.textContent = isRecording ? "■ 녹음 중지" : "● 번역 시작";
  trRecBtn.classList.toggle("recording", isRecording);
  trRecBtn.disabled = false;
  trLangsSel.disabled = isRecording && rec.mode !== "stream";  // 번역 중에도 말하는 언어를 바꿀 수 있다
  trGlChk.disabled = isRecording;
  document.querySelector(".tr-tab-chk").disabled = isRecording;
  if (isRecording) {
    stopSound();  // 마이크로 다시 들어가지 않게
    stopPick();
    resultSpkEl.style.display = "none";
    viewedId = viewedStage = null;
    foldMemo(document.querySelector(".next-note.live-only"));
    noteCard.hidden = stepBar.hidden = playerEl.hidden = true;
    hintHost.innerHTML = taskHost.innerHTML = "";
    colsEl.classList.remove("one");
    applyResultView(false);
    closeTmp();
    trSetEl.open = false;  // 펴 둔 설정이 번역 줄을 밀어내지 않게
    showTab(rec && rec.translate ? "translate" : "notes");
  }
  drawTrStart();
  clearInterval(recTick);
  recTick = isRecording ? setInterval(drawRec, 500) : null;
  drawRec();
}

// ---------- 지금 상태 ----------
// 왼쪽 위 단추와 폰의 맨 위 띠: 쉬는 중에는 새로 시작할 화면, 녹음 중에는 무엇을 얼마나 녹음했는지.
// 소리가 서버에 안 가고 있거나 끝내는 중이면 "녹음 중"이라고 하지 않는다
let pendingResume = null;  // 새로고침 등으로 끊겨 이어 붙일 수 있는 녹음
let recTick = null, lastMode = "notes";  // lastMode: 마지막에 본 시작 화면
const recStripEl = document.querySelector(".rec-strip");
const modeBar = document.querySelector(".mode-bar");
function recState() {
  const on = document.body.classList.contains("recording");
  if (!rec && pendingResume) return ["warn", pendingResume.translate ? "translate" : "notes", "끊긴 녹음이 있어요"];
  if (!rec) return ["idle", lastMode, lastMode === "translate" ? "새 번역" : "새 녹음"];
  const mode = rec.translate ? "translate" : "notes";
  if (rec.stopping) return ["busy", mode, "마무리하는 중…"];
  if (!on) return ["busy", mode, "시작하는 중…"];
  const t = fmtTime(rec.mode === "stream" ? rec.produced / TARGET_RATE : (Date.now() - rec.startedAt) / 1000);
  if (rec.mode === "stream" && !rec.ws) return ["warn", mode, `다시 연결하는 중 ${t}`];
  return ["on", mode, `${rec.translate ? "번역" : "녹음"} 중 ${t}`];
}
function drawRec() {
  const [state, mode, text] = recState();
  [newBtn, recStripEl].forEach(el => { el.dataset.state = state; el.dataset.mode = mode; });
  document.querySelectorAll(".rec-label").forEach(el => { if (el.textContent !== text) el.textContent = text; });
  const on = document.body.classList.contains("recording");
  recStripEl.hidden = !on;
  // 탭은 시작 화면과 녹음 중 화면에만
  modeBar.classList.toggle("plain", !(page === "new" || page === "translate" || (page === "notes" && on)));
}
function goLive() {
  if (rec) { showTab(rec.translate ? "translate" : "notes"); return; }
  if (pendingResume) { showTab(pendingResume.translate ? "translate" : "new"); return; }
  if (lastMode === "translate") clearTranslate();
  showTab(lastMode === "translate" ? "translate" : "new");
}
newBtn.addEventListener("click", goLive);
recStripEl.addEventListener("click", goLive);

const numSpeakers = () => Number(spkSelects[0]?.value || 0);

// 회의 언어: 멈춘 뒤 정밀 처리가 받아쓸 언어. 여러 언어는 느려서 지난번 선택을 기억하지 않는다: 새 녹음은 늘 한국어에서 시작하고,
// 고르는 걸 깜빡하면 끝난 뒤 "외국어가 들려요"로 알려 준다
const modeSelects = document.querySelectorAll(".mode-select");
const recMode = () => modeSelects[0]?.value === "record" ? "record" : "live";
const STT_LANG_OPTS = [["ko", "한국어"], ["ko,ja", "한국어 + 일본어"], ["ko,ja,en", "한국어 + 일본어 + 영어"]];
let langUsed = false;
const langSelects = document.querySelectorAll(".lang-select");
const sttLangs = () => langSelects[0]?.value || "ko";
function setSttLangs(v) {
  langSelects.forEach(s => s.value = v);
  document.querySelectorAll(".lang-note").forEach(n => n.hidden = v === "ko");
  drawSetNow();
}
// 접어 둔 "녹음 설정" 줄에 지금 고른 값을 보여 준다
function drawSetNow() {
  const n = numSpeakers();
  document.querySelector(".set-now").textContent = [(STT_LANG_OPTS.find(([v]) => v === sttLangs()) || ["", ""])[1], `화자 수 ${n ? n + "명" : "자동"}`,
    recMode() === "record" && "녹음 중 글 끔"].filter(Boolean).join(", ");
}
spkSelects.forEach(sel => sel.addEventListener("change", drawSetNow));
langSelects.forEach(sel => {
  sel.innerHTML = STT_LANG_OPTS.map(([v, t]) => `<option value="${v}">${t}</option>`).join("");
  sel.addEventListener("change", () => setSttLangs(sel.value));
});
setSttLangs("ko");  // 새로 고치면 브라우저가 앞서 고른 값을 되살리기도 한다

// 녹음 방식: live(실시간 받아쓰기) | record(저전력, 녹음만 하고 멈춘 뒤 한 번에 받아씀). 마지막에 고른 값을 기억한다
modeSelects.forEach(sel => {
  sel.value = localStorage.getItem("vn.mode") === "record" ? "record" : "live";
  sel.addEventListener("change", () => {
    modeSelects.forEach(o => o.value = sel.value);
    localStorage.setItem("vn.mode", sel.value);
    drawNotesEngine();
    drawSetNow();
  });
});
drawSetNow();
// 새 녹음의 "녹음 설정"과 녹음 중 화면의 실시간 받아쓰기 엔진 표시: Apple(한국어, 이 Mac 안에서, GPU 안 씀) | Whisper(까닭).
// 녹음 중에 Apple이 실패해 Whisper로 바뀌면 update 메시지로 바뀐 엔진과 까닭이 온다. 저전력(녹음만)이면 숨긴다
// 받아쓰기 프로그램(추론 워커)은 평소에 꺼져 있고 필요할 때 저절로 켜진다. 저절로 켜질 수 없을 때만(켜다 실패, 관리 프로그램이 꺼짐, "쓸 때만 켜기"를 끔) 새 녹음 화면과 [텍스트로 만들기] 자리에 알린다 (.worker-off 칸을 모두 채운다)
let workerOff = false, workerTimer = null;
let server = null;  // 이 노트북에서만: 받아쓰기 프로그램·외부 주소의 상태 (GET /api/settings/server). 관리 프로그램이 꺼졌으면 manager가 거짓
const srvState = name => (server && server.manager && server[name] ? server[name].state : "");
// 켜고 끄는 중의 막대 (처음 본 때부터 센다)
const srvSince = {};
function srvBar(name) {
  const st = srvState(name);
  if (st !== "starting" && st !== "stopping") { delete srvSince[name]; return ""; }
  if (!srvSince[name] || srvSince[name].st !== st) srvSince[name] = { st, at: Date.now() };
  const what = st === "starting" ? "켜는 중" : "끄는 중";
  return `<div class="busy">${barHtml(what)}<div class="progress-text">${what}${sinceHtml(srvSince[name].at)}</div></div>`;
}
function workerOffHtml(what = "녹음은 저장돼요.") {
  const on = srvState("worker") === "starting";
  return `<div class="off-row"><span><b>${on ? "받아쓰기 프로그램을 켜는 중이에요." : srvState("worker") === "failed" ? "받아쓰기 프로그램을 켜지 못했어요." : "받아쓰기 프로그램이 꺼져 있어요."}</b> ${on ? "1분쯤 걸릴 수 있어요." : what}${
    !canListen ? "<br>노트북의 [설정] → [기본]에서 켤 수 있어요." : !server || server.manager ? "" : "<br>켜려면 터미널의 voice-notes 폴더에서 <code>./vn.sh start</code>"}${
    srvState("worker") === "failed" ? `<br>${escapeHtml(server.worker.error || "")}` : ""}</span>${
    canListen && server && server.manager ? `<button class="btn btn-primary srv-go" data-op="worker/start"${on ? " disabled" : ""}>${on ? "켜는 중..." : "켜기"}</button>` : ""}${on ? srvBar("worker") : ""}</div>`;
}
async function loadServer() {
  if (!canListen) return null;
  try { server = await safeFetchJson("/api/settings/server", undefined, 0); } catch { server = null; }
  return server;
}
// [켜기]·[끄기] (어느 화면에 있든). 실제 일은 맥의 관리 프로그램이 하고, 화면은 상태를 다시 물어 따라간다
document.addEventListener("click", async e => {
  const b = e.target.closest(".srv-go");
  if (!b) return;
  b.disabled = true;
  b.textContent = b.dataset.op.endsWith("start") ? "켜는 중..." : "끄는 중...";
  try { await safeFetchJson(`/api/settings/server/${b.dataset.op}`, { method: "POST" }, 0); } catch (x) { setStatus(x.message); }
  await checkWorker();
  if (page === "settings") serverChanged();
});
function drawWorkerOff() {
  document.querySelectorAll(".worker-off").forEach(el => { el.hidden = !workerOff; el.innerHTML = workerOff ? workerOffHtml(el.dataset.what) : ""; });
  if (workerOff) document.querySelectorAll(".set-off").forEach(el => { el.innerHTML = workerOffHtml(el.dataset.what); });
  document.querySelectorAll(".make-text").forEach(b => { b.disabled = workerOff; });
  drawNotesEngine();
}
async function checkWorker() {
  clearTimeout(workerTimer);
  try {
    const was = workerOff;
    const h = await (await fetch("/health", { cache: "no-store" })).json();
    loginLost(!h.worker);  // 로그인이 풀리면 되는지만 답한다
    if (h.worker) workerOff = !h.worker.usable;
    if (workerOff) await loadServer();
    if (was && !workerOff) { refreshNotesEngine(); if (page === "settings") workerBack(); }
  } catch (e) { /* 서버에 닿지 않으면 앞서 안 것을 그대로 */ }
  drawWorkerOff();
  if (workerOff) workerTimer = setTimeout(checkWorker, srvState("worker") === "starting" ? 3000 : 15000);  // 켜면 알림이 저절로 사라지게
}
const notesEngineEls = document.querySelectorAll(".notes-engine");
let notesEngine = null;
function drawNotesEngine() {
  const e = notesEngine;
  notesEngineEls.forEach(el => {
    el.hidden = !e || workerOff || recMode() === "record";
    el.textContent = !e ? "" : e.engine === "apple" ? "받아쓰기: Apple (이 Mac 안에서)"
      : `받아쓰기: Whisper${e.note ? ` (${e.note})` : ""}`;
    el.title = e && e.engine === "apple" ? "녹음 중에는 Apple 받아쓰기(한국어)로 가볍게 보여 주고, '텍스트로 만들기'를 누르면 더 정확하게 다시 받아써요" : "";
  });
}
async function refreshNotesEngine() {
  try {
    const st = await (await fetch("/api/stt/status?notes=1")).json();
    notesEngine = { engine: st.engine, note: st.reason };
  } catch (e) { notesEngine = null; }
  drawNotesEngine();
}
refreshNotesEngine();
checkWorker();
document.addEventListener("visibilitychange", () => { if (!document.hidden) checkWorker(); });
// 서버 시각(UTC, 예전 기록은 시간대 없이 저장됨)을 이 기기의 현지 시각 "MM-DD HH:mm"으로 보여 준다
function localStamp(iso) {
  if (!iso) return "";
  const d = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : iso + "Z");
  if (isNaN(d)) return iso.replace("T", " ").slice(5, 16);
  const p2 = n => String(n).padStart(2, "0");
  return `${p2(d.getMonth() + 1)}-${p2(d.getDate())} ${p2(d.getHours())}:${p2(d.getMinutes())}`;
}
// 화면에 쓰는 날짜: 목록은 "오늘 15:00", 머리글은 "12월 16일 15:00"
function dayStamp(iso, near) {
  const d = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso || "") ? iso : iso + "Z");
  if (!iso || isNaN(d)) return "";
  const now = new Date(), hm = `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
  const days = Math.round((new Date(now.getFullYear(), now.getMonth(), now.getDate()) - new Date(d.getFullYear(), d.getMonth(), d.getDate())) / 864e5);
  const day = near && days === 0 ? "오늘" : near && days === 1 ? "어제"
    : `${d.getFullYear() === now.getFullYear() ? "" : d.getFullYear() + "년 "}${d.getMonth() + 1}월 ${d.getDate()}일`;
  return `${day} ${hm}`;
}
const fmtDur = sec => {
  const m = Math.round(sec / 60);
  return sec < 60 ? `${Math.round(sec)}초` : m < 60 ? `${m}분` : `${Math.floor(m / 60)}시간${m % 60 ? ` ${m % 60}분` : ""}`;
};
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
    new Promise((_, reject) => { timer = setTimeout(() => reject(Object.assign(new Error(`${what} 시간 초과`), { timeout: true })), ms); }),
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

// 마이크 권한 창은 사용자가 고르는 시간이 필요해서 길게 기다린다. 그래도 응답이 없으면(안드로이드에서 권한을
// 허락했는데 getUserMedia가 끝나지 않는 경우가 있다) 버튼을 다시 누를 수 있게 하고, 늦게라도 응답이 오면 이어서 시작한다
const GUM_TIMEOUT_MS = 10000;
const AUDIO_OPTS = {
  // 대면 대화 + 스피커로 재생되는 소리(라디오 등)까지 잡아야 해서, 브라우저의 에코 캔슬링/잡음
  // 억제를 끈다. 켜져 있으면 "내 스피커에서 나는 소리"로 인식해 오히려 지워버린다.
  audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false },
};
let attemptSeq = 0;
let waitingPerm = null; // 권한 응답을 기다리는 시도 {attempt, ctx, resume, started}: 화면이 다시 보이거나 권한이 바뀌면 다시 요청한다

recBtns.forEach(btn => btn.addEventListener("click", async () => {
  clog("click", { rec: rec ? rec.mode : null, disabled: recBtns[0].disabled, mode: recMode() });
  if (rec) {
    recBtns.forEach(b => b.disabled = true);
    if (rec.mode === "stream") await stopStream();
    else rec.mediaRecorder.stop();
    return;
  }
  if (recBtns[0].disabled) return; // 준비 중에 또 누름
  if (!dropSumEdit()) return;
  nextTranslate = null;
  startRecording(null);
}));

async function startRecording(resume) {
  const attempt = ++attemptSeq;
  recBtns.forEach(b => b.disabled = true);
  showResumeBox(null);
  setStatus("마이크 준비 중...");
  const useStream = !!(window.AudioWorkletNode && window.WebSocket);
  const ctx = useStream ? createAudioContext() : null;
  clog("ctx", { state: ctx ? ctx.state : null, rate: ctx ? ctx.sampleRate : null });
  // 권한 응답을 기다리는 시도. 처음 요청, 늦은 응답, 다시 요청(retryGum) 중 먼저 온 마이크로 한 번만 시작한다
  const w = { attempt, ctx, resume, started: false };
  waitingPerm = w;
  clog("gum_call");
  const gum = navigator.mediaDevices.getUserMedia(AUDIO_OPTS);
  try {
    const stream = await withTimeout(gum, GUM_TIMEOUT_MS, "마이크 권한");
    startWith(w, stream, "gum_ok");
  } catch (e) {
    if (w.started) return;
    if (e.timeout) {
      clog("gum_timeout");
      recBtns.forEach(b => b.disabled = false);
      setStatus("마이크 권한을 기다리고 있어요. 권한을 허락했다면 녹음 시작을 다시 눌러 주세요.");
      gum.then(s => startWith(w, s, "gum_late_ok"), err => clog("gum_late_err", { err: errName(err) }));
      return;
    }
    clog("gum_err", { err: errName(e) });
    stopTabAudio();
    if (waitingPerm === w) waitingPerm = null;
    if (ctx) ctx.close().catch(() => {});
    recBtns.forEach(b => b.disabled = false);
    setStatus("마이크 접근 권한이 필요해요: " + e.message);
    if (resume) showResumeBox(resume);
  }
}

function startWith(w, stream, how) {
  if (w.started || w.attempt !== attemptSeq || rec) {
    // 두 요청이 모두 성공한 경우 늦게 온 쪽 마이크는 바로 끈다 (마이크 트랙이 하나만 살아 있게)
    clog("gum_late_dup_stopped", { how });
    stream.getTracks().forEach(t => t.stop());
    if (!w.started && w.ctx) w.ctx.close().catch(() => {});
    return;
  }
  w.started = true;
  if (waitingPerm === w) waitingPerm = null;
  clog(how);
  continueStart(w.attempt, stream, w.ctx, w.resume);
}

// 권한 창을 거친 뒤 첫 getUserMedia가 끝나지 않을 때 마이크를 한 번 더 연다 (권한이 허락된 뒤에는 사용자 동작이 필요 없다).
// 안드로이드 카카오톡 인앱 브라우저에서 실제로 봤다: 권한 창이 닫히고(화면 다시 보임) 4초가 지나도 응답이 없었고,
// 권한 상태 변화(onchange)도 오지 않았다. 페이지를 다시 열고 누르면 1초 만에 마이크를 받았다
const GUM_RETRY_WAIT_MS = 1000;
const GUM_RETRY_TIMEOUT_MS = 3000;
function retryGum(w, why) {
  setTimeout(() => {
    if (w.started || waitingPerm !== w || rec || w.retried) return;
    w.retried = true;
    clog("gum_retry", { why });
    // 늦게라도 성공하면 startWith가 시작하거나(아직 안 시작했으면) 바로 끈다 (이미 시작했으면)
    navigator.mediaDevices.getUserMedia(AUDIO_OPTS).then(s => startWith(w, s, "gum_retry_ok"),
      err => clog("gum_retry_err", { err: errName(err) }));
    setTimeout(() => {
      if (w.started || waitingPerm !== w || rec) return;
      // 다시 요청도 3초 안에 안 오면 다시 누르게 안내한다 (어느 요청이든 늦게 오면 그대로 시작)
      clog("gum_retry_timeout");
      recBtns.forEach(b => b.disabled = false);
      setStatus("마이크 권한을 기다리고 있어요. 권한을 허락했다면 녹음 시작을 다시 눌러 주세요.");
    }, GUM_RETRY_TIMEOUT_MS);
  }, GUM_RETRY_WAIT_MS);
}
document.addEventListener("visibilitychange", () => {
  if (!waitingPerm || waitingPerm.started) return;
  if (document.visibilityState === "visible") {
    // 권한 창에서 돌아온 직후: 멈춘 것처럼 보이지 않게 알려 주고, 응답이 없으면 다시 요청한다
    setStatus("마이크 연결 중...");
    retryGum(waitingPerm, "visible");
  }
});

async function continueStart(attempt, stream, ctx, resume) {
  recBtns.forEach(b => b.disabled = true);
  watchTracks(stream);
  activeViewId = null;
  if (ctx) {
    try {
      await startStream(stream, ctx, resume);
      return;
    } catch (e) {
      clog("stream_err", { err: errName(e), ctx: ctx.state });
      stopTabAudio();
      console.warn("실시간 모드를 쓸 수 없어 녹음 후 업로드 방식으로 전환:", e);
      ctx.close().catch(() => {});
      if (rec) { try { rec.ws && rec.ws.close(); rec.audio.ctx.close(); } catch (_) {} rec = null; }
      if (e.sessionGone) {
        // 이어 붙일 녹음이 이미 마무리됨: 새 녹음을 몰래 시작하지 않는다
        stream.getTracks().forEach(t => t.stop());
        localStorage.removeItem("vn.active");
        recBtns.forEach(b => b.disabled = false);
        setStatus("이어서 녹음할 녹음이 이미 마무리됐어요. 왼쪽 목록에서 볼 수 있어요.");
        loadHistory();
        return;
      }
      setStatus(`실시간 변환을 시작하지 못했어요 (${e.message}). 녹음 후 변환 방식으로 녹음해요.`);
      startLegacy(stream, true);
      return;
    }
  }
  startLegacy(stream);
}

// 권한 상태가 바뀌면 기록하고, 권한 창 응답을 기다리다 시간이 넘은 시도가 있으면 다시 마이크를 열어 이어서 시작한다
// (권한이 이미 허락된 뒤에는 getUserMedia에 사용자 동작이 필요 없다)
if (navigator.permissions && navigator.permissions.query) {
  navigator.permissions.query({ name: "microphone" }).then(st => {
    clog("perm", { state: st.state });
    st.onchange = () => {
      clog("perm_change", { state: st.state });
      if (st.state === "granted" && waitingPerm && !rec) retryGum(waitingPerm, "perm");
    };
  }).catch(e => clog("perm", { state: "unknown", err: errName(e) }));
}

// 마이크 트랙 상태: 화면이 꺼지면 안드로이드 브라우저가 mute 시키거나 소리를 0으로 보낸다
function watchTracks(stream) {
  stream.getAudioTracks().forEach(t => {
    clog("track", { state: t.readyState, muted: t.muted });
    t.onmute = () => clog("track_mute", { vis: document.visibilityState });
    t.onunmute = () => clog("track_unmute", { vis: document.visibilityState });
    t.onended = () => clog("track_ended", { vis: document.visibilityState });
  });
}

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
    clog("worklet_ok");
  } finally {
    URL.revokeObjectURL(url);
  }
  const node = new AudioWorkletNode(ctx, "pcm-capture");
  source.connect(node);
  await mixTabAudio(ctx, node);
  // 일부 브라우저는 출력에 연결되지 않은 노드를 돌리지 않아서, 무음으로 출력에 붙여둔다
  const mute = ctx.createGain();
  mute.gain.value = 0;
  node.connect(mute).connect(ctx.destination);
  if (ctx.state !== "running") await withTimeout(ctx.resume(), STEP_TIMEOUT_MS, "소리 장치 켜기");
  clog("ctx_running", { state: ctx.state });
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
  if (document.visibilityState === "visible" && rec && rec.mode === "stream") {
    requestWakeLock();
    showMutedNotice();
  }
});

// resume: 페이지가 다시 불러와진 뒤 이어서 녹음할 때 {id, received, record_only} (서버 /api/stream/{id})
async function startStream(stream, ctx, resume) {
  const audio = await openAudio(stream, ctx);
  // translate: 실시간 번역 탭에서 시작한 녹음의 언어 쌍 (예: ["ko", "en"]). 번역 녹음은 저전력 설정과 상관없이 실시간으로 받아쓴다
  const translate = resume ? (resume.translate || null) : nextTranslate;
  const recordOnly = translate ? false : resume ? !!resume.record_only : recMode() === "record";
  const startAt = resume ? resume.received : 0;
  rec = {
    mode: "stream", stream, audio, recordOnly, translate, lang: translate ? translate[0] : null,
    id: resume ? resume.id : null, ws: null,
    queue: [],        // 서버가 아직 받았다고 확인하지 않은 프레임 {start, end, data(Int16Array)}
    produced: startAt, // 지금까지 만든 샘플 수 (이어서 녹음하면 서버가 받은 데부터)
    acked: startAt,    // 서버가 받았다고 확인한 샘플 수
    zeroFrom: null, muted: [], mutedShown: 0, zeroWarned: false,  // 소리가 정확히 0으로 들어온 구간(샘플)
    lines: [], open: { speaker: null, text: "" }, tentative: "",
    stopping: false, finalMsg: null, disconnectedAt: null, wakeLock: null,
  };
  audio.node.port.onmessage = e => onAudioFrame(audio.resample(e.data));

  setStatus("서버에 연결하는 중...");
  await connect(resume ? { resume: resume.id, reload: 1 }
    : translate ? { num_speakers: numSpeakers(), mode: "translate", langs: translate.join(","), glossary_on: trGlChk.checked ? 1 : 0,
                    light: trLightChk.checked && translate.includes("ja") ? 1 : 0 }
    : { num_speakers: numSpeakers(), stt_langs: sttLangs(), ...(recordOnly ? { mode: "record" } : {}) }, true);
  const foreign = !resume && !translate && sttLangs() !== "ko" ? " · 외국어는 텍스트로 만들 때 받아써요" : "";
  // 페이지가 다시 불러와져도 이어 붙일 수 있게 진행 중인 녹음을 기억한다 (멈추거나 마무리되면 지움)
  rememberActive();
  if (resume) { pendingResume = null; noteTarget = rec.id; }
  else attachNextNote(rec.id);
  setRecordingUi(true);
  showActivity(true);
  if (resume) {
    setStatus(`${fmtTime(startAt / TARGET_RATE)}에 이어서 녹음 중이에요. 끊긴 동안의 소리는 녹음되지 않았어요.`);
    if (recordOnly) transcriptEl.innerHTML = `<div class="empty-hint">저전력 모드예요. 녹음만 해요. 글은 멈춘 뒤 '텍스트로 만들기'로 만들어요.</div>`;
    else renderLive();
  } else if (translate) {
    setStatus("녹음 중 · 실시간 번역");
    renderLive();
  } else if (recordOnly) {
    setStatus("녹음 중 · 저전력 (녹음만)" + foreign);
    transcriptEl.innerHTML = `<div class="empty-hint">저전력 모드예요. 녹음만 해요. 글은 멈춘 뒤 '텍스트로 만들기'로 만들어요.</div>`;
    summaryEl.innerHTML = `<div class="empty-hint">요약은 녹음을 마치고 글을 만든 뒤에 해요.</div>`;
  } else {
    setStatus("녹음 중 · 실시간 변환" + foreign);
    renderLive();
  }
  requestWakeLock();
}

const rememberActive = () => localStorage.setItem("vn.active", JSON.stringify({ id: rec.id, record_only: rec.recordOnly, translate: rec.translate }));

// ---------- 녹음 ↔ 번역 ----------
// 맨 위 탭. 녹음 전에는 시작할 화면을 고르고, 녹음 중에는 같은 녹음을 이어 가면서 받아쓰는 방법만 바꾼다 (소리는 끊기지 않는다).
// 화면은 누르는 대로 바로 바뀌고, 서버에는 마지막 것만 남으면 된다: 답의 seq가 마지막에 보낸 것이 아니면 버린다. 끊겼으면 다시 붙을 때 보낸다
function goMode(mode) {
  if (!rec) { showTab(mode === "translate" ? "translate" : "new"); return; }
  if ((mode === "translate") === !!rec.translate) { showTab(rec.translate ? "translate" : "notes"); return; }
  if (rec.mode !== "stream") { setStatus("이 브라우저에서는 녹음 중에 번역으로 바꿀 수 없어요. 녹음은 계속돼요."); return; }
  if (!rec.stopping) switchMode(mode);
}
function switchMode(mode) {
  rec.modeWant = { type: "mode", mode, langs: mode === "translate" ? trLangsSel.value : rec.notesLangs || "ko", seq: (rec.modeSeq = (rec.modeSeq || 0) + 1),
                   at: rec.produced / TARGET_RATE, glossary_on: mode !== "translate" || trGlChk.checked };
  sendMode();
  showMode(mode, trLangsSel.value.split(","));
  setStatus(mode === "translate" ? "녹음 중 · 여기서부터 외국어 말을 번역해요" : "녹음 중 · 번역을 껐어요. 앞서 나온 번역은 그대로 있어요");
}
function sendMode() {
  if (rec.modeWant && rec.id && rec.ws && rec.ws.readyState === WebSocket.OPEN) rec.ws.send(JSON.stringify(rec.modeWant));
}
function showMode(mode, langs) {
  const was = rec.recordOnly;
  rec.translate = mode === "translate" ? langs : null;
  if (mode === "translate") rec.recordOnly = false;
  else rec.usedNotes = true;
  rec.engine = null;  // 다음 글이 올 때 지금 화면에 받아쓰기 엔진을 다시 적는다
  rememberActive();
  if (was !== rec.recordOnly) showActivity(true);
  showTab(rec.translate ? "translate" : "notes");
  renderLive();
}
// 서버가 알려 준 지금 상태 (처음 붙을 때, 다시 붙을 때, 전환의 답)
function modeFromServer(m) {
  if (!m.mode) return;
  if (m.notes) rec.usedNotes = true;
  if (m.mode === "notes") rec.notesLangs = m.langs.join(",");
  if (rec.modeWant || m.mode === "record") return;  // 아직 보내는 중인 전환이 있으면 그것이 맞다
  if ((m.mode === "translate") !== !!rec.translate) showMode(m.mode, m.langs);
}

function onAudioFrame(f32) {
  if (!rec || rec.mode !== "stream" || rec.stopping || !f32.length) return;
  let sum = 0;
  for (let i = 0; i < f32.length; i++) sum += f32[i] * f32[i];
  rec.level = Math.max(rec.level || 0, Math.sqrt(sum / f32.length));
  // 화면이 꺼지면 브라우저가 마이크를 막아 소리가 정확히 0으로 들어온다 (진짜 조용한 방도 잡음이 있어 0은 아님)
  if (sum === 0) {
    if (rec.zeroFrom === null) rec.zeroFrom = rec.produced;
    if (!rec.zeroWarned && document.visibilityState === "visible" && rec.produced - rec.zeroFrom > 3 * TARGET_RATE) {
      rec.zeroWarned = true;
      clog("zero_visible");
      setStatus("마이크 소리가 들어오지 않아요. 다른 앱이 마이크를 쓰고 있지 않은지 확인해 주세요.");
    }
  } else if (rec.zeroFrom !== null) {
    if (rec.produced - rec.zeroFrom >= TARGET_RATE) {
      rec.muted.push([rec.zeroFrom, rec.produced]);
      clog("zero_span", { from: Math.round(rec.zeroFrom / TARGET_RATE), to: Math.round(rec.produced / TARGET_RATE) });
    }
    rec.zeroFrom = null;
    rec.zeroWarned = false;
    showMutedNotice();
  }
  const data = toInt16(f32);
  const frame = { start: rec.produced, end: rec.produced + data.length, data };
  rec.produced = frame.end;
  rec.queue.push(frame);
  if (rec.ws && rec.ws.readyState === WebSocket.OPEN && rec.id) rec.ws.send(data.buffer);
}

// 화면이 다시 켜졌을 때(또는 소리가 돌아왔을 때) 그동안 녹음이 멈췄던 구간을 알려 준다
function showMutedNotice() {
  if (!rec || document.visibilityState !== "visible" || rec.muted.length <= rec.mutedShown) return;
  const spans = rec.muted.slice(rec.mutedShown).map(([a, b]) => `${fmtTime(a / TARGET_RATE)}~${fmtTime(b / TARGET_RATE)}`);
  rec.mutedShown = rec.muted.length;
  setStatus(`화면이 꺼진 동안 녹음이 멈췄어요 (${spans.join(", ")}). 지금은 다시 녹음 중이에요.`);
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
    const timer = setTimeout(() => { if (!opened) { ws.close(); reject(new Error("연결 시간 초과")); } }, 15000);  // 휴대폰은 외부 주소를 거쳐 느릴 수 있다

    ws.onmessage = ev => {
      const m = JSON.parse(ev.data);
      if (m.type === "session") {
        opened = true;
        clearTimeout(timer);
        clog("ws_open", { first, resume: !!params.resume, received: m.received });
        rec.ws = ws;
        rec.id = m.id;
        rec.disconnectedAt = null;
        if (params.reload) rec.produced = rec.acked = Math.max(rec.produced, m.received);
        dropAcked(m.received);
        resendPending();
        sendMode();
        modeFromServer(m);
        if (!first) { setStatus("녹음 중 · 다시 연결됨"); drawRec(); }
        resolve();
      } else if (m.type === "mode") {
        if (m.seq !== rec.modeSeq) return;  // 그 뒤에 또 눌렀다
        rec.modeWant = null;
        if (m.error) setStatus("바꾸지 못했어요: " + m.error);
        modeFromServer(m);
      } else if (m.type === "ack") {
        if (!rec.firstAck) { rec.firstAck = true; clog("first_ack", { received: m.received }); }
        dropAcked(m.received);
      } else if (m.type === "update") {
        rec.lines.splice(m.from, rec.lines.length - m.from, ...m.lines);
        rec.open = m.open;
        rec.tentative = m.tentative;
        if (m.lang) rec.lang = m.lang;
        rec.draft = m.draft || "";
        if (m.names) rec.names = m.names;
        if (m.engine && (m.engine !== rec.engine || m.engine_note !== rec.engineNote)) {
          const changed = rec.engine && m.engine !== rec.engine;
          rec.engine = m.engine; rec.engineNote = m.engine_note;
          if (rec.translate) showEngine(m.engine, m.engine_note);
          else {
            notesEngine = { engine: m.engine, note: m.engine_note };
            drawNotesEngine();
            if (changed) setStatus(`녹음 중 · Whisper로 받아쓰기를 이어 가요 (${m.engine_note || "Apple 받아쓰기 오류"})`);
          }
        }
        renderLive();
      } else if (m.type === "state") {
        setLiveState(m.state);
      } else if (m.type === "warning") {
        setStatus(m.message);
      } else if (m.type === "final") {
        rec.finalMsg = m;
      } else if (m.type === "error") {
        if (!opened) gone = true;
        setStatus(m.message);
      }
    };
    let gone = false;  // 이어 붙일 세션이 서버에 없음
    ws.onclose = ev => {
      clearTimeout(timer);
      clog("ws_close", { code: ev.code, opened, vis: document.visibilityState });
      if (!opened) checkWorker();  // 로그인이 풀려서인지 본다
      if (!opened) { reject(Object.assign(new Error(gone ? "이어서 녹음할 세션이 없음" : "연결 실패"), { sessionGone: gone })); return; }
      if (!rec || rec.ws !== ws) return;
      rec.ws = null;
      if (rec.finalMsg || rec.stopSent) return;  // 정상 종료, 또는 서버가 마무리하는 중 (다시 붙지 않는다)
      scheduleReconnect();
    };
  });
}

function scheduleReconnect() {
  if (!rec || rec.mode !== "stream") return;
  if (rec.disconnectedAt === null) rec.disconnectedAt = Date.now();
  const elapsed = Date.now() - rec.disconnectedAt;
  if (elapsed > reconnectLimitMs(rec.recordOnly)) {
    setStatus("서버와 연결이 끊겼어요. 연결 전까지 녹음된 부분은 저장돼 있어요.");
    abortStream();
    return;
  }
  setStatus("연결이 끊겨서 다시 연결하는 중... (녹음은 계속돼요)");
  drawRec();
  const delay = Math.min(5000, 1000 * Math.pow(2, Math.floor(elapsed / 3000)));
  setTimeout(async () => {
    if (!rec || rec.ws) return;
    try {
      await connect({ resume: rec.id }, false);
    } catch (e) {
      if (e.sessionGone) { setStatus("서버가 이 녹음을 이미 마무리했어요. 그때까지 녹음된 부분은 저장돼 있어요."); abortStream(); return; }
      scheduleReconnect();
    }
  }, delay);
}

function releaseAudio() {
  showActivity(false);
  try { rec.audio.node.port.onmessage = null; rec.audio.ctx.close(); } catch (e) {}
  rec.stream.getTracks().forEach(t => t.stop());
  stopTabAudio();
  if (rec.wakeLock) rec.wakeLock.release().catch(() => {});
}

function abortStream() {
  const id = rec.id, was = rec.translate && !rec.usedNotes;
  localStorage.removeItem("vn.active");
  releaseAudio();
  rec = null;
  bindNextNote(null);
  setRecordingUi(false);
  afterStop(id, was);
}
// 녹음이 끝난 뒤: 저장된 회의를 보여 준다. 번역 화면은 번역 글을 더 볼 수 있게 그대로 두고 여는 단추만 붙인다
function afterStop(id, translated) {
  refreshNotesEngine();  // 다음 녹음에 쓸 받아쓰기 (방금 녹음에서 바뀌었거나, 녹음하는 동안 설정을 바꿨을 수 있다)
  refreshSttStatus();
  if (!id) { if (page === "notes") showTab("new"); return; }
  pollRecording(id);
  if (!translated) trViewEl.innerHTML = "";  // 앞서 번역한 다른 회의의 줄이 남지 않게
  drawTrStart();
  if (!translated) { if (page === "new" || page === "translate") showTab("notes"); return; }
  trViewEl.insertAdjacentHTML("beforeend", `<button class="btn tr-open">저장된 회의 열기 →</button>`);
  trViewEl.lastElementChild.addEventListener("click", () => (viewedId === id ? showTab("notes") : openRecording(id)));
  drawTrStart();
  trViewEl.scrollTop = trViewEl.scrollHeight;
}

// ---------------------------------------------------------------------------
// 용어집
// ---------------------------------------------------------------------------

const glChipsEl = document.querySelector(".gl-chips");
const glHistoryEl = document.querySelector(".gl-history");
const glCountEl = document.querySelector(".gl-count");
const glForm = document.querySelector(".gl-form");

const GL_STATUS = { ok: "갱신", skipped: "건너뜀", error: "실패" };

let glOpen = null;  // 표기를 펼쳐 본 용어

function renderMapping(g) {
  const box = document.querySelector(".gl-map");
  const t = g.terms.find(x => x.term === glOpen);
  box.hidden = !t;
  if (!t) return;
  const auto = t.auto_forms || [];
  const keep = new Set(t.keep_forms || []);  // 화면에서 되돌려 "바꾸지 않음"이 된 표기: 줄을 그어 보인다
  const chip = (f, del) => `<span class="gl-form-chip${del ? "" : " auto"}${keep.has(f) ? " kept" : ""}">${escapeHtml(f)}${del ? `<button data-form="${escapeHtml(f)}" title="이 표기 지우기">×</button>` : ""}</span>`;
  box.innerHTML = `
    <div class="gl-map-head">${escapeHtml([...auto, ...t.misheard_as].filter(f => !keep.has(f)).join(", ") || "(표기 없음)")} → <b>${escapeHtml(t.term)}</b></div>
    <div class="gl-map-row"><span class="gl-map-label">자동 표기</span>${auto.map(f => chip(f, false)).join("") || `<span class="gl-map-none">없음 (약어·발음 표에 없는 용어)</span>`}</div>
    <div class="gl-map-row"><span class="gl-map-label">저장된 표기</span>${t.misheard_as.map(f => chip(f, true)).join("") || `<span class="gl-map-none">없음</span>`}</div>
    ${(t.keep_forms || []).length ? `<div class="gl-map-row"><span class="gl-map-label">바꾸지 않음</span>${t.keep_forms.map(f => `<span class="gl-form-chip">${escapeHtml(f)}<button data-keep="${escapeHtml(f)}" title="다시 바꾸게 하기">×</button></span>`).join("")}</div>` : ""}
    <form class="gl-map-form"><input name="form" placeholder="이렇게 잘못 받아써요 (예: 핸도버)" autocomplete="off" maxlength="40"><button class="btn" type="submit">표기 추가</button></form>
    <div class="gl-map-note">${g.fix_enabled ? "정밀 처리 뒤 이 표기들을 용어로 바꿔요. 이미 끝난 녹음은 ⋯ 메뉴의 '용어집으로 고치기'를 눌러 주세요." : "용어 고치기가 꺼져 있어요 (GLOSSARY_FIX=0)."} 한글이 들어간 표기만 바꾸는 데 써요.</div>`;
  const path = `/api/glossary/terms/${encodeURIComponent(t.term)}/misheard`;
  box.querySelectorAll("button[data-keep]").forEach(b => b.addEventListener("click", async () => {
    renderGlossary(await safeFetchJson(`/api/glossary/terms/${encodeURIComponent(t.term)}/keep/${encodeURIComponent(b.dataset.keep)}`, { method: "DELETE" }, 0));
  }));
  box.querySelectorAll("button[data-form]").forEach(b => b.addEventListener("click", async () => {
    renderGlossary(await safeFetchJson(`${path}/${encodeURIComponent(b.dataset.form)}`, { method: "DELETE" }, 0));
  }));
  box.querySelector(".gl-map-form").addEventListener("submit", async e => {
    e.preventDefault();
    const v = e.target.form.value.trim();
    if (!v) return;
    const form = new FormData();
    form.append("text", v);
    try {
      renderGlossary(await safeFetchJson(path, { method: "POST", body: form }, 0));
    } catch (err) {
      setStatus("표기 추가 실패: " + err.message);
    }
  });
}

function renderGlossary(g) {
  const inPrompt = new Set(g.prompt.split(", ").filter(Boolean));
  glCountEl.textContent = `힌트 ${inPrompt.size}개 / 전체 ${g.terms.length}개`;
  glChipsEl.innerHTML = g.terms.map(t => {
    const cls = ["gl-chip", t.source === "manual" ? "manual" : t.source === "ai" ? "ai" : "", inPrompt.has(t.term) ? "" : "out"].join(" ");
    const tip = [`${t.count}회 등장`, t.misheard_as.length ? `잘못 받아쓴 표기: ${t.misheard_as.join(", ")}` : ""].filter(Boolean).join(" · ");
    const n = (t.auto_forms || []).length + t.misheard_as.length;
    return `<span class="${cls}${t.term === glOpen ? " open" : ""}" title="${escapeHtml(tip)}"><span class="gl-term" data-open="${escapeHtml(t.term)}">${escapeHtml(t.term)}${n ? `<small> ${n}</small>` : ""}</span><button data-term="${escapeHtml(t.term)}" title="삭제">×</button></span>`;
  }).join("") || `<div class="empty-hint">아직 용어가 없어요.</div>`;
  glChipsEl.querySelectorAll("button[data-term]").forEach(b => b.addEventListener("click", async () => {
    if (!confirm(`용어집에서 "${b.dataset.term}"을(를) 지울까요?`)) return;
    renderGlossary(await safeFetchJson(`/api/glossary/terms/${encodeURIComponent(b.dataset.term)}`, { method: "DELETE" }));
  }));
  // 칩을 누르면 이 용어로 바꾸는 표기를 보여 준다: 자동 표기(알파벳 이름·발음 표)와 저장된 표기(misheard_as, 직접 추가·지우기)
  glChipsEl.querySelectorAll("[data-open]").forEach(el => el.addEventListener("click", () => {
    glOpen = glOpen === el.dataset.open ? null : el.dataset.open;
    renderGlossary(g);
  }));
  renderMapping(g);
  const hist = g.history.slice(0, 5).map(h => {
    const what = h.status === "ok"
      ? [h.added.length ? `추가 ${h.added.join(", ")}` : "", h.confirmed.length ? `확인 ${h.confirmed.length}개` : ""].filter(Boolean).join(" · ") || "변화 없음"
      : h.note;
    return `${localStamp(h.at)} ${GL_STATUS[h.status] || h.status}: ${escapeHtml(what)}`;
  });
  glHistoryEl.innerHTML = (g.ai_enabled ? `AI 자동 갱신: 이 컴퓨터의 ${escapeHtml(g.ai_model || "gemma4")}<br>`
    : "AI 자동 갱신 꺼짐: 요약이 꺼져 있어요 (SUMMARY_BACKEND=off).<br>") + hist.join("<br>");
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
  clog("stop", { sec: Math.round(rec.produced / TARGET_RATE) });
  releaseAudio();
  setStatus("마무리하는 중...");
  const ended = statusBar("녹음을 마무리하는 중");
  drawRec();
  trRecBtn.textContent = "마무리하는 중…";
  recBtns.forEach(b => b.textContent = "마무리하는 중…");
  // 연결이 끊겨 있으면 다시 붙을 때까지 기다렸다가(남은 오디오를 먼저 보낸 뒤) 종료를 알린다
  const deadline = Date.now() + 30000;
  while (!(rec.ws && rec.ws.readyState === WebSocket.OPEN) && Date.now() < deadline) {
    await new Promise(r => setTimeout(r, 300));
  }
  const id = rec.id, was = rec.translate && !rec.usedNotes;
  if (rec.ws && rec.ws.readyState === WebSocket.OPEN) {
    rec.stopSent = true;
    rec.ws.send(JSON.stringify({ type: "stop" }));
    setTimeout(loadHistory, 300);  // 목록에도 "마무리하는 중"으로
    const waitUntil = Date.now() + 60000;
    while (!rec.finalMsg && rec.ws && Date.now() < waitUntil) await new Promise(r => setTimeout(r, 100));
  }
  if (rec.finalMsg) {
    rec.lines = rec.finalMsg.lines;
    rec.open = { speaker: null, text: "" };
    rec.tentative = "";
    renderLive();
  }
  if (rec.finalMsg) localStorage.removeItem("vn.active");  // 마무리 못 했으면 다음에 열 때 이어서/마무리할 수 있게 남긴다
  // 번역 화면에는 이 글이 그대로 남아 아직 안 끝난 것처럼 보인다
  setStatus(rec.finalMsg ? "녹음을 저장했어요." : "받은 데까지는 서버가 곧 마무리해요.");
  rec = null;
  ended();
  flushNotes();
  bindNextNote(null);
  setRecordingUi(false);
  loadHistory();
  afterStop(id, was);
}

function lineHtml(speaker, html) {
  const color = speaker ? speakerColorByNum(speaker) : "#c7c7cc";
  // 등록한 목소리로 붙인 이름 (녹음 중): 없으면 번호
  const name = speaker && rec && rec.names && rec.names[speaker];
  return `<div class="transcript-line plain"><span class="who" style="--c:${color}">${speaker ? escapeHtml(name || `화자 ${speaker}`) : "…"}</span><div class="text">${html}</div></div>`;
}
// 녹음 중 외국어 줄 아래의 한국어 번역 (번역을 기다리면 "번역 중…")
const liveTrHtml = l => !l.lang || l.lang === "ko" ? "" : l.tr ? `<span class="tr-under">${escapeHtml(l.tr)}</span>`
  : l.tr_pending ? `<span class="tr-under tentative">번역 중…</span>` : "";

function renderLive() {
  if (!rec || rec.recordOnly) return;
  if (rec.translate) {
    renderTranslate();
    transcriptEl.innerHTML = `<div class="empty-hint">'실시간 번역' 화면에서 녹음 중이에요.</div>`;
    summaryEl.innerHTML = `<div class="empty-hint">요약은 녹음을 마친 뒤 버튼을 눌러 만들어요.</div>`;
    return;
  }
  const atBottom = transcriptCard.scrollHeight - transcriptCard.scrollTop - transcriptCard.clientHeight < 80;
  let html = rec.lines.map(l => lineHtml(l.speaker, escapeHtml(l.text) + liveTrHtml(l))).join("");
  const openText = rec.open.text ? escapeHtml(rec.open.text) : "";
  const tent = rec.tentative ? `<span class="tentative">${openText ? " " : ""}${escapeHtml(rec.tentative)}</span>` : "";
  if (openText || tent) {
    const last = rec.lines[rec.lines.length - 1];
    // 화자가 아직 안 정해졌으면 직전 화자 자리에 흐리게 표시
    html += lineHtml(rec.open.speaker || (openText ? null : last && last.speaker), openText + tent);
  }
  transcriptEl.innerHTML = html || `<div class="empty-hint">듣는 중...</div>`;
  summaryEl.innerHTML = `<div class="empty-hint">녹음을 마치면 등록한 목소리로 화자를 맞추고 요약을 만들어요.</div>`;
  if (atBottom) transcriptCard.scrollTop = transcriptCard.scrollHeight;
}

// ---------------------------------------------------------------------------
// 실시간 번역 탭: 같은 녹음 장치(마이크·WebSocket)를 쓰고, 서버에 mode=translate로 알린다.
// 서버가 줄마다 lang(원문 언어)·tr(번역)·tr_pending(번역 기다림)을 붙여 보낸다
// ---------------------------------------------------------------------------

const trCard = document.querySelector(".tr-card");
const trViewEl = document.querySelector(".tr-view");
const trRecBtn = document.querySelector(".tr-rec-btn");
const trLangsSel = document.querySelector(".tr-langs");
const trFullBtn = document.querySelector(".tr-full-btn");
const trStatusEl = document.querySelector(".tr-status");
const trGlChk = document.querySelector(".tr-gl-chk");
const trEngineEl = document.querySelector(".tr-engine");
const trInstallBtn = document.querySelector(".tr-install");
const trPage = document.querySelector(".tr-page");
const trNeedEl = document.querySelector(".tr-need");
const trSetEl = document.querySelector(".tr-set");
const trEngineBar = document.querySelector(".tr-engine-bar");
const trNewBtn = document.querySelector(".tr-new");
// 시작 화면(가운데 틀)과 넓은 줄 보기를 가른다: 녹음 중이거나 번역한 줄이 남아 있으면 넓게
function drawTrStart() {
  const on = document.body.classList.contains("recording");
  trPage.classList.toggle("idle", !on && !trViewEl.querySelector(".tr-line, .tr-open"));
  trNewBtn.hidden = on;
}
// 앞서 번역한 줄을 치우고 시작 화면으로 (저장된 회의는 그대로다)
function clearTranslate() {
  if (rec || recBtns[0].disabled) return;
  setTrFull(false);
  if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
  trViewEl.innerHTML = "";
  setStatus("");
  drawTrStart();
}
trNewBtn.addEventListener("click", clearTranslate);
// 접어 둔 "번역 설정" 줄에 지금 고른 값을 보여 준다
function drawTrSet() {
  document.querySelector(".tr-set-now").textContent = [`용어집 ${trGlChk.checked ? "참고" : "참고 안 함"}`, trTabChk.checked && "화상 회의 소리 함께"].filter(Boolean).join(", ");
}
const LANG_NAME = { ko: "한국어", en: "영어", ja: "일본어" };
let nextTranslate = null;  // 다음에 시작할 녹음이 번역 녹음이면 언어 쌍
const LANG_TAG = { ko: "KO", en: "EN", ja: "JA" };
// 언어 쌍은 마지막에 고른 것을 기억한다 (일본어 회의가 이어질 때 매번 고르지 않게)
if ([...trLangsSel.options].some(o => o.value === localStorage.getItem("vn.trlangs"))) trLangsSel.value = localStorage.getItem("vn.trlangs");
trLangsSel.addEventListener("change", () => localStorage.setItem("vn.trlangs", trLangsSel.value));
trLangsSel.addEventListener("change", () => { if (rec && rec.translate && !rec.stopping) switchMode("translate"); });
document.querySelectorAll(".mode-tabs button").forEach(b => b.addEventListener("click", () => goMode(b.dataset.mode)));

trRecBtn.addEventListener("click", async () => {
  if (rec) {
    trRecBtn.disabled = true;
    recBtns.forEach(b => b.disabled = true);
    if (rec.mode === "stream") await stopStream();
    else rec.mediaRecorder.stop();
    return;
  }
  if (recBtns[0].disabled || !dropSumEdit()) return;
  nextTranslate = trLangsSel.value.split(",");
  // 화상 회의 소리: 공유 창은 버튼을 누른 그 순간에 열어야 한다 (await 뒤에 부르면 브라우저가 막는다)
  tabAudioWait = trTabChk.checked ? askTabAudio() : null;
  startRecording(null);
});

// ---------- 화상 회의 소리 (번역 탭, 켰을 때만) ----------
// Google Meet 같은 화상 회의를 이 컴퓨터 Chrome에서 할 때, 상대 목소리는 마이크가 아니라 탭에서 나온다 (이어폰을 끼면
// 마이크에 아예 안 잡힌다). 공유 창에서 회의 탭과 "탭 오디오 공유"를 고르면 그 탭 소리를 마이크 소리와 그냥 더해서
// 지금과 같은 길로 보낸다. 영상은 받자마자 끈다. 거부하거나 중간에 끊기면 마이크만으로 계속 녹음하고 알려 준다
const trTabChk = document.querySelector(".tr-tab-chk");
const trTabNote = document.querySelector(".tr-tab-note");
let tabAudioWait = null;   // 공유 창 응답(Promise<MediaStream|null>)
let tabStream = null;      // 지금 섞고 있는 탭 소리
trTabChk.checked = localStorage.getItem("vn.tabaudio") === "1";
const drawTabNote = () => { trTabNote.hidden = !trTabChk.checked; drawTrSet(); };
trGlChk.addEventListener("change", drawTrSet);
trTabChk.addEventListener("change", () => { localStorage.setItem("vn.tabaudio", trTabChk.checked ? "1" : "0"); drawTabNote(); });
if (!navigator.mediaDevices?.getDisplayMedia) { trTabChk.checked = false; trTabChk.parentElement.hidden = true; }  // 휴대폰 브라우저에는 없다
drawTabNote();

// ---------- 가볍게 (번역 속도 우선, 한·일(+영어)만) ----------
// 켜면 서버가 Whisper 다시 받아쓰기·말하는 중 초벌을 끄고 Apple 글만으로 번역한다. 녹음 중에도 바꿀 수 있다
const trLightChk = document.querySelector(".tr-light-chk");
const trLightNote = document.querySelector(".tr-light-note");
trLightChk.checked = localStorage.getItem("vn.trlight") === "1";
const drawLight = () => {
  // 이제 번역 녹음은 늘 가볍게 돈다 (Whisper 다시 받아쓰기·말하는 중 초벌 없음). 단추는 숨긴다
  document.querySelector(".tr-light").hidden = true;
  trLightNote.hidden = true;
};
trLightChk.addEventListener("change", () => {
  localStorage.setItem("vn.trlight", trLightChk.checked ? "1" : "0");
  drawLight();
  if (rec && rec.translate && rec.ws && rec.ws.readyState === WebSocket.OPEN)
    rec.ws.send(JSON.stringify({ type: "light", on: trLightChk.checked }));
});
trLangsSel.addEventListener("change", drawLight);
drawLight();

function askTabAudio() {
  if (!navigator.mediaDevices?.getDisplayMedia) return Promise.resolve(null);
  return navigator.mediaDevices.getDisplayMedia({
    video: true,  // Chrome은 영상 없이 공유를 못 연다 (받자마자 끈다)
    audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false },
    preferCurrentTab: false, selfBrowserSurface: "exclude", surfaceSwitching: "include", systemAudio: "include",
  }).catch(e => { clog("tab_audio_err", { err: errName(e) }); return null; });
}

async function mixTabAudio(ctx, node) {
  const wait = tabAudioWait;
  tabAudioWait = null;
  if (!wait) return;
  setStatus("공유할 회의 탭을 골라 주세요 ('탭 오디오 공유'를 켜 주세요)");
  const s = await wait;
  if (!s) { setStatus("화상 회의 소리를 받지 못했어요. 마이크 소리만으로 녹음해요."); return; }
  s.getVideoTracks().forEach(t => t.stop());
  const track = s.getAudioTracks()[0];
  if (!track) {
    s.getTracks().forEach(t => t.stop());
    setStatus("공유에 소리가 없어요 (탭을 고르고 '탭 오디오 공유'를 켜야 해요). 마이크 소리만으로 녹음해요.");
    return;
  }
  try {
    ctx.createMediaStreamSource(new MediaStream([track])).connect(node);
  } catch (e) {
    clog("tab_audio_mix_err", { err: errName(e) });
    s.getTracks().forEach(t => t.stop());
    setStatus("화상 회의 소리를 섞지 못했어요. 마이크 소리만으로 녹음해요.");
    return;
  }
  tabStream = s;
  clog("tab_audio_ok", { label: track.label });
  track.addEventListener("ended", () => {
    if (tabStream !== s) return;
    tabStream = null;
    setStatus("화상 회의 소리 공유가 끊겼어요. 마이크 소리만으로 계속 녹음해요.");
  });
  setStatus("녹음 중 · 화상 회의 소리도 함께 받는 중");
}

function stopTabAudio() {
  // 시작이 중간에 실패해 아직 섞지 않은 공유도 닫는다 (공유 중 표시가 남지 않게)
  if (tabAudioWait) tabAudioWait.then(s => s && s.getTracks().forEach(t => t.stop()));
  tabAudioWait = null;
  if (tabStream) { tabStream.getTracks().forEach(t => t.stop()); tabStream = null; }
}

// 받아쓰기 엔진: 이 Mac에 Apple 받아쓰기와 언어팩이 있으면 Apple(기기 안, GPU를 안 씀), 아니면 Whisper.
// 언어팩이 없으면 "언어팩 받기" 버튼을 보여 주고, 누를 때만 macOS가 받는다
function showEngine(engine, note) {
  trEngineEl.textContent = engine === "apple" ? "받아쓰기: Apple (이 Mac 안에서)"
    : `받아쓰기: Whisper${note ? ` (${note})` : ""}`;
}
async function refreshSttStatus() {
  try {
    const r = await fetch(`/api/stt/status?langs=${encodeURIComponent(trLangsSel.value)}`);
    const st = await r.json();
    showEngine(st.engine, st.reason);
    const need = st.installable || [];
    trInstallBtn.hidden = !need.length || st.setting === "whisper";
    trInstallBtn.dataset.lang = need[0] || "";
    trInstallBtn.textContent = need.length ? `${LANG_NAME[need[0]] || need[0]} 언어팩 받기` : "";
    trInstallBtn.disabled = false;
    placeEngine(!trInstallBtn.hidden);
  } catch (e) {
    trEngineEl.textContent = "받아쓰기 상태를 확인하지 못했어요. 서버가 켜져 있는지 봐 주세요.";
    trInstallBtn.hidden = true;
    placeEngine(true);
  }
}
// 받을 것이 있거나 오류면 접힌 설정 밖에 보여 준다
function placeEngine(out) {
  trNeedEl.hidden = !out;
  (out ? trNeedEl : trSetEl).append(trEngineBar);
}
trInstallBtn.addEventListener("click", async () => {
  const lang = trInstallBtn.dataset.lang;
  trInstallBtn.disabled = true;
  trInstallBtn.textContent = `${LANG_NAME[lang] || lang} 언어팩 받는 중… (몇 분 걸릴 수 있어요)`;
  const form = new FormData(); form.append("lang", lang);
  const ended = busyBar(trInstallBtn.parentElement, "언어팩을 받는 중", { after: true });
  try {
    const r = await fetch("/api/stt/install", { method: "POST", body: form });
    if (!r.ok) throw new Error(await r.text());
  } catch (e) {
    ended();
    trInstallBtn.textContent = "언어팩을 받지 못했어요. 다시 눌러 주세요";
    trInstallBtn.disabled = false;
    return;
  }
  ended();
  refreshSttStatus();
});
trLangsSel.addEventListener("change", refreshSttStatus);
refreshSttStatus();

// 상태 글은 번역 화면 안에도 보여 준다
const statusObserver = new MutationObserver(() => { trStatusEl.textContent = statusEls[0]?.textContent || ""; });
if (statusEls[0]) statusObserver.observe(statusEls[0], { childList: true, characterData: true, subtree: true });

function trLineHtml(speaker, srcHtml, lang, dstHtml, cls) {
  const color = speaker ? speakerColorByNum(speaker) : "#c7c7cc", named = speaker && rec && rec.names && rec.names[speaker];
  return `<div class="tr-line${cls ? " " + cls : ""}" style="--c:${color}">
    <div class="tr-src"><b>${named ? escapeHtml(named) : speaker ? `화자 ${speaker}` : "…"}</b>${lang ? `<span class="tr-lang">${LANG_TAG[lang] || lang}</span>` : ""}${srcHtml}</div>
    ${dstHtml}</div>`;
}

function renderTranslate() {
  const atBottom = trViewEl.scrollHeight - trViewEl.scrollTop - trViewEl.clientHeight < 80;
  // 확정 번역(gemma4)이 아직 없으면 초벌 번역(Apple 번역)을 흐리게 보여 준다
  const draftHtml = t => `<div class="tr-dst draft">${escapeHtml(t)}</div>`;
  // 번역하면서 받아쓰기를 고친 곳: 원문은 그대로 두고 번역 밑에 작게
  const fixHtml = l => l.fix && l.fix.length ? `<div class="tr-fix">고친 곳: ${l.fix.map(([a, b]) =>
    `<s>${escapeHtml(a)}</s> → ${escapeHtml(b)}`).join(", ")}</div>` : "";
  // 말한 순서대로: 확정 번역이 온 곳은 확정을, 아직인 곳은 그 자리에 초벌을 (초벌도 없으면 …)
  const partsHtml = parts => parts.map(([t, wait], i) => !wait ? escapeHtml(t)
    : `<span class="draft${i && parts[i - 1][1] ? " cont" : ""}">${escapeHtml(t || "…")}</span>`).join(" ");
  // 숨은 뜻 (⚠): 일본어 회의 표현의 속뜻. 앞의 두 개만
  const nuanceHtml = l => (l.nuance || []).slice(0, 2).map(n => `<div class="tr-nuance">⚠ ${escapeHtml(n.term)}: ${escapeHtml(n.note)}</div>`).join("");
  let html = rec.lines.map(l => {
    const parts = l.tr_parts || (l.tr ? [[l.tr, false]] : []);
    // 한국어는 받아쓰기만 한다 (번역 칸 없음)
    return trLineHtml(l.speaker, escapeHtml(l.text), l.lang, l.lang === "ko" && !parts.some(p => p[0]) ? ""
      : parts.some(p => p[0]) ? `<div class="tr-dst">${partsHtml(parts)}</div>${fixHtml(l)}${nuanceHtml(l)}`
      : `<div class="tr-dst pending">${l.tr_pending ? "번역 중…" : "(번역 없음)"}</div>${nuanceHtml(l)}`);
  }).join("");
  const openText = rec.open.text ? escapeHtml(rec.open.text) : "";
  const tent = rec.tentative ? `<span class="tentative">${openText ? " " : ""}${escapeHtml(rec.tentative)}</span>` : "";
  if (openText || tent) {
    const last = rec.lines[rec.lines.length - 1];
    html += trLineHtml(rec.open.speaker || (last && last.speaker), openText + tent, rec.lang,
      rec.draft ? draftHtml(rec.draft) : rec.lang === "ko" ? "" : `<div class="tr-dst pending">말하는 중…</div>`, "live");
  }
  trViewEl.innerHTML = html || `<div class="tr-hint">듣는 중... 말을 시작하면 여기에 원문과 번역이 나와요.</div>`;
  if (atBottom) trViewEl.scrollTop = trViewEl.scrollHeight;
}

// 전체 화면: 지원하면 브라우저 전체 화면, 아니면(iPhone Safari) 화면을 꽉 채우는 CSS로
function setTrFull(on) {
  trCard.classList.toggle("full", on && !document.fullscreenElement);
  trFullBtn.textContent = on ? "전체 화면 닫기" : "전체 화면";
  trViewEl.scrollTop = trViewEl.scrollHeight;
}
trFullBtn.addEventListener("click", async () => {
  const on = !(document.fullscreenElement || trCard.classList.contains("full"));
  if (!on) {
    if (document.fullscreenElement) await document.exitFullscreen().catch(() => {});
    setTrFull(false);
    return;
  }
  if (trCard.requestFullscreen) {
    try { await trCard.requestFullscreen(); setTrFull(true); return; } catch (e) { /* 안 되면 CSS로 */ }
  }
  setTrFull(true);
});
document.addEventListener("fullscreenchange", () => { if (!document.fullscreenElement) setTrFull(trCard.classList.contains("full")); });
document.addEventListener("keydown", e => { if (e.key === "Escape" && trCard.classList.contains("full")) setTrFull(false); });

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
  rec = { mode: "legacy", startedAt: Date.now(), stream, mediaRecorder, chunks: [] };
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
  renderResult({ status: "uploading", transcript: null, summary: null });

  const form = new FormData();
  const ext = blob.type.includes("mp4") ? "mp4" : "webm";
  form.append("audio", blob, `recording.${ext}`);
  form.append("num_speakers", String(numSpeakers()));
  form.append("stt_langs", sttLangs());
  for (const [k, v] of Object.entries(noteVals(nextNoteEls[0]))) form.append(k, v);

  try {
    const data = await safeFetchJson("/api/recordings", { method: "POST", body: form });
    bindNextNote(null);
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
  finishing: "마무리하는 중...",
  recorded: "녹음됨",
  transcribing: "텍스트 만드는 중...",
  summarizing: "요약 중...",
  queued: "차례 기다리는 중",
  converting: "파일 변환 중...",
  done: "완료",
  error: "처리 실패",
};

function statusLabel(data) {
  if (data.status === "summarizing" && data.translating) return "번역 중...";
  if (data.status === "done" && !data.summary_info && !data.summary) return "텍스트 완료";  // 요약은 아직
  return STATUS_LABEL[data.status] || data.status;
}

// 무료 터널 특성상 응답이 간헐적으로 HTML 에러 페이지로 올 때가 있어서, 실패하면 몇 번 더 시도해본다.
// 외부 주소로 연 기기에서 로그인이 풀렸을 때. 녹음하거나 고치던 것이 사라지지 않게 화면은 그대로 두고 새 탭에서 로그인하게 한다.
// 녹음 중 끊겼으면 소리는 이 화면에 쌓이고, 다시 로그인하면 5초 안에 저절로 이어 붙는다 (scheduleReconnect)
const loginBar = document.querySelector(".login-bar");
let loginOut = false;
function loginLost(on) {
  if (on === loginOut) return;
  loginOut = on;
  loginBar.hidden = !on;
  if (on) loginTimer();
}
async function loginTimer() {  // 새 탭에서 로그인하고 돌아오면 저절로 사라지게
  while (loginOut) { await new Promise(r => setTimeout(r, 3000)); await checkWorker(); }
}
loginBar.querySelector("button").addEventListener("click", () => {
  if (rec || upload || lineDirty() || summaryDirty()) window.open("/login?back=1", "_blank");
  else location.reload();
});

async function safeFetchJson(url, options, retries = 2) {
  for (let i = 0; i <= retries; i++) {
    try {
      const res = await fetch(url, options);
      if (res.status === 401) loginLost(true);
      const contentType = res.headers.get("content-type") || "";
      if (!contentType.includes("application/json")) throw new Error("일시적 연결 문제");
      const data = await res.json();
      if (!res.ok) throw Object.assign(new Error(data.detail || "요청 실패"), { status: res.status });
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
    if (statusEls[0].textContent.startsWith("연결 불안정")) setStatus("");
    renderResult(data);
    if (!PENDING.has(data.status) && data.status !== "recording") {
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

// 줄 자료가 없는 글(옛 녹음, 임시 글)의 화자 이름 → 번호. "화자 N"은 그 번호로, 이름은 나온 순서대로 남은 번호를 준다 (색이 겹치지 않게)
function speakerNums(names) {
  const out = new Map();
  names.forEach(n => { const m = n.match(/^화자 ?(\d+)$/); if (m) out.set(n, Number(m[1])); });
  let next = 1;
  names.forEach(n => {
    if (out.has(n)) return;
    while ([...out.values()].includes(next)) next++;
    out.set(n, next);
  });
  return out;
}

// 용어 고치기가 바꾼 단어를 글 안에서 살짝 표시한다. fixes: [{line, from, to}] (line은 결과 줄 번호, 없으면 전체 글)
// 용어 바꾸기 표시: 바꾼 용어는 노란 표시(누르면 원래 표기로 되돌리기), 흔한 한국어 단어라 바꾸지 않고 제안만 한 것은
// 점선 밑줄과 "용어?"(누르면 바꾸기 / 바꾸지 않기). line이 있으면 누를 수 있다
function markFixed(html, fixes, line) {
  if (!fixes.length) return html;
  // 긴 것부터 한 번에 찾는다 ("VoLTE" 안의 "LTE"를 따로 감싸지 않게). 바꾼 것은 용어(to)를, 제안은 원래 표기(from)를 찾는다
  const found = new Map();
  fixes.forEach(f => {
    const key = escapeHtml(f.suggest ? f.from : f.to);
    if (!found.has(key)) found.set(key, f);
  });
  const re = new RegExp([...found.keys()].sort((a, b) => b.length - a.length)
    .map(t => t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|"), "g");
  const q = s => escapeHtml(s).replace(/"/g, "&quot;");
  return html.replace(re, m => {
    const f = found.get(m);
    const data = line == null ? "" : ` data-line="${line}" data-from="${q(f.from)}" data-to="${q(f.to)}" role="button" tabindex="0"`;
    return f.suggest
      ? `<mark class="suggest"${data} title="${q(f.to)}일 수 있어요. 누르면 바꾸거나 그대로 둬요">${m}<small>${escapeHtml(f.to)}?</small></mark>`
      : `<mark class="fixed"${data} title="원래 받아쓴 표기: ${q(f.from)}${line == null ? "" : ". 누르면 되돌려요"}">${m}</mark>`;
  });
}

function renderTranscript(text, fixes) {
  const lines = text.split("\n").filter(l => l.trim());
  const fixesOf = i => (fixes || []).filter(f => f.line === i);
  const speakerLine = /^\[(.+?)\]\s*(.*)$/;
  const matched = lines.map(l => l.match(speakerLine));
  if (lines.length && matched.every(Boolean)) {
    const nums = speakerNums(matched.map(m => m[1]));
    return matched.map((m, i) => {
      const [, speaker, body] = m;
      return `<div class="transcript-line plain"><span class="who" style="--c:${speakerColorByNum(nums.get(speaker))}">${escapeHtml(speaker)}</span>
        <div class="text">${markFixed(escapeHtml(body), fixesOf(i))}</div></div>`;
    }).join("");
  }
  return `<div class="transcript-line plain"><div class="text">${markFixed(escapeHtml(text), fixes || [])}</div></div>`;
}

// "이번 녹음에서 고친 용어 N곳": 펼치면 원래 표기 → 바꾼 표기 (같은 것은 묶어서 횟수)
function glossaryFixHtml(data) {
  const all = data.glossary_fix || [];
  const fx = all.filter(f => !f.suggest);
  const sug = all.filter(f => f.suggest).length;
  const sugNote = sug ? `<div class="gl-meta">흔한 낱말이라 바꾸지 않고 제안만 한 곳 ${sug}곳: 대화에서 점선 밑줄을 눌러 바꿀 수 있어요.</div>` : "";
  if (!fx.length) return sugNote;
  const groups = new Map();
  fx.forEach(f => { const k = `${f.from}\u0000${f.to}`; groups.set(k, (groups.get(k) || 0) + 1); });
  const rows = [...groups].sort((a, b) => b[1] - a[1]).map(([k, n]) => {
    const [from, to] = k.split("\u0000");
    return `<li>${escapeHtml(from)} → <b>${escapeHtml(to)}</b>${n > 1 ? ` <span class="muted">${n}번</span>` : ""}</li>`;
  }).join("");
  return `<details class="gl-fixed"><summary>이번 녹음에서 고친 용어 ${fx.length}곳</summary><ul>${rows}</ul>
    <div class="gl-meta">잘못 바뀐 곳은 대화에서 노란 표시를 눌러 되돌려요.</div></details>` + sugNote;
}

// 끝난 녹음의 대화 줄: 시각(누르면 거기부터 듣기), 이름(누르면 이 줄의 화자 바꾸기·나누기·합치기), 글(누르면 고치기)
const fmtClock = sec => fmtTime(sec || 0);
// 처리 중(locked)에는 색·시각·이름은 같고 누를 수만 없다
function renderLines(data, locked) {
  if (locked) return data.lines.map((l, i) => `<div class="transcript-line" data-i="${i}"><span class="line-time">${fmtClock(l.start)}</span>
        <div><span class="who" style="--c:${speakerColorByNum(l.speaker)}">${escapeHtml(spkName(data, l.speaker))}</span>
          <div class="text">${escapeHtml(l.text)}${l.tr ? `<span class="tr-under">${escapeHtml(l.tr)}</span>` : ""}</div></div></div>`).join("");
  const fixes = new Map();
  (data.glossary_fix || []).forEach(f => fixes.set(f.line, [...(fixes.get(f.line) || []), f]));
  const time = (l, i) => (hasSound() ? `<button class="line-time" data-i="${i}" title="여기부터 듣기">${fmtClock(l.start)}</button>` : `<span class="line-time">${fmtClock(l.start)}</span>`);
  return chipsHtml(data) + voiceNote(data) + carryNotes(data) + `<div class="termcheck"></div><div class="sus-list"></div>` +
    data.lines.map((l, i) => `<div class="transcript-line" data-i="${i}">${time(l, i)}
        <div><button class="who line-who" data-i="${i}" style="--c:${speakerColorByNum(l.speaker)}" title="화자 바꾸기, 줄 나누기·합치기" aria-haspopup="menu">${escapeHtml(spkName(data, l.speaker))} <i>▾</i></button>${l.edited ? `<span class="line-tag">직접 정함</span>` : l.unsure ? `<span class="line-tag unsure" title="${attr(l.unsure)}일 수도 있어요. 이름을 눌러 고르면 표시가 없어져요">확인 필요</span>` : ""}
          ${l.orig != null ? `<button class="line-fixed" data-i="${i}" title="처음 글을 보거나 되돌려요">직접 고침</button>` : ""}
          <div class="text" data-i="${i}">${markFixed(escapeHtml(l.text), fixes.get(i) || [], i)}${l.tr ? `<span class="tr-under">${escapeHtml(l.tr)}</span>` : ""}</div></div></div>`).join("");
}

// ---------- 줄 글 그 자리에서 고치기 ----------
// 저장하지 않은 글은 lineDraft에 들고 있어서, 다른 줄의 용어나 화자를 바꿔 화면을 다시 그려도 칸이 그대로 열린다
let lineDraft = null;  // {id, before, beforeTr, text, tr, learn}
const lineDirty = () => lineDraft && (lineDraft.text !== lineDraft.before || (lineDraft.tr ?? "") !== (lineDraft.beforeTr ?? ""));
const autoGrow = ta => { ta.style.height = "auto"; ta.style.height = ta.scrollHeight + 4 + "px"; };
const JOSA_END = /(?:으로|에서는|에서도|에서|에는|에게|부터|까지|처럼|보다|이라는|라는|이라고|라고|입니다|이에요|예요|하고|이나|이랑|은|는|이|가|을|를|에|의|도|만|과|와|로|나|랑|야|요)$/;

// 고치기 전후 글에서 바뀐 낱말 짝을 찾는다. 양쪽에 똑같이 붙은 조사와 문장 부호는 뗀다 ("프로그에서는"→"프로브에서는" = 프로그→프로브)
function changedWords(before, after) {
  const a = before.split(/\s+/).filter(Boolean), b = after.split(/\s+/).filter(Boolean);
  let s = 0, ea = a.length, eb = b.length;
  while (s < ea && s < eb && a[s] === b[s]) s++;
  while (ea > s && eb > s && a[ea - 1] === b[eb - 1]) { ea--; eb--; }
  const x = a.slice(s, ea), y = b.slice(s, eb);
  if (x.length * y.length > 250000) return [];
  const L = Array.from({ length: x.length + 1 }, () => new Uint16Array(y.length + 1));
  for (let i = x.length - 1; i >= 0; i--) for (let j = y.length - 1; j >= 0; j--)
    L[i][j] = x[i] === y[j] ? L[i + 1][j + 1] + 1 : Math.max(L[i + 1][j], L[i][j + 1]);
  const out = [];
  let i = 0, j = 0, p = [], q = [];
  const trim = t => t.replace(/^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu, "");
  const flush = () => {
    const add = (f, t) => {
      f = trim(f); t = trim(t);
      const m = f.match(JOSA_END);
      if (m && t.endsWith(m[0]) && f.length > m[0].length + 1 && t.length > m[0].length + 1) { f = f.slice(0, -m[0].length); t = t.slice(0, -m[0].length); }
      if (f !== t && f.replace(/\s/g, "").length >= 2 && t.length >= 2 && f.length <= 40 && t.length <= 40 && before.includes(f) && after.includes(t)
          && !out.some(o => o[0] === f)) out.push([f, t]);
    };
    if (p.length && p.length === q.length) p.forEach((f, k) => add(f, q[k]));
    else if (p.length && q.length && p.length <= 3 && q.length <= 3) add(p.join(" "), q.join(" "));
    p = []; q = [];
  };
  while (i < x.length || j < y.length) {
    if (i < x.length && j < y.length && x[i] === y[j]) { flush(); i++; j++; }
    else if (j >= y.length || (i < x.length && L[i + 1][j] >= L[i][j + 1])) p.push(x[i++]);
    else q.push(y[j++]);
  }
  flush();
  return out.slice(0, 5);
}

const NOT_TEXT = "small, .tr-under, .sus-gap";  // 줄 글이 아닌 덧글
// 누른 자리가 줄 글의 몇 번째 글자인지 (긴 줄에서 커서가 그 자리에 놓이게). 용어 표시의 덧글과 번역은 세지 않는다
function clickOffset(el, e) {
  const r = document.caretRangeFromPoint ? document.caretRangeFromPoint(e.clientX, e.clientY) : null;
  if (!r || !el.contains(r.startContainer)) return 0;
  const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
  let n = 0;
  while (w.nextNode()) {
    if (w.currentNode.parentElement.closest(NOT_TEXT)) continue;
    if (w.currentNode === r.startContainer) return n + r.startOffset;
    n += w.currentNode.length;
  }
  return 0;
}

function openLineEditor(data, i, draft, at = 0, sus = null) {
  const l = data.lines[i];
  if (!draft && lineDirty()) {
    if (lineDraft.id === data.id && lineDraft.before === l.text) return;
    if (!confirm("다른 줄에서 고치던 글이 있어요. 저장하지 않고 이 줄을 고칠까요?")) return;
  }
  transcriptEl.querySelectorAll(".line-editor").forEach(e => { e.previousElementSibling.hidden = false; e.remove(); });
  lineDraft = draft || { id: data.id, before: l.text, beforeTr: l.tr, text: l.text, tr: l.tr, learn: false };
  const d = lineDraft;
  const textEl = transcriptEl.querySelector(`.text[data-i="${i}"]`);
  textEl.hidden = true;
  textEl.insertAdjacentHTML("afterend", `<div class="line-editor">
    <textarea class="le-text" aria-label="이 줄의 글"></textarea>
    ${l.tr != null ? `<label class="le-label">한국어 번역<textarea class="le-tr"></textarea></label>` : ""}
    <label class="le-learn"><input type="checkbox"> 앞으로도 이렇게 고치기 (용어집에 기억)</label><div class="le-pairs"></div>
    <div class="le-btns"><button class="btn btn-primary le-save">저장</button><button class="btn le-cancel">취소</button></div></div>`);
  const ed = textEl.nextElementSibling;
  if (sus) {
    ed.insertAdjacentHTML("afterbegin", `<div class="sus-why"><span>${escapeHtml(sus.why)}${sus.b > sus.a ? `: "${escapeHtml(susText(data, sus))}"` : ""}</span><button class="btn sus-ok">괜찮음</button></div>`);
    ed.querySelector(".sus-ok").addEventListener("click", async () => {
      if (lineDirty() && !confirm("고친 글을 저장하지 않고 닫을까요?")) return;
      close();
      await okSuspect(data, sus);
    });
  }
  const ta = ed.querySelector(".le-text"), tr = ed.querySelector(".le-tr"), box = ed.querySelector(".le-learn input");
  ta.value = d.text;
  if (tr) tr.value = d.tr ?? "";
  box.checked = d.learn;
  // 낱말을 하나만 바꿨으면 그것을, 여럿 바꿨으면 고른 것만 기억한다 (흔한 말까지 같이 기억하지 않게)
  d.picked = d.picked || {};
  const keyOf = pr => pr.join("\u0000");
  const found = () => (box.checked ? changedWords(d.before, ta.value.trim().replace(/\s+/g, " ")) : []);
  const isOn = (pr, all) => d.picked[keyOf(pr)] ?? all.length === 1;
  const pairs = () => { const all = found(); return all.filter(pr => isOn(pr, all)); };
  const sync = () => {
    d.text = ta.value; d.learn = box.checked;
    if (tr) d.tr = tr.value;
    const ps = found(), el = ed.querySelector(".le-pairs");
    el.innerHTML = !box.checked ? "" : ps.length
      ? `${ps.length > 1 ? "기억할 말을 골라 주세요. " : ""}다음 녹음부터 이렇게 바꿔요.` + ps.map((pr, k) =>
        `<label class="le-pair"><input type="checkbox" data-k="${k}"${isOn(pr, ps) ? " checked" : ""}> ${escapeHtml(pr[0])} → <b>${escapeHtml(pr[1])}</b></label>`).join("")
      : "바뀐 낱말이 없거나 너무 길어서 기억할 말이 없어요. 낱말만 바꿨을 때 기억해요.";
    el.querySelectorAll("input").forEach(c => c.addEventListener("change", () => { d.picked[keyOf(ps[c.dataset.k])] = c.checked; }));
  };
  const close = () => { lineDraft = null; textEl.hidden = false; ed.remove(); };
  const save = async () => {
    if (!lineDirty()) { close(); return; }
    const btn = ed.querySelector(".le-save");
    btn.disabled = true;
    const body = { text: ta.value, before: d.before, learn: pairs(), ...(tr ? { tr: tr.value } : {}) };
    try {
      const res = await safeFetchJson(`/api/recordings/${data.id}/lines/${i}/text`,
        { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }, 0);
      lineDraft = null;
      if (viewedId !== data.id) return;
      renderResult(res);
      const fix = (res.learned || []).filter(x => x.mode === "fix"), sug = (res.learned || []).filter(x => x.mode !== "fix");
      setStatus("저장했어요." + (fix.length ? ` 앞으로 ${fix.map(x => `"${x.from}"`).join(", ")}도 고쳐요. 이 녹음의 다른 줄은 ⋯ 메뉴의 '용어집으로 고치기'를 눌러 주세요.` : "")
        + (sug.length ? ` ${sug.map(x => `"${x.from}"`).join(", ")}은(는) 흔한 말이라 바꾸지 않고 제안만 해요.` : "") + "" + staleNote(data));
    } catch (e) { setStatus("저장 실패: " + e.message); btn.disabled = false; }
  };
  const cancel = () => { if (!lineDirty() || confirm("고친 글을 저장하지 않고 닫을까요?")) close(); };
  [ta, tr].filter(Boolean).forEach(t => {
    t.addEventListener("input", () => { autoGrow(t); sync(); });
    t.addEventListener("keydown", e => {
      if (e.isComposing) return;
      if (e.key === "Enter") { e.preventDefault(); if (e.metaKey || e.ctrlKey) save(); }
      else if (e.key === "Escape") { e.stopPropagation(); cancel(); }
    });
  });
  box.addEventListener("change", sync);
  ed.querySelector(".le-save").addEventListener("click", save);
  ed.querySelector(".le-cancel").addEventListener("click", cancel);
  [ta, tr].filter(Boolean).forEach(autoGrow);
  sync();
  if (!draft) { ta.focus({ preventScroll: true }); ta.setSelectionRange(at, sus ? sus.b : at); ed.scrollIntoView({ block: "nearest" }); }
}

async function revertLine(id, i) {
  try {
    renderResult(await safeFetchJson(`/api/recordings/${id}/lines/${i}/text`, { method: "DELETE" }, 0));
    setStatus("처음 글로 되돌렸어요. 용어집에 기억한 말은 그대로예요.");
  } catch (e) { setStatus("되돌리기 실패: " + e.message); }
}

// ---------- 용어집으로 고치기: 다시 받아쓰지 않고 바꿀 곳을 미리 보고 고른 것만 바꾼다 ----------
async function openTermCheck(data) {
  const box = transcriptEl.querySelector(".termcheck");
  setResultView("transcript");
  box.innerHTML = `<div class="tc-panel">바꿀 곳을 찾는 중...</div>`;
  box.scrollIntoView({ block: "start" });
  busyBar(box.firstElementChild, "용어집과 견주는 중");  // 결과로 칸을 바꾸면 막대도 사라진다
  let items;
  try { ({ items } = await safeFetchJson(`/api/recordings/${data.id}/termcheck`)); }
  catch (e) { box.innerHTML = `<div class="tc-panel">찾지 못했어요: ${escapeHtml(e.message)}</div>`; return; }
  if (!box.isConnected) return;
  if (!items.length) {
    box.innerHTML = `<div class="tc-panel">지금 용어집으로 더 바꿀 곳이 없어요. 자주 틀리는 말은 왼쪽 아래 "용어집"에 넣거나, 줄을 고치면서 "앞으로도 이렇게 고치기"를 켜면 여기서 찾아요.</div>`;
    return;
  }
  const groups = new Map();
  items.forEach((it, k) => {
    const key = `${it.from}\u0000${it.to}`;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push({ ...it, k });
  });
  const rows = [...groups.values()].sort((a, b) => !!a[0].suggest - !!b[0].suggest || b.length - a.length).map(g => {
    const { from, to, suggest, near } = g[0], n = g.reduce((x, it) => x + it.n, 0);
    return `<details class="tc-group"><summary><input type="checkbox" class="tc-all"${suggest ? "" : " checked"} aria-label="${escapeHtml(from)} 모두 고르기">
      <span>${escapeHtml(from)} → <b>${escapeHtml(to)}</b> <span class="muted">${n}곳</span>${suggest ? ` <span class="tc-tag">${near ? "비슷한 말" : "흔한 말"} · 확인해 주세요</span>` : ""}</span></summary>
      ${g.map(it => `<label class="tc-item"><input type="checkbox" data-k="${it.k}"${suggest ? "" : " checked"}> <span><span class="muted">${fmtClock(it.start)}</span> …${escapeHtml(it.before)}<mark class="fixed">${escapeHtml(it.from)}</mark>${escapeHtml(it.after)}…${it.n > 1 ? ` <span class="muted">(이 줄에 ${it.n}곳)</span>` : ""}</span></label>`).join("")}</details>`;
  }).join("");
  box.innerHTML = `<div class="tc-panel"><b>바꿀 수 있는 곳이에요. 고른 것만 바꿔요.</b>
    <div class="tc-note">누르면 앞뒤 글이 보여요. 확인이 필요한 것은 꺼 두었어요. 바꾼 뒤에도 노란 표시를 눌러 하나씩 되돌릴 수 있어요.</div>${rows}
    <div class="le-btns"><button class="btn btn-primary tc-apply"></button><button class="btn tc-close">닫기</button></div></div>`;
  const apply = box.querySelector(".tc-apply");
  const sync = () => {
    let n = 0;
    box.querySelectorAll(".tc-group").forEach(g => {
      const cs = [...g.querySelectorAll("input[data-k]")], on = cs.filter(c => c.checked);
      const all = g.querySelector(".tc-all");
      all.checked = on.length === cs.length;
      all.indeterminate = on.length > 0 && on.length < cs.length;
      n += on.reduce((x, c) => x + items[c.dataset.k].n, 0);
    });
    apply.textContent = `고른 ${n}곳 바꾸기`;
    apply.disabled = !n;
  };
  box.querySelectorAll(".tc-all").forEach(a => {
    a.addEventListener("click", e => e.stopPropagation());
    a.addEventListener("change", () => { a.closest(".tc-group").querySelectorAll("input[data-k]").forEach(c => { c.checked = a.checked; }); sync(); });
  });
  box.querySelectorAll("input[data-k]").forEach(c => c.addEventListener("change", sync));
  box.querySelector(".tc-close").addEventListener("click", () => { box.innerHTML = ""; });
  apply.addEventListener("click", async () => {
    apply.disabled = true;
    const picks = [...box.querySelectorAll("input[data-k]:checked")].map(c => items[c.dataset.k]).map(it => [it.line, it.from, it.to]);
    try {
      const res = await safeFetchJson(`/api/recordings/${data.id}/termcheck`,
        { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ picks }) }, 0);
      if (viewedId !== data.id) return;
      renderResult(res);
      setStatus(`${res.changed}곳을 바꿨어요.` + staleNote(res));
    } catch (e) { setStatus("바꾸기 실패: " + e.message); apply.disabled = false; }
  });
  sync();
}

// ---------- 이상한 부분 표시 ----------
// 서버가 찾은 곳(잘 못 알아들은 낱말, 깨진 글자, 용어와 비슷한 말, 말소리만 있고 글자가 없는 곳)을 줄 글 위에 덧칠한다.
// 많으면 심한 것부터 top개만 보이고 나머지는 "더 보기". 누르면 그 자리를 고른 채 고치기 칸이 열린다
const susOn = () => localStorage.getItem("vn.suspect") !== "0";
let susState = null;  // {id, items, limit}
let susOpen = null;   // 목록을 펼쳐 둔 녹음 id
const susText = (data, x) => data.lines[x.line].text.slice(x.a, x.b);

async function loadSuspects(data) {
  const limit = susState && susState.id === data.id ? susState.limit : 0;
  const box = transcriptEl.querySelector(".sus-list");
  const open = susOpen === data.id;
  box.innerHTML = limit || !open ? "" : `<div class="tc-note">이상한 부분을 찾는 중...</div>`;
  if (box.firstElementChild) busyBar(box.firstElementChild, "말소리와 글을 견주는 중");
  let d;
  try { d = await safeFetchJson(`/api/recordings/${data.id}/suspects`, undefined, 0); }
  catch (e) { if (box.isConnected && open) box.innerHTML = `<div class="tc-note">이상한 부분을 찾지 못했어요: ${escapeHtml(e.message)}</div>`; return; }
  if (!box.isConnected || !susOn() || (d.rev && d.rev !== data.lines_rev)) return;  // 그 사이 화면이나 대화가 바뀌었거나 껐다
  susState = { id: data.id, items: d.items, limit: Math.max(limit, d.top) };
  drawSuspects(data);
}

function clearSuspects() {
  transcriptEl.querySelectorAll(".sus-gap").forEach(e => e.remove());
  transcriptEl.querySelectorAll(".sus").forEach(e => { const p = e.parentNode; e.replaceWith(...e.childNodes); p.normalize(); });
  const box = transcriptEl.querySelector(".sus-list");
  if (box) box.innerHTML = "";
}

function drawSuspects(data) {
  clearSuspects();
  const st = susState, box = transcriptEl.querySelector(".sus-list");
  const shown = st.items.slice(0, st.limit), rest = st.items.length - shown.length;
  shown.forEach((x, k) => paintSuspect(data, x, k));
  if (susOpen !== data.id) return;

  const ctx = x => { const t = data.lines[x.line].text;
    return x.b > x.a ? `<b>${escapeHtml(t.slice(x.a, x.b))}</b>` : `…${escapeHtml(t.slice(Math.max(0, x.a - 15), x.a))} <b>⋯</b> ${escapeHtml(t.slice(x.a, x.a + 15))}…`; };
  box.innerHTML = !shown.length ? `<div class="tc-panel">이상해 보이는 부분이 없어요. <button class="link sus-close">닫기</button></div>` : `<div class="tc-panel"><b>이상해 보이는 부분 ${st.items.length}곳${rest > 0 ? ` 중 심한 ${shown.length}곳` : ""}</b>
    <div class="tc-note">틀렸다는 뜻은 아니에요. 누르면 그 자리를 고칠 수 있고, 맞으면 "괜찮음"을 눌러 지워요.</div>
    ${shown.map((x, k) => `<button class="sus-row" data-k="${k}"><span class="muted">${fmtClock(x.start)}</span> ${ctx(x)} <span class="muted">${escapeHtml(x.why)}</span></button>`).join("")}
    ${rest > 0 ? `<button class="btn sus-more">${rest}곳 더 보기</button>` : ""}<div class="le-btns"><button class="btn sus-close">닫기</button></div></div>`;
  box.querySelector(".sus-close").addEventListener("click", () => { susOpen = null; box.innerHTML = ""; });
  box.querySelectorAll(".sus-row").forEach(b => b.addEventListener("click", () => openSuspect(data, shown[b.dataset.k])));
  const more = box.querySelector(".sus-more");
  if (more) more.addEventListener("click", () => { st.limit = st.items.length; drawSuspects(data); });
}

// ⋯ 메뉴: 이상한 부분 보기 / 표시 켜고 끄기
function showSuspects(data) {
  setResultView("transcript");
  susOpen = data.id;
  localStorage.setItem("vn.suspect", "1");
  if (susState && susState.id === data.id) drawSuspects(data); else loadSuspects(data);
  transcriptEl.querySelector(".sus-list").scrollIntoView({ block: "start" });
}
function toggleSuspects(data) {
  const on = !susOn();
  localStorage.setItem("vn.suspect", on ? "1" : "0");
  if (on) loadSuspects(data); else { susOpen = null; clearSuspects(); }
}

function paintSuspect(data, x, k) {
  const el = transcriptEl.querySelector(`.text[data-i="${x.line}"]`);
  if (!el) return;
  const nodes = [];
  const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
  for (let n = 0; w.nextNode();) {
    if (w.currentNode.parentElement.closest(NOT_TEXT)) continue;
    nodes.push([w.currentNode, n]);
    n += w.currentNode.length;
  }
  if (x.a === x.b) {
    const at = nodes.find(([t, n]) => n + t.length >= x.a);
    if (!at) return;
    const g = document.createElement("button");
    g.className = "sus-gap";
    g.dataset.k = k;
    g.title = x.why;
    g.textContent = "⋯ 글자 없음";
    const r = document.createRange();
    r.setStart(at[0], x.a - at[1]);
    r.insertNode(g);
    return;
  }
  for (const [t, n] of nodes) {
    const a = Math.max(x.a - n, 0), b = Math.min(x.b - n, t.length);
    if (a >= b) continue;
    const r = document.createRange(), s = document.createElement("span");
    s.className = "sus";
    s.dataset.k = k;
    s.title = x.why + ". 누르면 고쳐요";
    r.setStart(t, a);
    r.setEnd(t, b);
    r.surroundContents(s);
  }
}

function openSuspect(data, x) {
  openLineEditor(data, x.line, null, x.a, x);
  transcriptEl.querySelector(".line-editor")?.scrollIntoView({ behavior: "smooth", block: "center" });
}

async function okSuspect(data, x) {
  const form = new FormData();
  form.append("key", x.key);
  try {
    await safeFetchJson(`/api/recordings/${data.id}/suspects/ok`, { method: "POST", body: form }, 0);
    if (viewedId !== data.id || !susState || susState.id !== data.id) return;
    susState.items = susState.items.filter(y => y.key !== x.key);
    drawSuspects(data);
  } catch (e) { setStatus("표시를 지우지 못했어요: " + e.message); }
}

function bindLines(data) {
  if (susOn()) loadSuspects(data);
  transcriptEl.querySelectorAll(".text[data-i]").forEach(t => t.addEventListener("click", e => {
    const sus = e.target.closest(".sus, .sus-gap");
    if (sus && !e.target.closest("mark[data-line]") && window.getSelection().isCollapsed) { openSuspect(data, susState.items[sus.dataset.k]); return; }
    if (e.target.closest("mark[data-line]") || !window.getSelection().isCollapsed) return;  // 용어 표시를 누르거나 글을 긁어 복사하는 중
    openLineEditor(data, Number(t.dataset.i), null, clickOffset(t, e));
  }));
  transcriptEl.querySelectorAll(".line-fixed").forEach(b => b.addEventListener("click", e => {
    e.stopPropagation();
    const i = Number(b.dataset.i);
    openMenu(b, [{ head: "처음 글: " + (data.lines[i].orig.length > 300 ? data.lines[i].orig.slice(0, 300) + "…" : data.lines[i].orig) }, { label: "처음 글로 되돌리기", run: () => revertLine(data.id, i) }]);
  }));
  if (lineDraft && lineDraft.id === data.id) {
    const i = data.lines.findIndex(l => l.text === lineDraft.before);
    if (i >= 0) openLineEditor(data, i, lineDraft);
  }
  // 용어 바꾸기 고치기: 바꾼 용어는 되돌리고(앞으로 이 표기는 안 바꿈), 제안은 바꾸거나 그대로 둔다(앞으로 제안 안 함)
  const termfix = async (m, action, done) => {
    const form = new FormData();
    form.append("line", m.dataset.line);
    form.append("src", m.dataset.from);
    form.append("dst", m.dataset.to);
    form.append("action", action);
    try {
      renderResult(await safeFetchJson(`/api/recordings/${data.id}/termfix`, { method: "POST", body: form }, 0));
      setStatus(done + staleNote(data));
    } catch (e) { setStatus("용어 고치기 실패: " + e.message); }
  };
  transcriptEl.querySelectorAll("mark[data-line]").forEach(m => {
    const open = e => {
      e.stopPropagation();
      const { from, to } = m.dataset;
      openMenu(m, m.classList.contains("suggest") ? [
        { head: `"${from}" → ${to}?` },
        { label: `${to}(으)로 바꾸기`, run: () => termfix(m, "apply", `${to}(으)로 바꿨어요.`) },
        { label: `"${from}" 그대로 두기 (다시 제안 안 함)`, run: () => termfix(m, "ignore", `"${from}"은(는) 앞으로 ${to}(으)로 제안하지 않아요.`) },
      ] : [
        { head: `받아쓴 표기 "${from}" → ${to}` },
        { label: `"${from}"(으)로 되돌리기`, run: () => termfix(m, "revert", `되돌렸어요. 앞으로 "${from}"은(는) ${to}(으)로 바꾸지 않아요.`) },
      ]);
    };
    m.addEventListener("click", open);
    m.addEventListener("keydown", e => { if (e.key === "Enter") open(e); });
  });
  bindSpeakerTools(data);
}
transcriptEl.addEventListener("click", pickClick, true);

function glossaryAddedHtml(data) {
  const g = data.glossary_update;
  if (!g || g.status !== "ok" || !(g.added || []).length) return "";
  return `<div class="gl-added">이번 녹음으로 용어집에 추가: ${g.added.map(escapeHtml).join(", ")}</div>`;
}

// 녹음 후 화자 수 선택: 정밀 처리가 찾은 목소리 묶음(data.voices개)을 고른 인원수로 다시 묶는다.
// 처리 중이거나 목소리 묶음 정보가 없는 예전 기록이면 숨긴다.
function renderSpeakerPicker(data) {
  resultSpkEl.style.display = "none";
  if (rec || data.status !== "done" || !data.voices) return;
  const opts = [`<option value="0">자동</option>`];
  for (let n = 1; n <= data.voices; n++) opts.push(`<option value="${n}">${n}명</option>`);
  resultSpkSelect.innerHTML = opts.join("");
  // 녹음 전에 목소리 묶음 수보다 많은 인원을 골랐으면 합칠 것이 없으니 묶음 수로 보여준다
  resultSpkSelect.value = String(Math.min(data.num_speakers || 0, data.voices));
  resultSpkSelect.disabled = false;
  resultSpkSelect.dataset.id = data.id;
  resultSpkSelect.dataset.was = resultSpkSelect.value;
  resultSpkEl.querySelector(".result-spk-hint").textContent =
    `지금 ${data.speakers || 1}명 · 찾은 목소리 ${data.voices}개` + (data.pins ? ` · 직접 정한 ${data.pins}줄과 이름은 다시 나눈 뒤에도 이어 붙여요` : "");
  if (spkOpen === data.id) resultSpkEl.style.display = "";
}
let spkOpen = null;  // ⋯ 메뉴에서 "화자 수 다시 맞추기"를 연 녹음 id
resultSpkEl.querySelector(".result-spk-close").addEventListener("click", () => { spkOpen = null; resultSpkEl.style.display = "none"; });

resultSpkSelect.addEventListener("change", async () => {
  const { id, was } = resultSpkSelect.dataset;
  const form = new FormData();
  form.append("num_speakers", resultSpkSelect.value);
  resultSpkSelect.disabled = true;
  setStatus("화자를 다시 묶는 중...");
  const ended = busyBar(resultSpkEl, "화자를 다시 묶는 중");
  try {
    // 직접 정한 것이 있으면 먼저 바꾸지 않고 세어 보고, 이어 붙일 수 없는 것이 있으면 물어본다
    const d0 = viewedData || {}, t = { pins_lost: 0, names_dropped: [], texts_lost: 0 };
    if (d0.pins || Object.keys(d0.speaker_names || {}).length || (d0.lines || []).some(l => l.orig != null)) {
      form.append("dry", "true");
      Object.assign(t, await safeFetchJson(`/api/recordings/${id}/speakers`, { method: "POST", body: form }, 0));
      form.delete("dry");
    }
    const lost = [t.pins_lost && `직접 정한 화자 ${t.pins_lost}곳은 이어 붙일 수 없어요.`,
      t.names_dropped.length && `이름 ${t.names_dropped.map(n => `'${n}'`).join(", ")}은(는) 붙일 화자가 없어요 (다른 사람과 합쳐지거나 여러 화자로 나뉘어요).`,
      t.texts_lost && `직접 고친 글 ${t.texts_lost}줄은 줄이 다시 나뉘어 처음 글로 돌아가요.`].filter(Boolean);
    if (activeViewId !== id) return;
    if (lost.length && !confirm(`${lost.join("\n")}\n그래도 화자 수를 바꿀까요? 바꾼 뒤 '되돌리기'로 돌아올 수 있어요.`)) {
      resultSpkSelect.value = was;
      resultSpkSelect.disabled = false;
      setStatus("화자 수를 바꾸지 않았어요.");
      return;
    }
    const data = await safeFetchJson(`/api/recordings/${id}/speakers`, { method: "POST", body: form }, 0);
    if (activeViewId !== id) return;
    setStatus(`화자를 다시 묶었어요. 지금 ${data.speakers || 1}명이에요.`);
    renderResult(data);
    loadHistory();
    if (data.status === "summarizing") pollRecording(id);
  } catch (e) {
    setStatus("화자 수 변경 실패: " + e.message);
    resultSpkSelect.disabled = false;
  } finally { ended(); }
});

function renderResult(data) {
  // 다른 기록을 열면 요약부터. 요약을 아직 안 만들었으면 글부터 (글을 다듬고 요약을 만들게)
  const stage = hasSummary(data) || (data.status === "summarizing" && !data.translating) || data.summary_error ? "summary" : "transcript";
  const opened = data.id !== viewedId;
  if (opened || stage !== viewedStage) resultView = stage;
  if (opened || data.lines_rev !== (viewedData || {}).lines_rev) closeTmp();  // 처리 중 다시 그릴 때 열어 둔 메뉴는 그대로 둔다
  taskHost.innerHTML = "";
  if (opened) { stopSound(); stopPick(); spkOpen = susOpen = splitNow = null; }
  else if (!sumToShow() && (hasSummary(data) || data.summary_error)) splitNow = split.mode === "talk" ? { id: data.id, mode: "both" } : null;  // 방금 만든 요약은 펼쳐 보인다
  viewedId = data.id || null;
  viewedStage = stage;
  viewedData = data;
  colsEl.classList.toggle("one", !data.transcript && !hasSummary(data));
  applyResultView(!!data.id && !rec);
  drawNoteCard(data, opened);
  drawStep(data, opened);
  renderSpeakerPicker(data);
  drawPlayer(data, opened);
  if (!data.id && !data.status && page === "notes") showTab("new");  // 보던 녹음을 지웠다
  if (data.transcript) {
    transcriptEl.innerHTML = ((data.lines || []).length ? renderLines(data, data.status !== "done")
      : renderTranscript(data.transcript, data.status === "done" ? data.glossary_fix : null));
    if (data.draft) transcriptEl.insertAdjacentHTML("afterbegin", `<div class="lines-hint">임시 글이에요. 녹음 중에 빠르게 받아쓴 글이라, 텍스트로 만들면 더 정확한 글로 바뀌어요.</div>`);
  } else if (data.status === "recording") {
    transcriptEl.innerHTML = `<div class="empty-hint">녹음 중인 기록이에요.</div>`;
  } else if (data.status === "finishing") {
    transcriptEl.innerHTML = `<div class="empty-hint">녹음을 마무리하는 중이에요.</div>`;
  } else {
    const none = { uploading: "올리는 중이에요.", recorded: "아직 글이 없어요. 위의 '텍스트로 만들기'를 눌러 주세요.", queued: "곧 글을 만들어요.",
                   transcribing: "글을 만드는 중이에요.", done: "받아쓴 말이 없어요.", error: "글이 없어요." };
    transcriptEl.innerHTML = `<div class="empty-hint">${none[data.status] || "아직 녹음된 내용이 없어요."}</div>`;
  }

  // 화면 꺼짐 등으로 소리가 0으로 들어온 구간과, 페이지가 다시 열리는 동안 녹음되지 않은 지점
  const stops = [...(data.muted || []).map(([a, b]) => `${fmtTime(a)}~${fmtTime(b)} 소리 없음(화면 꺼짐 등)`),
                 ...(data.gaps || []).map(g => `${fmtTime(g.at)}에서 끊김${g.lost ? ` (약 ${fmtTime(g.lost)} 녹음 안 됨)` : ""}`)];
  const mutedNote = stops.length ? `<div class="muted-note">녹음이 멈춘 구간: ${stops.join(" · ")}</div>` : "";
  if (mutedNote) transcriptEl.insertAdjacentHTML("afterbegin", mutedNote);
  const langNote = data.tr_failed ? `<div class="summary-src">번역하지 못한 줄 ${data.tr_failed}개 (요약을 만들면 다시 번역해요)</div>` : "";
  prepSummary(data);
  if (data.status === "summarizing") {
    // 앞서 만든 요약은 새로 만드는 동안에도 볼 수 있게 둔다 (고치기만 막는다)
    summaryEl.innerHTML = `<div class="empty-hint">${data.translating ? "번역이 끝나면 요약을 만들 수 있어요." : "요약을 만드는 중이에요." + (hasSummary(data) ? " 아래는 앞서 만든 요약이에요." : "")}</div>`
      + (hasSummary(data) ? summaryHtml(data, true) : "");
  } else if (data.status === "done") {
    const err = data.summary_error && !(data.summary_fail || {}).stopped ? `<p class="error-text">요약을 만들지 못했어요: ${escapeHtml(data.summary_error)}</p>` : "";
    summaryEl.innerHTML = err + langNote + (hasSummary(data) ? summaryHtml(data)
      : (err ? "" : `<div class="empty-hint">아직 요약이 없어요. 글과 화자를 확인한 뒤 '요약 만들기'를 눌러 주세요.</div>`))
      + glossaryFixHtml(data) + glossaryAddedHtml(data);
    mountSumEdit();
    loadGlossary();
  } else if (data.status === "error") {
    summaryEl.innerHTML = hasSummary(data) ? summaryHtml(data, true) : `<div class="empty-hint">요약이 없어요.</div>`;
  } else {
    summaryEl.innerHTML = `<div class="empty-hint">요약은 글을 만든 뒤에 할 수 있어요.</div>`;
  }
  if (data.status === "converting") transcriptEl.innerHTML = `<div class="empty-hint">올린 파일에서 소리를 뽑는 중이에요.</div>`;
  drawLangHint(data);
  if (data.status === "done" && (data.lines || []).length) bindLines(data);
}

// ---------- 다음 단계: 텍스트로 만들기 → (화자·글 정리) → 요약 만들기 ----------
const STEP_BAR = { finishing: "녹음을 마무리하는 중", converting: "소리를 뽑는 중", queued: "차례를 기다리는 중", summarizing: "요약하거나 번역하는 중" };
function drawStep(data, opened) {
  const st = data.status;
  stepBar.hidden = !data.id || !!rec;
  if (opened) stopNow = null;
  if (stopNow === data.id && !PENDING.has(st)) {
    stopNow = null;
    setStatus(`멈췄어요. ${st === "recorded" ? "녹음은 그대로 있어요." : hasSummary(data) ? "앞서 만든 글과 요약은 그대로 있어요." : "글은 그대로 있어요."}`);
  }
  if (stepBar.hidden) return;
  const cli = { claude: "Claude", codex: "Codex" }[st === "summarizing" ? (data.summary_run || {}).backend : (data.summary_fail || {}).by], by = `<span class="step-sub by-engine">${escapeHtml(engineText())}</span>`;
  const run = data.summary_run || {}, fail = data.summary_fail || {}, tries = (st === "summarizing" ? run.tries : fail.tries) || [];
  if (PENDING.has(st)) {
    const failed = tries.map(t => `${t.name}: ${t.why}`).join(" / ");
    const why = st === "finishing" ? "녹음을 마무리하는 중" : st === "converting" ? "올린 파일에서 소리를 뽑는 중" : st === "queued" ? "차례를 기다리는 중 (실시간 받아쓰기 중인 녹음이 있으면 끝난 뒤 시작해요)"
      : st === "summarizing" ? (data.summary_wait ? "실시간 녹음이 끝나면 시작해요 (같은 GPU를 써서 기다려요)"
        : data.translating ? "외국어로 말한 줄을 한국어로 번역하는 중" : (tries.length ? `${escapeHtml(tries.map(t => t.name).join(", "))}가 안 돼서 ${escapeHtml(run.name)}로 만들고 있어요` : cli ? `${cli}로 요약하는 중` : "요약하는 중") + (data.summary_step ? ` (${data.summary_step.join("/")}단계)` : "")) : "";
    const stopping = data.stopping || stopNow === data.id;
    stepBar.innerHTML = `<div class="nx">${stopping ? `${barHtml("멈추는 중")}<div class="progress-text">멈추는 중...</div>` : st === "transcribing" ? `<b>녹음 전체를 들으며 글로 만드는 중이에요.</b>${progressHtml(data)}`
      : st === "summarizing" && data.voice_step ? `<b>등록한 목소리로 화자를 맞추는 중이에요.</b> <span class="step-sub">끝나면 요약을 만들어요. 중지하면 녹음 중에 붙인 화자 그대로 둬요.</span>${progressHtml({ ...data, progress: data.progress || { stage: "voices" } })}`
      : `${barHtml(STEP_BAR[st] || "처리하는 중")}<div class="progress-text">${why}${stepSince(data)}</div>${st === "summarizing" && failed ? `<span class="step-sub">${escapeHtml(failed)}</span>` : ""}`}</div>${st === "converting" || st === "finishing" ? "" : `<button class="btn job-stop"${stopping ? " disabled" : ""}>${stopping ? "멈추는 중..." : "중지"}</button>`}`;
    const sb = stepBar.querySelector(".job-stop");
    if (sb) sb.addEventListener("click", () => stopJob(data));
  } else if (st === "recorded") {
    if (!opened && stepBar.querySelector(".make-text")) return;  // 고르던 값을 그대로 둔다
    const cur = (data.stt_langs || ["ko"]).join(",");
    const spk = [["0", "자동"], ...Array.from({ length: 10 }, (_, i) => [String(i + 1), `${i + 1}명`])];
    stepBar.innerHTML = `<div class="nx">${data.interrupted ? "녹음 중에 서버가 다시 시작돼서 여기까지만 저장됐어요. " : "녹음이 저장됐어요. "}이제 텍스트로 만들 수 있어요.
        <span class="step-sub">제목과 메모를 적어 두면 더 정확해요.</span></div>
      <button class="btn btn-primary make-text">텍스트로 만들기</button>
      <details><summary>만들기 설정 · <span class="mt-now"></span></summary><div class="step-row"><label>회의 언어 <select class="mt-langs">${STT_LANG_OPTS.map(([v, t]) => `<option value="${v}"${v === cur ? " selected" : ""}>${t}</option>`).join("")}</select></label>
        <label>화자 수 <select class="mt-spk">${spk.map(([v, t]) => `<option value="${v}"${v === String(data.num_speakers || 0) ? " selected" : ""}>${t}</option>`).join("")}</select></label></div></details>`;
    const sels = [...stepBar.querySelectorAll("select")];
    const now = () => { stepBar.querySelector(".mt-now").textContent = `${sels[0].selectedOptions[0].text}, 화자 수 ${sels[1].selectedOptions[0].text}`; };
    sels.forEach(x => x.addEventListener("change", now));
    now();
    stepBar.insertAdjacentHTML("beforeend", `<div class="worker-off" hidden></div>`);
    drawWorkerOff();
    stepBar.querySelector(".make-text").addEventListener("click", e => makeText(data.id, e.target));
  } else if (st === "error") {
    stepBar.innerHTML = `<div class="nx"><span class="error-text">처리하지 못했어요: ${escapeHtml(data.error || "알 수 없는 오류")}</span></div><button class="btn btn-primary retry-go">다시 시도</button>`;
    stepBar.querySelector(".retry-go").addEventListener("click", () => retryRecording(data.id));
  } else if (st === "done" && data.summary_error && (cli || tries.length > 1) && !fail.stopped) {
    // 순위의 것이 모두 안 됐다. 순위에 없는 곳으로는 몰래 보내지 않는다. 순위에 Ollama가 없었으면 이 맥의 모델로 할지 여기서 고른다
    const local = canLocal && fail.what !== "brief" && !tries.some(t => t.backend === "ollama");
    stepBar.innerHTML = `<div class="nx">${escapeHtml(tries.length ? tries.map(t => t.name).join(", ") : cli)}로 요약하지 못했어요. 회의 글${hasSummary(data) ? "과 앞서 만든 요약" : ""}은 그대로 있어요. ${by}</div><button class="btn${local ? "" : " btn-primary"} sum-again">다시 만들기</button>${local ? `<button class="btn btn-primary sum-local">이 맥의 모델로 만들기</button>` : ""}`;
    stepBar.querySelector(".sum-again").addEventListener("click", () => askSummary(data, fail.what));
    if (local) stepBar.querySelector(".sum-local").addEventListener("click", () => askSummary(data, fail.what, true));
  } else if (st === "done" && data.text_check && data.transcript && !data.summary_error) {
    // 말소리에 비해 받아쓴 글이 너무 적거나 조각나 있어서 자동 요약을 멈췄다 (server/quality.py). Whisper는 여기서 눌러야만 돈다
    const redo = !data.audio_deleted, head = data.text_check.head;  // head: 글 없이 녹음만 한 앞부분(초)
    stepBar.innerHTML = `<div class="nx"><b class="text-bad">${head ? `처음 ${fmtTime(head)}은 녹음만 해서 글이 없어요.` : "받아쓴 글이 정확하지 않은 것 같아요."}</b> 그래서 요약을 만들지 않았어요.
        <span class="step-sub">${redo ? "녹음 전체를 다시 들어서 글을 새로 만들 수 있어요. 끝나면 요약까지 이어서 해요." : "녹음 파일을 지워서 글을 새로 만들 수는 없어요."}</span> ${by}</div>
      ${redo ? `<button class="btn btn-primary text-redo">정확하게 다시 만들기</button>` : ""}<button class="btn make-sum">그대로 요약</button>`;
    if (redo) stepBar.querySelector(".text-redo").addEventListener("click", () => { if (!taskHost.querySelector(".reproc-panel")) toggleReprocPanel(data); });
  } else if (st === "done" && data.transcript && !hasSummary(data)) {
    stepBar.innerHTML = `<div class="nx">화자 이름을 확인한 뒤 요약을 만드세요. ${by}</div><button class="btn btn-primary make-sum">요약 만들기</button>`;
  } else if (st === "done" && data.summary_stale) {
    stepBar.innerHTML = `<div class="nx">${data.removed ? "지운 내용이 요약에 남아 있을 수 있어요. 다시 만들까요?" : `대화가 바뀌었어요. <span class="step-sub">지금 요약은 바뀌기 전 대화로 만든 거예요.</span>`} ${by}</div><button class="btn btn-primary make-sum">요약 다시 만들기</button>`;
  } else stepBar.hidden = true;
  const mb = stepBar.querySelector(".make-sum");
  if (mb) mb.addEventListener("click", () => askSummary(data));
}

// 글 만들기나 요약을 멈춘다. 정말 멈추면(status가 돌아오면) drawStep이 "멈췄어요"라고 알린다
let stopNow = null;  // 멈추라고 한 녹음
async function stopJob(data) {
  stopNow = data.id;
  drawStep(data, false);
  try {
    await safeFetchJson(`/api/recordings/${data.id}/stop`, { method: "POST" }, 0);
  } catch (e) {  // 그 사이 끝났거나 서버에 닿지 않았다
    if (stopNow === data.id) stopNow = null;
    setStatus(e.message);
    if (viewedId === data.id) drawStep(viewedData, false);
  }
}

async function makeText(id, btn) {
  const langs = stepBar.querySelector(".mt-langs").value, num_speakers = stepBar.querySelector(".mt-spk").value;
  btn.disabled = true;
  await sentNotes();
  try {
    await postForm(`/api/recordings/${id}/transcribe`, { langs, num_speakers });
    loadHistory();
    if (viewedId === id) pollRecording(id);
  } catch (e) {
    setStatus("텍스트로 만들기 실패: " + e.message);
    btn.disabled = false;
  }
}
// 방금 적은 제목·내용까지 서버에 닿은 뒤에 만들기를 시작한다 (안 닿으면 2초쯤 기다리고 그냥 진행)
async function sentNotes() {
  flushNotes();
  for (let i = 0; i < 20 && Object.keys(readStore("vn.notes", {})).length; i++) await new Promise(r => setTimeout(r, 100));
}

window.addEventListener("beforeunload", e => { if (lineDirty() || summaryDirty()) e.preventDefault(); });

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);  // https나 localhost에서만 있다
    return true;
  } catch {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.readOnly = true;
    ta.style.cssText = "position:fixed;top:0;left:0;opacity:0";
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try { ok = document.execCommand("copy"); } catch { /* 아래에서 실패로 알린다 */ }
    ta.remove();
    return ok;
  }
}

// ⋯ 메뉴의 "텍스트 다시 만들기"를 누르면 어떤 언어로 받아쓸지 고르는 칸을 펼친다 (지난번에 고른 언어가 먼저 골라져 있다)
function toggleReprocPanel(data, preset) {
  const old = taskHost.querySelector(".reproc-panel");
  if (old) { old.remove(); if (!preset) return; }
  const cur = preset || (data.stt_langs || ["ko"]).join(",");
  const edited = (data.lines || []).filter(l => l.orig != null).length, pins = data.pins || 0;
  const named = Object.keys(data.speaker_names || {}).length;
  const fixed = Object.keys(SUM_NAMES).filter(k => ((data.summaries || {})[k] || {}).edited).map(k => SUM_NAMES[k]).join("과 ");  // 직접 고친 요약
  taskHost.insertAdjacentHTML("beforeend", `<div class="reproc-panel">
    <b>정확하게 다시 만들기: 저장된 녹음을 Whisper로 처음부터 다시 받아쓰고 화자를 나눠요</b>
    <div class="reproc-hint">녹음 길이만큼 오래 걸리고 노트북이 뜨거워질 수 있어요. 녹음 중에는 할 수 없어요.</div>
    <label>말한 언어 <select class="reproc-langs">${STT_LANG_OPTS.map(([v, t]) => `<option value="${v}"${v === cur ? " selected" : ""}>${t}</option>`).join("")}</select></label>
    <div class="reproc-lang-note"></div>
    ${edited ? `<div class="reproc-warn">직접 고친 줄 ${edited}개의 고친 내용이 사라져요.</div>` : ""}
    ${data.removed ? `<div class="reproc-warn">지운 대화 ${data.removed}개가 되살아나요.</div>` : ""}
    ${pins || named ? `<div class="reproc-hint">${[named && `이름 ${named}개`, pins && `직접 정한 화자 ${pins}줄`].filter(Boolean).join("와 ")}은 시각을 맞춰 새 글에 다시 붙여요. 맞는 자리가 없는 곳은 끝난 뒤 몇 곳인지 알려 줘요.</div>` : ""}
    <div class="reproc-hint">지금 용어집과 위에 적은 제목·메모로 다시 해요. ${engineNow ? `끝나면 새 글로 요약까지 이어서 만들어요 (${escapeHtml(engineText())}).` : ""} 지금 결과는 하나 보관해서 되돌릴 수 있어요.</div>
    ${fixed && engineNow ? `<div class="reproc-warn">직접 고친 ${fixed}이 있어요. 새 글로 요약도 다시 만들까요?
      <label><input type="checkbox" class="reproc-over"> 새 요약으로 바꾸기 (고친 요약은 하나 보관해요)</label> 고르지 않으면 글만 다시 만들고 요약은 그대로 둬요.</div>` : ""}
    <div class="reproc-row"><button class="btn btn-primary reproc-go">다시 만들기 시작</button><button class="btn reproc-cancel">취소</button></div></div>`);
  const panel = taskHost.querySelector(".reproc-panel");
  const sel = panel.querySelector(".reproc-langs");
  const note = () => { panel.querySelector(".reproc-lang-note").textContent = sel.value === "ko" ? ""
    : "다른 언어로 말한 부분은 그 언어로 받아쓰고 한국어 번역을 붙여요. 한국어만 쓴 회의라면 '한국어'가 더 빠르고 정확해요."; };
  sel.addEventListener("change", note);
  note();
  panel.querySelector(".reproc-cancel").addEventListener("click", () => panel.remove());
  const go = panel.querySelector(".reproc-go"), start = () => { if (rec) { setStatus("녹음이 끝난 뒤에 할 수 있어요."); return; } panel.querySelectorAll(".reproc-row button").forEach(b => { b.disabled = true; }); const over = panel.querySelector(".reproc-over"); reprocessRecording(data.id, sel.value, !over || over.checked, !!over); };
  go.addEventListener("click", () => {
    if (!hasSound() || !fewVoices() || panel.querySelector(".reproc-voice")) { start(); return; }
    // 등록한 목소리가 없으면 화자는 지금과 비슷하게 나온다: 시작하기 전에 한 번 묻는다
    go.textContent = "그대로 다시 만들기";
    panel.querySelector(".reproc-row").insertAdjacentHTML("beforebegin", `<div class="reproc-warn reproc-voice">화자는 지금과 비슷하게 나뉘어요. 먼저 목소리를 등록할까요? <button class="btn btn-primary">목소리 등록하기</button></div>`);
    panel.querySelector(".reproc-voice button").addEventListener("click", () => { panel.remove(); openEnroll(data.id, voiceTitle(data)); });
    panel.scrollIntoView({ block: "nearest" });
  });
  panel.scrollIntoView({ block: "nearest" });
}

// 한국어로만 받아쓴 녹음에서 외국어가 이어서 들리면 텍스트를 다시 만들지 묻는다. 서버가 결과를 보여 준 뒤에 확인하므로(lang_check),
// 끝날 때까지 가끔 물어보고 제안만 덧붙인다 (화면 전체를 다시 그리지 않아 고치던 글이 그대로다)
let langCheckTimer = null;
function drawLangHint(data) {
  clearTimeout(langCheckTimer);
  if (hintHost.dataset.id !== data.id || data.status !== "done" || !data.lang_hint) hintHost.innerHTML = "";
  hintHost.dataset.id = data.id || "";
  if (data.status !== "done" || !data.id) return;
  if (data.lang_check === "running") {
    langCheckTimer = setTimeout(async () => {
      if (viewedId !== data.id || rec) return;
      let d = data;
      try { d = await safeFetchJson(`/api/recordings/${data.id}`, undefined, 0); } catch { /* 다음에 다시 묻는다 */ }
      if (viewedId !== data.id || rec || d.status !== "done") return;
      Object.assign(data, { lang_check: d.lang_check, lang_hint: d.lang_hint });  // 요약 고치기를 닫으면 이 data로 다시 그린다
      drawLangHint(data);
    }, 5000);
    return;
  }
  const h = data.lang_hint;
  if (!h || data.audio_deleted || !(h.langs || []).length || hintHost.innerHTML) return;
  const names = h.langs.map(l => LANG_NAME[l] || l).join("와 ");
  const at = (h.at || []).slice(0, 3).map(([a]) => fmtClock(a)).join(", ");
  hintHost.insertAdjacentHTML("afterbegin", `<div class="lang-hint"><b>${names}가 들려요.</b> 이 녹음은 한국어로만 받아썼어요${at ? ` (들린 곳: ${at}${h.at.length > 3 ? " 등" : ""})` : ""}.
    언어를 바꿔 텍스트를 다시 만들까요?<div class="le-btns"><button class="btn btn-primary lh-go">언어를 바꿔 다시 만들기</button><button class="btn lh-close">닫기</button></div></div>`);
  const box = hintHost.querySelector(".lang-hint");
  box.querySelector(".lh-go").addEventListener("click", () => toggleReprocPanel(data, h.langs.includes("en") ? "ko,ja,en" : "ko,ja"));
  box.querySelector(".lh-close").addEventListener("click", async () => {
    box.remove();
    delete data.lang_hint;
    try { await safeFetchJson(`/api/recordings/${data.id}/lang-hint`, { method: "DELETE" }, 1); } catch (e) { setStatus("닫은 것을 저장하지 못했어요: " + e.message); }
  });
}

// summary: 다 만든 뒤 새 글로 요약까지. over: 직접 고친 요약을 바꿔도 된다고 골랐다
async function reprocessRecording(id, langs, summary = true, over = false) {
  await sentNotes();
  try {
    const body = new FormData();
    body.append("langs", langs);
    if (summary && engineNow) {
      body.append("by", (engineNow.order || [engineNow]).map(e => e.backend).join(","));
      body.append("over", over);
      body.append("tz", new Date().getTimezoneOffset());
    }
    await safeFetchJson(`/api/recordings/${id}/reprocess`, { method: "POST", body }, 0);
    setStatus("차례 기다리는 중");
    loadHistory();
    pollRecording(id);
  } catch (e) {
    setStatus("정확하게 다시 만들기 실패: " + e.message);
    taskHost.querySelectorAll(".reproc-row button").forEach(b => { b.disabled = false; });
  }
}

async function restoreRecording(id) {
  if (!confirm("텍스트를 다시 만들기 전 결과로 되돌릴까요?")) return;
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
let historyTimer = null;

// ---------------------------------------------------------------------------
// 왼쪽 회의 목록: 이름 바꾸기·묶음(사용자 목록)으로 옮기기·휴지통(⋯ 메뉴), 묶음 고르기는 묶음이 있을 때만 위에 보인다.
// 데스크톱은 회의를 끌면 왼쪽 아래에 뜨는 묶음이나 휴지통에 놓기, 마우스를 올리면 짧은 요약(brief) 툴팁
// ---------------------------------------------------------------------------
const BUSY = new Set(["recording", ...PENDING]);
let allItems = [];
let userLists = [];
let listFilter = localStorage.getItem("vn.list") || "all";  // all | 목록 id
let trashOpen = false;
const listRowsEl = document.querySelector(".list-rows");
const listHead = document.querySelector(".list-head");
const listSelect = document.querySelector(".list-select");
const trashBtn = document.querySelector(".trash-btn");
const sidebarEl = document.querySelector(".sidebar");
const hamBtn = document.querySelector(".ham");
const narrow = matchMedia("(max-width: 860px)");
// 폰의 메뉴 서랍. 닫혀 있으면 display: none이라 초점이 가지 않고, 열려 있으면 뒤 화면에 가지 않는다
function setDrawer(open) {
  open = open && narrow.matches;
  if (open === sidebarEl.classList.contains("open")) return;
  const inside = sidebarEl.contains(document.activeElement);
  sidebarEl.classList.toggle("open", open);
  document.querySelector(".main").inert = open;
  hamBtn.setAttribute("aria-expanded", String(open));
  if (open) newBtn.focus({ preventScroll: true });
  else if (inside) hamBtn.focus({ preventScroll: true });
}
const trashEl = document.querySelector(".trash");
const trashListEl = document.querySelector(".trash-list");
const popMenu = document.querySelector(".pop-menu");
const briefTip = document.querySelector(".brief-tip");

function postForm(url, fields, method = "POST") {
  const form = new FormData();
  Object.entries(fields || {}).forEach(([k, v]) => form.append(k, v));
  return safeFetchJson(url, { method, body: form }, 0);
}

// ⋯ 메뉴: items = [{label, run, danger, disabled}] | "-" | {head}. 같은 메뉴를 폰에서도 쓴다
function openMenu(anchor, items) {
  popMenu.innerHTML = items.map((it, i) => it === "-" ? "<hr>" : it.head ? `<div class="pm-head">${escapeHtml(it.head)}</div>`
    : `<button data-i="${i}" class="${it.danger ? "danger" : ""}"${it.disabled ? " disabled" : ""}>${escapeHtml(it.label)}</button>`).join("");
  popMenu.hidden = false;
  const r = anchor.getBoundingClientRect();
  const w = popMenu.offsetWidth, h = popMenu.offsetHeight;
  popMenu.style.left = Math.max(8, Math.min(r.right - w, window.innerWidth - w - 8)) + "px";
  popMenu.style.top = (r.bottom + h + 8 > window.innerHeight ? Math.max(8, r.top - h - 4) : r.bottom + 4) + "px";
  popMenu.querySelectorAll("button[data-i]").forEach(b => b.addEventListener("click", e => {
    e.stopPropagation();
    const it = items[Number(b.dataset.i)];
    if (it.keep) { it.run(); return; }  // 하위 메뉴로 바꾸는 항목
    closeMenu();
    it.run();
  }));
}
function closeMenu() { popMenu.hidden = true; }
document.addEventListener("click", e => { if (!popMenu.hidden && !popMenu.contains(e.target)) closeMenu(); });
document.addEventListener("keydown", e => { if (e.key === "Escape") closeMenu(); });
// 화자 이름을 넣는 작은 창. 안의 칸에 적는 동안은 그대로 있고 바깥을 누르면 닫힌다
const popEl = document.querySelector(".pop");
function openPop(anchor, html) {
  closeMenu();
  popEl.innerHTML = html;
  popEl.hidden = false;
  placePop(anchor);
}
function placePop(anchor) {
  const r = anchor.getBoundingClientRect();
  popEl.style.left = Math.max(8, Math.min(r.left, window.innerWidth - popEl.offsetWidth - 8)) + "px";
  popEl.style.top = Math.max(8, Math.min(r.bottom + 6, window.innerHeight - popEl.offsetHeight - 8)) + "px";
}
function closePop() { popEl.hidden = true; }
function closeTmp() { closeMenu(); closePop(); }
document.addEventListener("pointerdown", e => { if (!popEl.hidden && !popEl.contains(e.target) && !e.target.closest(".chip")) closePop(); });
document.addEventListener("keydown", e => { if (e.key === "Escape" && !e.isComposing) closePop(); });
window.addEventListener("resize", closeMenu);
document.addEventListener("scroll", e => { if (e.target !== popMenu) closeMenu(); }, { capture: true, passive: true });

async function act(promise, done) {
  try { await promise; if (done) setStatus(done); } catch (e) { setStatus(e.message); }
  loadHistory();
}

function itemMenu(anchor, i) {
  if (i.deleted_at) {
    openMenu(anchor, [
      { label: "되살리기", run: () => act(safeFetchJson(`/api/recordings/${i.id}/untrash`, { method: "POST" }, 0), "되살렸어요") },
      "-",
      { label: "완전히 지우기", danger: true, run: () => {
        if (!confirm(`"${itemName(i)}"을(를) 완전히 지울까요? 녹음 파일과 받아쓴 글, 요약이 모두 지워지고 되돌릴 수 없어요.`)) return;
        if (viewedId === i.id) renderResult({});
        act(safeFetchJson(`/api/recordings/${i.id}`, { method: "DELETE" }, 0), "완전히 지웠어요");
      } },
    ]);
    return;
  }
  openMenu(anchor, [
    { label: "이름 바꾸기…", run: () => {
      const name = prompt("회의 제목 (비우면 날짜로 보여요)", i.title || "");
      if (name === null) return;
      act(postForm(`/api/recordings/${i.id}/title`, { title: name.trim() }), name.trim() ? "제목을 바꿨어요" : "제목을 지웠어요");
    } },
    ...recItems(anchor, i),
  ]);
}

// 목록의 ⋯와 회의 화면의 ⋯가 같이 쓰는 항목: 묶음으로 옮기기, 휴지통으로
function recItems(anchor, i) {
  const busy = BUSY.has(i.status);
  const moveTo = () => openMenu(anchor, [
    { head: "묶음으로 옮기기" },
    ...userLists.map(l => ({ label: (i.list_id === l.id ? "✓ " : "") + l.name,
                             run: () => act(postForm(`/api/recordings/${i.id}/list`, { list_id: l.id }), `'${l.name}'(으)로 옮겼어요`) })),
    ...(userLists.length ? [{ label: (i.list_id ? "" : "✓ ") + "묶음 없음", run: () => act(postForm(`/api/recordings/${i.id}/list`, { list_id: "" }), "묶음에서 뺐어요") }, "-"] : []),
    { label: "새 묶음 만들어 옮기기…", run: async () => {
      const l = await createList();
      if (l) act(postForm(`/api/recordings/${i.id}/list`, { list_id: l.id }), `'${l.name}'(으)로 옮겼어요`);
    } },
  ]);
  return [
    { label: "묶음으로 옮기기 ›", keep: true, run: moveTo },
    "-",
    ...(canListen && !i.audio_deleted ? [{ label: "음성 파일만 삭제" + (busy ? " (처리 중이라 못 해요)" : i.status !== "done" ? " (텍스트를 만든 뒤에)" : ""),
      danger: true, disabled: i.status !== "done", run: () => deleteAudio(i) }] : []),
    { label: busy ? "휴지통으로 (처리 중이라 못 해요)" : "휴지통으로", danger: true, disabled: busy, run: () => {
      if (viewedId === i.id && !dropSumEdit()) return;
      if (viewedId === i.id) renderResult({});
      act(safeFetchJson(`/api/recordings/${i.id}/trash`, { method: "POST" }, 0), "휴지통으로 옮겼어요. 휴지통에서 되살릴 수 있어요");
    } },
  ];
}

// 소리만 지운다: 글과 요약은 남는다. 되살릴 수 없어 줄어드는 용량과 함께 먼저 묻는다 (서버도 이 노트북에서만 받는다)
async function deleteAudio(i) {
  const url = `/api/recordings/${i.id}/audio`;
  try {
    const { bytes } = await safeFetchJson(url + "?dry=true", { method: "DELETE" }, 0);
    if (!confirm(`"${itemName(i)}"의 음성 파일만 지울까요? (${fmtSize(bytes)})\n\n되살릴 수 없고, 다시 듣기와 텍스트 다시 만들기를 못 하게 돼요. 텍스트와 요약은 남아요.`)) return;
    if (viewedId === i.id) stopSound();
    const res = await safeFetchJson(url, { method: "DELETE" }, 0);
    setStatus(`음성 파일을 지웠어요. ${fmtSize(res.bytes)}가 비었어요.`);
    if (viewedId === i.id) {
      const d = await safeFetchJson(`/api/recordings/${i.id}`);
      if (viewedId === i.id) { closeTmp(); renderResult(d); }
    }
  } catch (e) { setStatus("음성 파일을 지우지 못했어요: " + e.message); }
  loadHistory();
}

// 회의 화면의 ⋯: 자주 쓰지 않는 것을 모아 둔다
function noteMenu(anchor) {
  const d = viewedData, item = allItems.find(x => x.id === viewedId);
  if (!d || !item) return;
  if (item.deleted_at) { itemMenu(anchor, item); return; }
  const done = d.status === "done", lines = done && (d.lines || []).length, text = done && d.transcript, s = hasSummary(d);
  const back = () => noteMenu(anchor);
  const file = fmt => {
    const a = document.createElement("a");
    a.href = `/api/recordings/${d.id}/export?fmt=${fmt}&tz=${new Date().getTimezoneOffset()}`;
    a.download = "";
    a.click();
  };
  const sum = done && s ? summaryUndoItems(d) : [];
  const n = susState && susState.id === d.id ? ` (${susState.items.length})` : "";
  const groups = [
    lines ? [{ label: "용어집으로 고치기", run: () => openTermCheck(d) }, { label: `이상한 부분 보기${n}`, run: () => showSuspects(d) },
      { label: `이상한 부분 표시 ${susOn() ? "끄기" : "켜기"}`, run: () => toggleSuspects(d) },
      { label: "여러 줄 골라 화자 바꾸기", run: () => { setResultView("transcript"); startPick(d); } }] : [],
    [...(lines && hasSound() && d.mode !== "translate" ? [{ label: "등록한 목소리로 다시 맞추기", run: () => openMatch(d.id, voiceTitle(d)) }, { label: "이 회의에서 목소리 등록하기", run: () => openEnroll(d.id, voiceTitle(d)) }] : []),
      ...(done && d.voices ? [{ label: "화자 수 다시 맞추기", run: () => { spkOpen = d.id; renderSpeakerPicker(d); } }] : [])],
    [...((done || d.status === "error") && d.mode !== "translate" && !d.audio_deleted ? [{ label: "정확하게 다시 만들기 (Whisper + 화자 나누기)", run: () => rec ? setStatus("녹음이 끝난 뒤에 할 수 있어요.") : toggleReprocPanel(d) }] : []),
      ...(done && d.prev ? [{ label: "다시 만들기 전 텍스트로 되돌리기", run: () => restoreRecording(d.id) }] : []),
      ...(text && s ? [{ label: `요약 다시 만들기${engineNow ? ` (${orderText(engineNow.order || [engineNow])})` : ""}`, run: () => askSummary(d) }] : []),
      ...(sum.length ? [{ label: "요약 되돌리기 ›", keep: true, run: () => openMenu(anchor, [{ label: "‹ 뒤로", keep: true, run: back }, { head: SUM_NAMES[sumTab.kind] }, ...sum]) }] : [])],
    [...(text ? [{ label: "파일로 내보내기 ›", keep: true, run: () => openMenu(anchor, [{ label: "‹ 뒤로", keep: true, run: back },
        { label: "마크다운 (.md)", run: () => file("md") }, { label: "글 (.txt)", run: () => file("txt") }]) }] : []),
      ...recItems(anchor, item).filter(x => x !== "-")],
  ];
  if (groups[0].length) groups[0].push(...groups.splice(1, 1)[0]);
  openMenu(anchor, groups.filter(g => g.length).flatMap((g, k) => (k ? ["-", ...g] : g)));
}
document.querySelector(".head-more").addEventListener("click", e => { e.stopPropagation(); noteMenu(e.currentTarget); });

async function createList() {
  const name = prompt("새 묶음 이름 (예: 주간 회의, 강의)");
  if (!name || !name.trim()) return null;
  try {
    userLists = await postForm("/api/lists", { name: name.trim() });
    return userLists.find(l => l.name === name.trim().replace(/\s+/g, " ")) || null;
  } catch (e) { setStatus(e.message); return null; }
}

function setListFilter(f) {
  listFilter = f;
  localStorage.setItem("vn.list", f);
  drawHistory();
}

const itemName = i => i.title || dayStamp(i.created_at, true);

function filtered() {
  const live = allItems.filter(i => !i.deleted_at);
  return listFilter === "all" ? live : live.filter(i => i.list_id === listFilter);
}

function drawLists() {
  const live = allItems.filter(i => !i.deleted_at), gone = allItems.length - live.length;
  const rows = [{ id: "all", name: "전체 회의", n: live.length }, ...userLists.map(l => ({ ...l, n: live.filter(i => i.list_id === l.id).length }))];
  listHead.querySelector("b").hidden = !!userLists.length;  // 묶음이 있으면 고르는 칸이 제목 자리에 온다
  listSelect.hidden = listHead.querySelector(".list-more").hidden = !userLists.length;
  listSelect.innerHTML = rows.map(r => `<option value="${r.id}"${listFilter === r.id ? " selected" : ""}>${escapeHtml(r.name)} (${r.n})</option>`).join("");
  trashBtn.querySelector(".trash-name").textContent = gone ? `휴지통 (${gone})` : "휴지통";
  trashAllBtn.hidden = !gone;
  listRowsEl.innerHTML = userLists.map(l => `<div class="list-row" data-list="${l.id}">${escapeHtml(l.name)}</div>`).join("");
  listRowsEl.querySelectorAll(".list-row").forEach(dropTarget);
}
// 회의를 끌어다 놓는 자리: 묶음이면 옮기고, 휴지통이면 휴지통으로
function dropTarget(el) {
  const list = el.dataset.list;
  el.addEventListener("dragover", e => { if (e.dataTransfer.types.includes("text/vn-id")) { e.preventDefault(); el.classList.add("drop"); } });
  el.addEventListener("dragleave", () => el.classList.remove("drop"));
  el.addEventListener("drop", e => {
    e.preventDefault();
    el.classList.remove("drop");
    listRowsEl.hidden = true;
    const i = allItems.find(x => x.id === e.dataTransfer.getData("text/vn-id"));
    if (!i) return;
    if (!list) {
      if (BUSY.has(i.status)) { setStatus("녹음하거나 처리하는 중이라 지울 수 없어요"); return; }
      if (i.deleted_at || (viewedId === i.id && !dropSumEdit())) return;
      if (viewedId === i.id) renderResult({});
      act(safeFetchJson(`/api/recordings/${i.id}/trash`, { method: "POST" }, 0), "휴지통으로 옮겼어요");
    } else {
      const l = userLists.find(x => x.id === list);
      act(Promise.all([i.deleted_at ? safeFetchJson(`/api/recordings/${i.id}/untrash`, { method: "POST" }, 0) : null,
                       postForm(`/api/recordings/${i.id}/list`, { list_id: list })]), `'${l ? l.name : ""}'(으)로 옮겼어요`);
    }
  });
}
dropTarget(trashBtn);
// 휴지통 비우기: 물어볼 때 보이던 것만 하나씩 지운다 (서버가 휴지통에 있는 것만 받는다). 못 지운 것은 남는다
const trashAllBtn = document.querySelector(".trash-all");
trashAllBtn.addEventListener("click", async () => {
  const gone = allItems.filter(i => i.deleted_at);
  if (!gone.length || !confirm(`휴지통의 녹음 ${gone.length}개를 완전히 지울까요? 녹음 파일과 받아쓴 글, 요약이 모두 지워지고 되돌릴 수 없어요.`)) return;
  trashAllBtn.disabled = true;
  let left = 0;
  for (const [n, i] of gone.entries()) {
    trashAllBtn.textContent = `${n + 1}/${gone.length} 지우는 중`;
    try {
      await safeFetchJson(`/api/recordings/${i.id}`, { method: "DELETE" }, 0);
    } catch (e) {
      if (e.status !== 404) { left++; continue; }  // 이미 없는 것은 지워진 것으로 본다
    }
    if (viewedId === i.id) renderResult({});
  }
  trashAllBtn.disabled = false;
  trashAllBtn.textContent = "모두 지우기";
  setStatus(left ? `${gone.length - left}개를 지웠고 ${left}개는 못 지웠어요` : `${gone.length}개를 완전히 지웠어요`);
  loadHistory();
});
// 휴지통은 회의 목록을 그대로 둔 채 왼쪽 맨 아래에서 위로 펼쳐진다
trashBtn.addEventListener("click", () => {
  trashOpen = !trashOpen;
  trashEl.classList.toggle("open", trashOpen);
  trashEl.querySelector(".trash-body").inert = !trashOpen;
  trashBtn.setAttribute("aria-expanded", String(trashOpen));
  trashBtn.querySelector(".trash-x").hidden = !trashOpen;
});

// ---------- 글자 크기 (설정 화면은 settings.js. 이 브라우저에 기억한다. index.html 머리의 짧은 스크립트가 처음 그리기 전에 입힌다) ----------
const FONT = { min: 13, max: 18, base: 15 };
const fontSize = () => parseFloat(document.documentElement.style.fontSize) || FONT.base;
function setFontSize(n) {
  n = Math.max(FONT.min, Math.min(FONT.max, n));
  document.documentElement.style.fontSize = n + "px";
  if (n === FONT.base) localStorage.removeItem("vn.fontsize"); else localStorage.setItem("vn.fontsize", n);
  document.querySelectorAll(".line-editor textarea, .big-title, .note-card .nf-note").forEach(autoGrow);
}
const setBtn = document.querySelector(".set-btn");
let engineNow = null;  // 요약을 무엇으로 만드나 {backend, name, label, company, remote, order: 순위 전체} (settings.js가 채운다)
listSelect.addEventListener("change", () => setListFilter(listSelect.value));
document.querySelector(".list-more").addEventListener("click", e => {
  e.stopPropagation();
  const l = userLists.find(x => x.id === listFilter);
  openMenu(e.currentTarget, [
    { label: "새 묶음 만들기…", run: async () => { const n = await createList(); if (n) { await loadHistory(); setListFilter(n.id); } } },
    ...(l ? ["-", { head: l.name },
             { label: "이 묶음 이름 바꾸기…", run: () => { const name = prompt("묶음 이름", l.name); if (name && name.trim()) act(postForm(`/api/lists/${l.id}`, { name: name.trim() }), "묶음 이름을 바꿨어요"); } },
             { label: "이 묶음 지우기", danger: true, run: () => {
               if (!confirm(`'${l.name}' 묶음을 지울까요? 안의 회의는 지워지지 않고 '전체 회의'에 남아요.`)) return;
               setListFilter("all");
               act(safeFetchJson(`/api/lists/${l.id}`, { method: "DELETE" }, 0), "묶음을 지웠어요");
             } }] : []),
  ]);
});

function showBrief(el, i) {
  if ((!i.brief && !i.summary_title) || (i.id === viewedId && page === "notes")) return;  // 보고 있는 회의는 요약이 옆에 있다
  briefTip.innerHTML = (i.summary_title ? `<b>${escapeHtml(i.summary_title)}</b>` : "") + escapeHtml(i.brief || "");
  briefTip.hidden = false;
  const r = el.getBoundingClientRect();
  const h = briefTip.offsetHeight;
  briefTip.style.left = (r.right + 10) + "px";
  briefTip.style.top = Math.max(8, Math.min(r.top, window.innerHeight - h - 8)) + "px";
}

function drawHistory() {
  // 제목(없으면 날짜), 아래 줄에 날짜·길이·사람 수. 덜 만든 것은 무엇이 남았는지
  const file = i => i.filename ? `📄 ${i.filename.length > 18 ? i.filename.slice(0, 16) + "…" : i.filename}` : "";
  const state = i => (i.status === "done" ? (i.summary_info || i.summary ? "" : "요약 만들기 전") : i.status === "recorded" ? "텍스트 만들기 전" : statusLabel(i).replace("...", ""));
  const sub = i => [i.title && dayStamp(i.created_at, true), i.duration && fmtDur(i.duration), i.status === "done" && i.speakers && `${i.speakers}명`,
    i.mode === "translate" && "번역", i.audio_deleted && "음성 삭제됨", !i.title && file(i)].filter(Boolean).map(escapeHtml).concat(state(i) ? `<span class="badge">${escapeHtml(state(i))}</span>` : []).join(" · ");
  const empty = listFilter === "all" ? "아직 회의가 없어요." : "이 묶음에 회의가 없어요. ⋯ 메뉴나 끌어다 놓기로 넣어요.";
  const rows = items => items.map(i => `
    <div class="hist-item${i.id === viewedId && page === "notes" ? " active" : ""}" data-id="${i.id}" tabindex="0" role="button"${i.deleted_at ? "" : ` draggable="true"`}>
      <div class="hi-main"><div class="hi-title">${escapeHtml(itemName(i))}</div><div class="meta">${sub(i)}</div>${i.brief ? `<div class="row-brief">${escapeHtml(i.brief)}</div>` : ""}</div>
      <button class="hi-more" aria-label="메뉴">⋯</button>
    </div>`).join("");
  histListEl.innerHTML = rows(filtered()) || `<div class="empty-hint">${empty}</div>`;
  trashListEl.innerHTML = rows(allItems.filter(i => i.deleted_at)) || `<div class="empty-hint">휴지통이 비어 있어요.</div>`;
  drawLists();
  drawCal();

  sidebarEl.querySelectorAll(".hist-item").forEach(el => {
    const i = allItems.find(x => x.id === el.dataset.id);
    el.querySelector(".hi-more").addEventListener("click", e => {
      e.stopPropagation();
      briefTip.hidden = true;
      itemMenu(e.currentTarget, i);
    });
    el.addEventListener("mouseenter", () => showBrief(el, i));
    el.addEventListener("mouseleave", () => { briefTip.hidden = true; });
    el.addEventListener("dragstart", e => {
      briefTip.hidden = true;
      e.dataTransfer.setData("text/vn-id", i.id);
      e.dataTransfer.effectAllowed = "move";
      el.classList.add("dragging");
      setTimeout(() => { listRowsEl.hidden = !userLists.length; }, 0);  // 끌기 시작과 동시에 화면이 바뀌면 끌기가 풀린다
    });
    el.addEventListener("dragend", () => { el.classList.remove("dragging"); listRowsEl.hidden = true; });
    el.addEventListener("click", () => openRecording(i.id));
    el.addEventListener("keydown", e => { if (e.target === el && e.key === "Enter") openRecording(i.id); });
  });
}

async function openRecording(id) {
  if (rec) { showTab(rec.translate ? "translate" : "notes"); return; }  // 녹음 중에는 다른 회의를 열지 않는다
  if (id !== viewedId && !dropSumEdit()) return;
  briefTip.hidden = true;
  activeViewId = id; // 다른 녹음을 보러 이동 - 기존 폴링이 이 화면을 덮어쓰지 않게 함
  let data;
  try { data = await safeFetchJson(`/api/recordings/${id}`); }
  catch (e) { if (activeViewId === id) setStatus("회의를 열지 못했어요: " + e.message); return; }
  if (activeViewId !== id || rec) return; // 그 사이 또 다른 항목을 클릭했으면 무시
  if (page !== "notes") setStatus("");
  showTab("notes");
  renderResult(data);
  foldMemo(noteCard);
  drawHistory();
  transcriptCard.scrollTop = summaryCard.scrollTop = 0;
  if (PENDING.has(data.status)) pollRecording(id);
}

async function loadHistory() {
  clearTimeout(historyTimer);
  historyTimer = null;
  let items, lists;
  try {
    [items, lists] = await Promise.all([safeFetchJson("/api/recordings"), safeFetchJson("/api/lists")]);
  } catch (e) {
    historyTimer = setTimeout(loadHistory, 5000);
    return;
  }
  if (items.some(i => PENDING.has(i.status))) historyTimer = setTimeout(loadHistory, 3000);
  allItems = items;
  userLists = lists;
  const seen = viewedData && items.find(i => i.id === viewedId);
  if (seen && !rec) {  // 목록 메뉴에서 바꾼 제목을 머리글에도
    Object.assign(viewedData, { title: seen.title, note: seen.note, ...readStore("vn.notes", {})[viewedId] });
    drawNoteCard(viewedData, false);
  }
  if (!["all", ...lists.map(l => l.id)].includes(listFilter)) listFilter = "all";
  drawHistory();
}

// 화면 전환: new(새 녹음) | notes(회의, 녹음 중 화면) | translate | glossary | settings. 녹음 중에도 바꿀 수 있고, 바꿔도 녹음과 화면 갱신은 계속된다.
function showTab(name) {
  if (name !== page && page === "notes") { stopSound(); stopPick(); }
  if (name !== page && !rec && (name === "new" || name === "translate")) setStatus("");  // 지난 알림이 글로 남지 않게
  page = name;
  closeTmp();
  toastEl.hidden = true;
  if (name === "new" || name === "translate") checkWorker();
  document.querySelectorAll(".tab").forEach(t => t.classList.toggle("active", t.dataset.tab === name));
  document.querySelectorAll(".page").forEach(p => p.hidden = p.dataset.panel !== name);
  // 번역 화면은 색·제목·아이콘이 모두 다르다
  const tr = name === "translate";
  document.querySelector(".main").classList.toggle("as-translate", tr);
  document.querySelectorAll(".mode-tabs button").forEach(b => { const on = (b.dataset.mode === "translate") === tr; b.classList.toggle("active", on); b.setAttribute("aria-selected", String(on)); });
  document.querySelector("meta[name=theme-color]").content = tr ? "#0b7552" : "#0066cc";
  document.title = tr ? "실시간 번역 · 음성 노트" : "음성 노트";
  sidebarEl.classList.toggle("on-new", name === "new");
  if (name === "new" || name === "translate") lastMode = tr ? "translate" : "notes";
  setDrawer(false);
  drawRec();
  setBtn.classList.toggle("active", name === "settings");
  setBtn.setAttribute("aria-expanded", String(name === "settings"));
  document.querySelector(".set-nav").hidden = name !== "settings";
  sidebarEl.querySelectorAll(".hist-item, .cal-item").forEach(e => e.classList.toggle("active", name === "notes" && e.dataset.id === viewedId));
  if (name === "notes") autoGrow(titleEl);  // 감춰진 동안에는 높이를 못 잰다
}
document.querySelectorAll(".tab").forEach(tab => tab.addEventListener("click", () => showTab(tab.dataset.tab)));
hamBtn.addEventListener("click", () => setDrawer(true));
document.querySelector(".side-back").addEventListener("click", () => setDrawer(false));  // 가림막이 누름을 받으므로 뒤의 단추는 눌리지 않는다
narrow.addEventListener("change", () => setDrawer(false));
document.addEventListener("keydown", e => {
  if (e.key === "Escape" && !e.isComposing && sidebarEl.classList.contains("open") && document.querySelector(".pop-menu").hidden && document.querySelector(".pop").hidden) setDrawer(false);
}, true);
showTab("new");

loadHistory();

// ---------------------------------------------------------------------------
// 페이지가 다시 불러와졌을 때 이어서 녹음: 안드로이드는 화면이 꺼진 동안 탭을 정리했다가 처음부터 다시 연다.
// 서버가 그 녹음을 아직 기다리고 있으면(실시간 2분, 저전력 10분) 같은 녹음에 이어 붙이거나 여기서 마무리한다
// ---------------------------------------------------------------------------
const resumeBoxes = document.querySelectorAll(".resume-box");
let resumeTimer = null;
function showResumeBox(info) {
  clearInterval(resumeTimer);
  resumeTimer = null;
  resumeBoxes.forEach(b => b.hidden = !info);
  if (!info) return;
  const deadline = Date.now() + (info.seconds_left ?? 0) * 1000;
  const draw = () => {
    const left = Math.max(0, Math.round((deadline - Date.now()) / 1000));
    const lim = info.seconds_left == null ? "" : ` ${fmtTime(left)} 안에 이어 붙일 수 있어요.`;
    resumeBoxes.forEach(b => b.querySelector(".resume-text").textContent =
      `녹음이 중간에 끊겼어요 (${fmtTime(info.seconds)}까지 저장됨${info.record_only ? " · 저전력" : ""}).${lim}`);
    if (info.seconds_left != null && left <= 0) {
      showResumeBox(null);
      pendingResume = null;
      drawRec();
      bindNextNote(null);
      localStorage.removeItem("vn.active");
      setTimeout(loadHistory, 3000);
    }
  };
  draw();
  resumeTimer = setInterval(draw, 1000);
}
resumeBoxes.forEach(b => {
  b.querySelector(".resume-btn").addEventListener("click", () => {
    clog("resume_click", { ok: !!pendingResume });
    if (pendingResume && !rec && !recBtns[0].disabled) startRecording(pendingResume);
  });
  b.querySelector(".resume-end-btn").addEventListener("click", () => {
    if (pendingResume) finishOrphan(pendingResume.id);
  });
});

async function checkResume() {
  let saved;
  try { saved = JSON.parse(localStorage.getItem("vn.active") || "null"); } catch (e) { saved = null; }
  if (!saved || !saved.id || rec) return;
  let st;
  try { st = await safeFetchJson(`/api/stream/${encodeURIComponent(saved.id)}`); } catch (e) { return; }
  clog("resume_check", { alive: st.alive, connected: st.connected, left: st.seconds_left });
  if (!st.alive) {
    localStorage.removeItem("vn.active");
    if (st.finishing) openRecording(saved.id);  // 종료를 누른 뒤 새로고침했다: 마무리가 끝날 때까지 지켜본다
    return;
  }
  pendingResume = { ...st, id: saved.id };
  try {
    const d = await safeFetchJson(`/api/recordings/${encodeURIComponent(saved.id)}`);
    bindNextNote(saved.id, { title: d.title, note: d.note, ...readStore("vn.notes", {})[saved.id] });
  } catch { /* 칸을 비워 둔 채 이어서 녹음할 수 있다 */ }
  showResumeBox(pendingResume);
  drawRec();
  if (st.translate) showTab("translate");
}

// 이어 붙이지 않고 서버가 받은 데까지로 바로 마무리한다 (기다리는 시간이 끝나면 서버가 알아서 마무리하지만, 바로 결과를 보려면)
function finishOrphan(id) {
  showResumeBox(null);
  pendingResume = null;
  drawRec();
  bindNextNote(null);
  setStatus("마무리하는 중...");
  const from = page, ended = statusBar("녹음을 마무리하는 중");
  const ws = new WebSocket(wsUrl({ resume: id }));
  ws.onmessage = ev => {
    const m = JSON.parse(ev.data);
    if (m.type === "session") ws.send(JSON.stringify({ type: "stop" }));
    else if (m.type === "final" || m.type === "error") {
      localStorage.removeItem("vn.active");
      setStatus("");
      ws.close();
      ended();
      loadHistory();
      if (page === from) openRecording(id);
    }
  };
  ws.onclose = () => { ended(); if (statusEls[0].textContent === "마무리하는 중...") setStatus("연결이 끊겼어요. 받은 데까지는 서버가 곧 마무리해요."); };
}

checkResume();
flushNotes();  // 지난번에 다 보내지 못한 제목·내용

// ---------------------------------------------------------------------------
// 녹음 파일 올리기: 휴대폰 녹음(m4a·3gp·amr), 음원(mp3·wav·flac·ogg·opus), 동영상(mp4·mov·mkv·webm, 소리만 씀).
// 임시 터널은 요청 하나가 100MB를 넘으면 막아서 8MB 조각으로 나눠 올리고, 끊기면 서버가 받은 데부터 이어 올린다.
// 서버가 원본을 보관하고 워커가 16kHz wav로 바꿔 녹음과 같은 정밀 처리·요약을 탄다
// ---------------------------------------------------------------------------
const UPLOAD_EXTS = [".m4a", ".aac", ".3gp", ".3gpp", ".amr", ".mp3", ".wav", ".flac", ".ogg", ".oga", ".opus", ".webm",
                     ".mp4", ".m4v", ".mov", ".mkv", ".avi", ".wma", ".caf", ".aiff", ".aif"];
const uploadInput = document.querySelector(".upload-input");
const uploadBoxes = document.querySelectorAll(".upload-box");
let upload = null;  // {file, id, size, received, chunk, cancelled, started}

const fmtSize = n => n >= 1e9 ? (n / 1e9).toFixed(2) + "GB" : n >= 1e6 ? (n / 1e6).toFixed(1) + "MB" : Math.round(n / 1e3) + "KB";
function drawUpload(text, showRetry) {
  uploadBoxes.forEach(b => {
    b.hidden = !upload;
    if (!upload) return;
    b.querySelector(".upload-name").textContent = `📄 ${upload.file.name} (${fmtSize(upload.size)})`;
    b.querySelector(".progress i").style.width = (upload.received / upload.size * 100).toFixed(1) + "%";
    b.querySelector(".progress").setAttribute("aria-valuenow", pctOf(upload.received, upload.size));
    b.querySelector(".upload-text").textContent = text;
    b.querySelector(".upload-retry").hidden = !showRetry;
  });
}

document.querySelectorAll(".upload-btn").forEach(b => b.addEventListener("click", () => {
  if (rec) { setStatus("녹음 중에는 파일을 올릴 수 없어요. 녹음을 멈춘 뒤 올려 주세요."); return; }
  if (upload) return;
  uploadInput.value = "";
  uploadInput.click();
}));
uploadInput.addEventListener("change", () => { if (uploadInput.files[0]) startUpload(uploadInput.files[0]); });
uploadBoxes.forEach(b => {
  b.querySelector(".upload-retry").addEventListener("click", () => upload && sendParts());
  b.querySelector(".upload-cancel").addEventListener("click", () => {
    if (!upload) return;
    upload.cancelled = true;
    localStorage.removeItem("vn.upload");
    upload = null;
    drawUpload("");
    setStatus("올리기를 취소했어요.");
  });
});

// PC: 파일을 창에 끌어다 놓아도 올린다
const dropOverlay = document.querySelector(".drop-overlay");
let dragDepth = 0;
const hasFiles = e => [...(e.dataTransfer?.types || [])].includes("Files");
window.addEventListener("dragenter", e => { if (hasFiles(e)) { dragDepth++; dropOverlay.hidden = false; } });
window.addEventListener("dragleave", e => { if (hasFiles(e) && --dragDepth <= 0) { dragDepth = 0; dropOverlay.hidden = true; } });
window.addEventListener("dragover", e => { if (hasFiles(e)) e.preventDefault(); });
window.addEventListener("drop", e => {
  if (!hasFiles(e)) return;
  e.preventDefault();
  dragDepth = 0;
  dropOverlay.hidden = true;
  const f = e.dataTransfer.files[0];
  if (!f) return;
  if (rec) { setStatus("녹음 중에는 파일을 올릴 수 없어요."); return; }
  if (upload) { setStatus("다른 파일을 올리는 중이에요."); return; }
  startUpload(f);
});

async function startUpload(file) {
  const ext = (file.name.match(/\.[^.]+$/) || [""])[0].toLowerCase();
  if (!UPLOAD_EXTS.includes(ext) && !/^(audio|video)\//.test(file.type)) {
    setStatus(`지원하지 않는 형식이에요 (${ext || file.type || "알 수 없음"}). 녹음·음원·동영상 파일을 올려 주세요.`);
    return;
  }
  upload = { file, size: file.size, received: 0, id: null, cancelled: false };
  drawUpload("올릴 준비 중...");
  // 같은 파일을 다시 고르면 끊겼던 데부터 이어 올린다 (페이지를 다시 연 경우)
  try {
    const saved = JSON.parse(localStorage.getItem("vn.upload") || "null");
    if (saved && saved.name === file.name && saved.size === file.size && saved.modified === file.lastModified) {
      const st = await safeFetchJson(`/api/uploads/${saved.id}`, undefined, 0);
      upload.id = saved.id;
      upload.received = st.received;
      upload.chunk = st.chunk_size;
    }
  } catch (e) { /* 이어 올릴 수 없으면 처음부터 */ }
  if (!upload.id) {
    const form = new FormData();
    form.append("filename", file.name || "recording" + ext);
    form.append("size", String(file.size));
    form.append("num_speakers", String(numSpeakers()));
    form.append("stt_langs", sttLangs());
    const mine = rec || noteTarget ? {} : noteVals(nextNoteEls[0]);  // 녹음 중인 회의에 적은 것은 붙이지 않는다
    for (const [k, v] of Object.entries(mine)) form.append(k, v);
    try {
      const r = await fetch("/api/uploads", { method: "POST", body: form });
      const d = await r.json();
      if (!r.ok) throw new Error(typeof d.detail === "string" ? d.detail : "올리기를 시작하지 못했어요");
      upload.id = d.upload_id;
      if (!rec) setSttLangs("ko");
      if (!rec && !noteTarget) bindNextNote(null);
      upload.chunk = d.chunk_size;
    } catch (e) {
      upload = null;
      drawUpload("");
      setStatus("파일 올리기 실패: " + e.message);
      return;
    }
    localStorage.setItem("vn.upload", JSON.stringify({ id: upload.id, name: file.name, size: file.size, modified: file.lastModified }));
  }
  clog("upload_start", { ext, mb: Math.round(file.size / 1e6), resumed: upload.received > 0 });
  sendParts();
}

async function sendParts() {
  const u = upload;
  if (!u || u.sending) return;
  u.sending = true;
  const t0 = Date.now(), r0 = u.received;
  let fails = 0;
  try {
    while (u.received < u.size && !u.cancelled) {
      const end = Math.min(u.size, u.received + u.chunk);
      let r;
      try {
        r = await fetch(`/api/uploads/${u.id}?offset=${u.received}`, {
          method: "PUT", body: u.file.slice(u.received, end), headers: { "Content-Type": "application/octet-stream" } });
      } catch (e) { r = null; }
      if (u.cancelled) return;
      if (r && r.ok) {
        u.received = (await r.json()).received;
        fails = 0;
      } else if (r && r.status === 409) {
        // 서버가 받은 크기와 어긋남: 서버 기준으로 맞춰 다시 보낸다
        const d = await r.json().catch(() => ({}));
        if (d.detail && typeof d.detail.received === "number") u.received = d.detail.received;
        continue;
      } else if (r && r.status === 404) {
        localStorage.removeItem("vn.upload");
        throw new Error("서버에 올리던 파일이 없어요. 처음부터 다시 올려 주세요.");
      } else if (++fails >= 6) {
        drawUpload(`연결이 불안정해 멈췄어요 (${fmtSize(u.received)} / ${fmtSize(u.size)}). "이어 올리기"를 눌러 주세요.`, true);
        clog("upload_stalled", { mb: Math.round(u.received / 1e6) });
        return;
      } else {
        drawUpload(`연결이 끊겨 다시 시도하는 중... (${fails}/5)`);
        await new Promise(res => setTimeout(res, 1000 * 2 ** fails));
        continue;
      }
      const sec = (Date.now() - t0) / 1000;
      const speed = sec > 0.5 ? (u.received - r0) / sec : 0;
      const left = speed ? ` · 남은 시간 약 ${fmtTime((u.size - u.received) / speed)}` : "";
      drawUpload(`올리는 중 ${(u.received / u.size * 100).toFixed(0)}% (${fmtSize(u.received)} / ${fmtSize(u.size)})${left}`);
    }
    if (u.cancelled) return;
    drawUpload("올리기 끝. 저장하는 중...");
    const d = await safeFetchJson(`/api/uploads/${u.id}/finish`, { method: "POST" }, 2);
    clog("upload_done", { mb: Math.round(u.size / 1e6) });
    localStorage.removeItem("vn.upload");
    upload = null;
    drawUpload("");
    loadHistory();
    if (page === "new" && !rec) openRecording(d.id);  // 다른 회의를 보는 중이면 그대로 둔다
    else setStatus("파일을 다 올렸어요. 왼쪽 목록에서 열 수 있어요.");
  } catch (e) {
    if (String(e.message).includes("처음부터")) {
      upload = null;
      drawUpload("");
      setStatus("파일 올리기 실패: " + e.message);
    } else {
      drawUpload("올리기 실패: " + e.message + ' "이어 올리기"를 눌러 주세요.', true);
    }
  } finally {
    u.sending = false;
  }
}
