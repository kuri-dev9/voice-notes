// 화자 정리: 화자마다 들어 보고 이름 붙이기, 줄을 골라 화자 바꾸기, 줄 나누기·합치기, 바로 전으로 되돌리기, 소리 듣기(아래 재생 막대).
// app.js보다 먼저 읽힌다. 여기 함수는 화면을 그릴 때 app.js가 부르고, app.js의 값(transcriptEl, viewedId 등)은 그때 쓴다.

// ---------- 소리 듣기 ----------
// 필요한 구간만 서버에서 받는다. 서버도 이 노트북(localhost)이 아니거나 녹음 중이면 거절한다
const canListen = ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);
const hasSound = () => canListen && !(viewedData && viewedData.audio_deleted);  // 보고 있는 녹음의 소리를 들을 수 있나
const player = new Audio();
let playing = null;  // {key, stop(글자 되돌리기)}
const PLAY = "▶", STOP = "■";

// 들을 때만 소리 키우기 (원본 파일과 받아쓰기는 그대로). 낮은 웅웅거림을 자르고 → 키우고 → 리미터로 큰 소리를 누른다.
// Web Audio를 못 쓰면 원래 소리로 재생한다. 한 번 이은 <audio>는 떼어 낼 수 없어서, [보통]은 바로 지나가게 잇는다
const LOUD = { normal: 0, loud: 12, max: 18 };  // dB
const loudNow = () => { try { const v = localStorage.getItem("vn.loud"); return v in LOUD ? v : "loud"; } catch { return "loud"; } };
let loudCtx = null;
const loudNodes = new Map();  // <audio> → {src, first, gain, last}
function loudChain(ctx) {
  const cut = new BiquadFilterNode(ctx, { type: "highpass", frequency: 80 }), gain = new GainNode(ctx);
  const limit = new DynamicsCompressorNode(ctx, { threshold: -8, knee: 0, ratio: 20, attack: 0.002, release: 0.2 });
  const trim = new GainNode(ctx, { gain: 10 ** (-4.56 / 20) });  // 브라우저가 리미터 뒤에 저절로 더 키우는 만큼(8·0.95·0.6dB) 뺀다
  const top = new WaveShaperNode(ctx, { curve: new Float32Array([-0.89, 0, 0.89]) });  // 리미터가 따라가기 전의 순간 소리도 -1dB를 넘지 않게
  const fit = new GainNode(ctx, { gain: 1 / 0.89 });
  cut.connect(gain).connect(limit).connect(trim).connect(fit).connect(top);
  return { first: cut, gain, last: top };
}
function setLoud(el) {
  const n = loudNodes.get(el), v = loudNow();
  if (!n) return;
  n.src.disconnect();
  n.gain.gain.value = 10 ** (LOUD[v] / 20);
  n.src.connect(v === "normal" ? loudCtx.destination : n.first);
}
// 재생하기 직전에 부른다 (브라우저는 누른 뒤에만 소리 장치를 열어 준다)
async function readyLoud(el) {
  if (!loudNodes.has(el) && loudNow() === "normal") return;
  try {
    loudCtx = loudCtx || new AudioContext();
    if (loudCtx.state !== "running") await Promise.race([loudCtx.resume(), new Promise(r => setTimeout(r, 1000))]);
    if (loudNodes.has(el) || loudCtx.state !== "running") return;  // 장치가 안 열리면 잇지 않고 원래 방식으로
    const chain = loudChain(loudCtx);
    chain.last.connect(loudCtx.destination);
    loudNodes.set(el, { src: loudCtx.createMediaElementSource(el), ...chain });
    setLoud(el);
  } catch (e) { console.warn("소리를 키우지 못해 원래 소리로 재생해요", e); }
}

function playBtn(start, end, label = "") {
  return hasSound() ? `<button class="play-btn" data-a="${start}" data-b="${end}" title="이 부분 들어 보기" aria-label="${fmtClock(start)}부터 들어 보기">${PLAY}${label ? ` <span>${label}</span>` : ""}</button>` : "";
}

function drawPlaying() {
  document.querySelectorAll(".play-btn").forEach(b => {
    const on = !!playing && playing === `${viewedId}:${b.dataset.a}:${b.dataset.b}`;
    b.classList.toggle("on", on);
    b.firstChild.textContent = (on ? STOP : PLAY) + (b.childElementCount ? " " : "");
  });
}

function stopSound() {
  tapePause();
  stopClip();
}
function stopClip() {
  if (!playing) return;
  playing = null;
  player.pause();
  player.removeAttribute("src");
  player.load();
  drawPlaying();
}

async function playClip(id, a, b) {
  const key = `${id}:${a}:${b}`;
  if (playing === key) { stopClip(); return; }
  tapePause();
  if (rec) { setStatus("녹음 중에는 소리를 틀 수 없어요."); return; }
  const url = `/api/recordings/${id}/audio?start=${Math.max(0, a - 0.15).toFixed(2)}&end=${(Number(b) + 0.2).toFixed(2)}`;
  playing = key;
  drawPlaying();
  player.src = url;
  try { await readyLoud(player); if (playing !== key) return; await player.play(); }
  catch (e) {
    if (playing !== key || e.name === "AbortError") return;  // 다른 곳을 눌렀다
    stopClip();
    soundError(url, e);
  }
}
async function soundError(url, e) {
  let why = e.message;
  try { const r = await fetch(url, { headers: { Range: "bytes=0-43" } }); if (!r.ok) why = (await r.json()).detail; } catch { /* 위의 이유 그대로 */ }
  setStatus("소리를 틀지 못했어요: " + why);
}
player.addEventListener("ended", stopClip);
document.addEventListener("click", e => {
  const b = e.target.closest(".play-btn");
  if (!b) return;
  e.stopPropagation();
  e.preventDefault();
  playClip(viewedId, Number(b.dataset.a), Number(b.dataset.b));
}, true);

// ---------- 아래 재생 막대 ----------
// 서버는 구간(최대 15분)만 주므로 5분쯤씩 이어서 받는다. 구간은 줄이 끝나는 곳에서 끊어 이어지는 자리가 말 중간에 오지 않게 한다
const TAPE_SEC = 300;
const tape = new Audio();
let tapeSt = null;  // {id, dur, at(지금 자리, 초), from, to(받아 둔 구간), on, rate, url}
const playerEl = document.querySelector(".player");
const plGo = playerEl.querySelector(".pl-go"), plBar = playerEl.querySelector(".pl-bar"), plTime = playerEl.querySelector(".pl-time"), plRate = playerEl.querySelector(".pl-rate");

// renderResult가 부른다. 다른 녹음을 열면 처음부터
function drawPlayer(data, opened) {
  const ok = hasSound() && !!data.id && data.duration > 0 && !rec && !["recording", "finishing", "converting", "uploading"].includes(data.status);
  playerEl.hidden = !ok;
  if (!ok) { tapeSt = null; return; }
  if (opened || !tapeSt) tapeSt = { id: data.id, dur: data.duration, at: 0, from: 0, to: 0, on: false, rate: tapeSt ? tapeSt.rate : 1 };
  plBar.max = Math.floor(tapeSt.dur);
  tapeSt.row = null;
  setTimeout(drawTape, 0);  // 줄을 다 그린 뒤에
}
function drawTape() {
  const t = tapeSt;
  if (!t) return;
  plGo.textContent = t.on ? "❚❚" : "▶";
  plGo.setAttribute("aria-label", t.on ? "멈추기" : "재생");
  plRate.textContent = `${t.rate}배속`;
  if (!t.drag) plBar.value = t.at;
  plTime.textContent = `${fmtTime(t.drag ? Number(plBar.value) : t.at)} / ${fmtTime(t.dur)}`;
  const lines = (viewedData && viewedData.lines) || [];
  let k = -1;
  if (t.on) for (let i = 0; i < lines.length && lines[i].start <= t.at + 0.05; i++) k = i;
  if (t.row === k) return;
  t.row = k;
  transcriptEl.querySelectorAll(".transcript-line.now").forEach(e => e.classList.remove("now"));
  if (k >= 0) transcriptEl.querySelector(`.transcript-line[data-i="${k}"]`)?.classList.add("now");
}
function tapePause() {
  if (!tapeSt || !tapeSt.on) return;
  tapeSt.on = false;
  tape.pause();
  drawTape();
}
async function tapePlay(at = tapeSt.at) {
  const t = tapeSt;
  if (rec) { setStatus("녹음 중에는 소리를 틀 수 없어요."); return; }
  stopClip();
  at = at >= t.dur - 0.3 ? 0 : Math.max(0, at);
  t.at = at;
  t.on = true;
  if (t.url && tape.src && at >= t.from && at < t.to - 0.2) tape.currentTime = at - t.from;
  else {
    t.from = at;
    const end = Math.min(t.dur, at + TAPE_SEC);
    const cut = end < t.dur && ((viewedData && viewedData.lines) || []).filter(l => l.end > at + 30 && l.end <= end).pop();
    t.to = cut ? cut.end : end;
    t.url = `/api/recordings/${t.id}/audio?start=${t.from.toFixed(2)}&end=${t.to.toFixed(2)}`;
    tape.src = t.url;
  }
  tape.defaultPlaybackRate = tape.playbackRate = t.rate;
  drawTape();
  try { await readyLoud(tape); if (tapeSt !== t || !t.on) return; await tape.play(); }
  catch (e) {
    if (e.name === "AbortError" || tapeSt !== t) return;  // 다른 자리를 눌렀다
    const url = t.url;
    t.on = false;
    t.url = "";
    drawTape();
    soundError(url, e);
  }
}
function tapeSeek(at) {
  if (!tapeSt) return;
  at = Math.max(0, Math.min(tapeSt.dur, at));
  if (tapeSt.on) tapePlay(at); else { tapeSt.at = at; drawTape(); }
}
tape.addEventListener("timeupdate", () => { if (tapeSt && tapeSt.on) { tapeSt.at = Math.min(tapeSt.dur, tapeSt.from + tape.currentTime); drawTape(); } });
tape.addEventListener("ended", () => {
  if (!tapeSt || !tapeSt.on) return;
  if (tapeSt.to < tapeSt.dur - 0.3) tapePlay(tapeSt.to); else { tapePause(); tapeSt.at = 0; drawTape(); }
});
plGo.addEventListener("click", () => (tapeSt.on ? tapePause() : tapePlay()));
playerEl.querySelector(".pl-back").addEventListener("click", () => tapeSeek(tapeSt.at - 5));
playerEl.querySelector(".pl-fwd").addEventListener("click", () => tapeSeek(tapeSt.at + 5));
plRate.addEventListener("click", () => { tapeSt.rate = { 1: 1.5, 1.5: 2, 2: 1 }[tapeSt.rate]; tape.defaultPlaybackRate = tape.playbackRate = tapeSt.rate; drawTape(); });
const plLoud = playerEl.querySelector(".pl-loud");
plLoud.value = loudNow();
plLoud.addEventListener("change", async () => {
  try { localStorage.setItem("vn.loud", plLoud.value); } catch { /* 이번만 */ }
  if (tapeSt && tapeSt.on) await readyLoud(tape);
  if (playing) await readyLoud(player);
  setLoud(tape);
  setLoud(player);
});
plBar.addEventListener("input", () => { tapeSt.drag = true; drawTape(); });
plBar.addEventListener("change", () => { tapeSt.drag = false; tapeSeek(Number(plBar.value)); });

// ---------- 공통 ----------
const spkNums = data => [...new Set(data.lines.map(l => l.speaker))].sort((a, b) => a - b);
const spkName = (data, n) => (data.speaker_names || {})[n] || `화자 ${n}`;
const spkOptions = (data, cur) => spkNums(data).map(n => `<option value="${n}"${n === cur ? " selected" : ""}>${escapeHtml(spkName(data, n))}</option>`).join("")
  + `<option value="0">+ 새 화자</option>`;
const staleNote = data => (hasSummary(data) ? " 요약에도 반영하려면 '요약 다시 만들기'를 눌러 주세요." : "");

// 새 화자를 고르면 이름을 묻는다. 취소하면 null
function askNewName() {
  const name = prompt("새 화자의 이름 (모르면 비워 두세요)", "");
  return name === null ? null : name.trim();
}

// 바꾼 뒤에도 보던 줄이 제자리에 있게 그린다
function redraw(res) {
  const top = [...transcriptEl.querySelectorAll(".transcript-line")].find(e => e.getBoundingClientRect().bottom > transcriptCard.getBoundingClientRect().top + 60);
  const i = top ? Number(top.dataset.i) : -1, y = top ? top.getBoundingClientRect().top : 0;
  const at = viewedData && viewedData.lines && viewedData.lines[i];
  renderResult(res);
  if (!at) return;
  const k = (res.lines || []).findIndex(l => l.start === at.start);
  const el = k >= 0 && transcriptEl.querySelector(`.transcript-line[data-i="${k}"]`);
  if (!el) return;
  let box = el;
  while (box && !(box.scrollHeight > box.clientHeight + 1 && /auto|scroll/.test(getComputedStyle(box).overflowY))) box = box.parentElement;
  (box || document.scrollingElement).scrollTop += el.getBoundingClientRect().top - y;
}

async function lineJob(data, path, body, done, method = "POST") {
  if (lineDirty() && !confirm("고치던 글을 저장하지 않았어요. 저장하지 않고 계속할까요?")) return null;
  try {
    const form = body instanceof FormData;
    const res = await safeFetchJson(`/api/recordings/${data.id}${path}`, { method,
      ...(form ? { body } : { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) }) }, 0);
    if (viewedId !== data.id) return null;
    lineDraft = null;
    redraw(res);
    if (done) setStatus(typeof done === "function" ? done(res) : done);
    if (res.status === "summarizing") pollRecording(data.id);  // 나눈 외국어 줄을 다시 번역하는 중
    return res;
  } catch (e) {
    setStatus("바꾸지 못했어요: " + e.message);
    return null;
  }
}

// ---------- 이름 붙이기 ----------
async function saveName(data, n, name) {
  name = name.trim().replace(/\s+/g, " ");
  const cur = (data.speaker_names || {})[n] || "";
  if (name === cur) return true;
  const same = Object.entries(data.speaker_names || {}).find(([k, v]) => v === name && k !== String(n));
  const form = new FormData();
  form.append("speaker", n);
  form.append("name", name);
  if (name && same) {
    const cnt = data.lines.filter(l => l.speaker === Number(n)).length;
    if (!confirm(`'${name}'은(는) 이미 있는 이름이에요. 같은 사람으로 합칠까요?\n${spkName(data, n)}의 ${cnt}줄이 '${name}'에게 가요. 합친 뒤에도 되돌릴 수 있어요.`)) return false;
    form.append("merge", "true");
  }
  return !!await lineJob(data, "/speaker-name", form, (same && name ? `'${name}'(으)로 합쳤어요.` : name ? `'${name}'(으)로 바꿨어요. 대화, 내보내기, 요약 복사에 모두 들어가요.` : "이름을 지웠어요.") + staleNote(data));
}

// ---------- 위의 화자 단추: 누르면 대표 발언을 들어 보고 이름을 넣는다 ----------
let spkPanel = null;  // {key, speakers[{speaker, sec, lines, samples}], suggest, voices} 앞서 받은 대표 발언과 추천
// 앞서 받은 것을 그대로 써도 되나: 줄의 글·시각(lines_rev)뿐 아니라 줄마다의 화자와 이름도 같아야 한다 (화자를 바꾸거나 되돌리면 새로 받는다)
const panelKey = data => JSON.stringify([data.id, data.lines_rev, data.lines.map(l => l.speaker), data.speaker_names || {}]);
const monthDay = iso => localStamp(iso).slice(0, 5).split("-").map(Number).join("/");  // "12/9"
// 기억한 목소리와 견준 것: 추천은 누를 때만 이름이 붙고, 이미 넣은 이름은 알리기만 한다
function voiceHtml(v, name) {
  if (v && v.tip && !name) return `<button type="button" class="btn who-yes">${escapeHtml(v.tip.name)} 님 같아요</button>
    <div class="sub">${monthDay(v.tip.at)} 회의의 목소리와 닮은 정도 ${v.tip.sim.toFixed(2)}${v.tip.next ? ` · 다음은 ${escapeHtml(v.tip.next.name)} 님 ${v.tip.next.sim.toFixed(2)}` : ""} (1이 최고). 들어 보고 맞으면 눌러 주세요.</div>`;
  if (v && v.warn && name) return `<div class="sub">확인해 보세요: ${monthDay(v.warn.at)} ${escapeHtml(v.warn.name)} 님 목소리와 더 닮았어요 (${v.warn.sim.toFixed(2)}, 다른 회의의 ${escapeHtml(name)} 님과는 ${v.warn.own.toFixed(2)}). 맞게 넣었다면 그대로 두세요.</div>`;
  return "";
}
const fmtSec = s => (s >= 60 ? `${Math.floor(s / 60)}분 ${Math.round(s % 60)}초` : `${Math.round(s)}초`);

function chipsHtml(data) {
  const names = data.speaker_names || {};
  return `<div class="chips">${spkNums(data).map(n => `<button class="chip" data-spk="${n}" style="--c:${speakerColorByNum(n)}" aria-haspopup="dialog"><i></i>${escapeHtml(spkName(data, n))}${names[n] ? "" : ` <span class="sub">이름 넣기</span>`}</button>`).join("")}
    ${data.undo ? `<button class="btn btn-text undo-btn" title="바로 전 상태로: ${escapeHtml(data.undo).replace(/"/g, "&quot;")}">↩ 되돌리기</button>` : ""}</div>`;
}

async function openSpeaker(chip, data, n) {
  const name = (data.speaker_names || {})[n] || "", mine = data.lines.filter(l => l.speaker === n);
  openPop(chip, `<b>누구의 목소리인가요?</b> <span class="sub who-sec">${mine.length}줄</span>
    <div class="who-says"><div class="sub">대표 발언을 고르는 중...</div></div>
    <div class="who-voice"></div>
    <form class="who-form"><input maxlength="30" placeholder="이름" aria-label="화자 ${n}의 이름" autocomplete="off" enterkeyhint="done" value="${escapeHtml(name).replace(/"/g, "&quot;")}"><button class="btn btn-primary">저장</button></form>
    <div class="who-tips"></div><div class="sub">${name ? "비우면 이름을 지워요. " : ""}두 화자가 같은 사람이면 같은 이름을 적어 합쳐요.</div>
    <button class="btn btn-text danger who-remove"${mine.length === data.lines.length ? " disabled" : ""}>이 화자의 대화 모두 지우기</button>`);
  popEl.querySelector(".who-remove").addEventListener("click", async () => {
    if (!confirm(`${spkName(data, n)}의 대화 ${mine.length}개를 모두 지울까요?\n글만 없어지고 녹음 소리는 그대로예요. 지운 뒤에도 되돌릴 수 있어요.`)) return;
    if (await removeLines(data, { speaker: n }, `${spkName(data, n)}의 대화 ${mine.length}개를 지웠어요.`)) closePop();
  });
  const form = popEl.querySelector("form"), inp = form.querySelector("input"), tips = popEl.querySelector(".who-tips");
  const save = async v => { if (await saveName(data, n, v)) closePop(); };
  form.addEventListener("submit", e => { e.preventDefault(); save(inp.value); });
  const key = panelKey(data), drawTips = () => {
    const taken = Object.values(data.speaker_names || {}), q = inp.value === name ? "" : inp.value.trim();
    const list = ((spkPanel && spkPanel.key === key && spkPanel.suggest) || []).filter(t => !taken.includes(t) && t.includes(q) && t !== q).slice(0, 8);
    tips.innerHTML = list.length ? "추천: " + list.map(t => `<button type="button">${escapeHtml(t)}</button>`).join(" · ") : "";
    tips.querySelectorAll("button").forEach(b => b.addEventListener("click", () => save(b.textContent)));
  };
  inp.addEventListener("input", drawTips);
  if (window.matchMedia("(hover: hover)").matches) inp.focus();  // 폰에서는 자판이 대표 발언을 가리지 않게
  drawTips();
  const says = popEl.querySelector(".who-says");
  if (!spkPanel || spkPanel.key !== key) {
    try { spkPanel = { key, ...await safeFetchJson(`/api/recordings/${data.id}/speakers`, undefined, 0) }; }
    catch (e) { says.innerHTML = `<div class="sub">대표 발언을 불러오지 못했어요: ${escapeHtml(e.message)}</div>`; return; }
    if (!says.isConnected || viewedId !== data.id) return;
  }
  const voice = (spkPanel.voices || {})[n], vEl = popEl.querySelector(".who-voice");
  vEl.innerHTML = voiceHtml(voice, name);
  if (vEl.querySelector(".who-yes")) vEl.querySelector(".who-yes").addEventListener("click", () => save(voice.tip.name));
  drawTips();
  const p = spkPanel.speakers.find(x => x.speaker === n);
  if (!p) { says.innerHTML = ""; return; }
  popEl.querySelector(".who-sec").textContent = `${fmtSec(p.sec)} 말함 · ${p.lines}줄`;
  says.innerHTML = data.audio_deleted ? `<div class="sub">음성 파일을 지워서 대표 발언은 들을 수 없어요.</div>` : p.samples.map(s => `<div class="say">${playBtn(s.start, s.end)}<button class="say-go" data-i="${s.line}" title="대화에서 이 줄 보기">${hasSound() ? "" : `<span class="sub">${fmtClock(s.start)}</span> `}${escapeHtml(s.text)}</button></div>`).join("")
    + (canListen ? "" : `<div class="sub">소리는 이 노트북에서 localhost 주소로 열었을 때만 들을 수 있어요.</div>`);
  says.querySelectorAll(".say-go").forEach(b => b.addEventListener("click", () => { closePop(); showLine(Number(b.dataset.i)); }));
  placePop(chip);
  drawPlaying();
}

function showLine(i) {
  const el = transcriptEl.querySelector(`.transcript-line[data-i="${i}"]`);
  if (!el) return;
  el.scrollIntoView({ behavior: "smooth", block: "center" });
  el.classList.add("flash-line");
  setTimeout(() => el.classList.remove("flash-line"), 2000);
}

// ---------- 줄 고르기 ----------
let picking = null;  // {id, rev, set, last, range}
const pickBar = document.createElement("div");
pickBar.className = "pick-bar";
pickBar.hidden = true;
document.body.appendChild(pickBar);

function startPick(data, i = -1, range = false) {
  if (lineDirty()) { setStatus("고치던 글을 먼저 저장하거나 취소해 주세요."); return; }
  picking = { id: data.id, rev: data.lines_rev, set: new Set(i >= 0 ? [i] : []), last: i, range };
  drawPick(data);
}
function stopPick() {
  if (!picking) return;
  picking = null;
  pickBar.hidden = true;
  transcriptEl.classList.remove("picking");
  transcriptEl.querySelectorAll(".transcript-line.picked").forEach(e => e.classList.remove("picked"));
}
function drawPick(data) {
  transcriptEl.classList.add("picking");
  transcriptEl.querySelectorAll(".transcript-line[data-i]").forEach(e => e.classList.toggle("picked", picking.set.has(Number(e.dataset.i))));
  const n = picking.set.size;
  pickBar.hidden = false;
  pickBar.innerHTML = `<b>${picking.range ? "끝 줄을 눌러 주세요" : n ? `${n}줄 골랐어요` : "바꿀 줄을 눌러 주세요"}</b>
    ${n && !picking.range ? `<button class="btn pk-range">여기부터 여기까지</button>
      <label>화자를 <select class="pk-spk"><option value="" selected>고르기</option>${spkOptions(data)}</select></label>` : ""}
    <button class="btn pk-cancel">취소</button>`;
  pickBar.querySelector(".pk-cancel").addEventListener("click", stopPick);
  const rg = pickBar.querySelector(".pk-range");
  if (rg) rg.addEventListener("click", () => { picking.range = true; drawPick(data); });
  const sel = pickBar.querySelector(".pk-spk");
  if (sel) sel.addEventListener("change", async () => {
    const lines = [...picking.set], speaker = Number(sel.value);
    const name = speaker ? "" : askNewName();
    if (name === null) { sel.value = ""; return; }
    if (await setSpeakers(data, lines, speaker, name, picking.rev)) stopPick(); else if (picking) sel.value = "";
  });
}
function setSpeakers(data, lines, speaker, name, rev = data.lines_rev) {
  return lineJob(data, "/lines/speaker", { lines, speaker, name, rev },
    `${lines.length}줄을 ${speaker ? `'${spkName(data, speaker)}'` : name ? `'${name}'` : "새 화자"}(으)로 바꿨어요.` + staleNote(data));
}
// 고르는 동안에는 줄 어디를 눌러도 고르기만 한다 (듣기 단추는 그대로)
function pickClick(e) {
  const row = e.target.closest(".transcript-line[data-i]");
  if (!picking || !row) return;
  e.stopPropagation();
  e.preventDefault();
  const i = Number(row.dataset.i), s = picking.set;
  if ((picking.range || e.shiftKey) && picking.last >= 0) {
    for (let k = Math.min(i, picking.last); k <= Math.max(i, picking.last); k++) s.add(k);
    picking.range = false;
  } else if (s.has(i)) s.delete(i); else s.add(i);
  picking.last = i;
  window.getSelection().removeAllRanges();
  drawPick(viewedData);
}

// ---------- 줄 나누기 ----------
function openSplitter(data, i) {
  const l = data.lines[i];
  if (lineDirty()) { setStatus("고치던 글을 먼저 저장하거나 취소해 주세요."); return; }
  transcriptEl.querySelectorAll(".line-editor").forEach(e => { e.previousElementSibling.hidden = false; e.remove(); });
  lineDraft = null;
  const textEl = transcriptEl.querySelector(`.text[data-i="${i}"]`);
  // 누를 수 있는 낱말. 띄어쓰기가 없는 일본어·중국어는 글자마다
  const words = [...l.text.matchAll(/[぀-ヿ一-鿿]|[^\s぀-ヿ一-鿿]+/g)].map(m => ({ at: m.index, t: m[0] }));
  if (words.length < 2) { setStatus("한 낱말뿐인 줄은 나눌 수 없어요."); return; }
  textEl.hidden = true;
  textEl.insertAdjacentHTML("afterend", `<div class="line-editor splitter"><div class="tc-note">다른 사람의 말이 시작하는 낱말을 눌러 주세요. 그 낱말부터 아랫줄이 돼요.</div>
    <div class="sp-words">${words.map((w, k) => `${w.at && /\s/.test(l.text[w.at - 1]) ? " " : ""}<span data-k="${k}">${escapeHtml(w.t)}</span>`).join("")}</div>
    <div class="sp-next" hidden><label>아랫줄 화자 <select>${spkOptions(data, l.speaker)}</select></label> <span class="sp-play"></span></div>
    <div class="le-btns"><button class="btn btn-primary sp-go" disabled>나누기</button><button class="btn sp-cancel">취소</button></div></div>`);
  const ed = textEl.nextElementSibling, go = ed.querySelector(".sp-go"), sel = ed.querySelector("select"), spans = [...ed.querySelectorAll(".sp-words span")];
  let at = 0;
  ed.querySelector(".sp-words").addEventListener("click", async e => {
    const s = e.target.closest("span");
    if (!s || s.dataset.k === "0") return;
    const k = Number(s.dataset.k), mine = at = [...l.text.slice(0, words[k].at)].length;  // 서버는 글자 수로 센다
    spans.forEach((x, j) => { x.classList.toggle("b", j >= k); x.classList.toggle("cut", j === k); });
    ed.querySelector(".sp-next").hidden = false;
    go.disabled = false;
    const box = ed.querySelector(".sp-play");
    box.innerHTML = "";
    if (!hasSound()) return;
    try {  // 나뉠 자리의 앞뒤를 들어 보게 한다
      const r = await safeFetchJson(`/api/recordings/${data.id}/lines/${i}/split`, { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ at: mine, rev: data.lines_rev, dry: true }) }, 0);
      if (at === mine && box.isConnected) box.innerHTML = playBtn(Math.max(0, r.start - 3), r.start + 3, "나눌 자리 앞뒤 듣기");
    } catch { /* 나누기를 누르면 이유가 보인다 */ }
  });
  ed.querySelector(".sp-cancel").addEventListener("click", () => { textEl.hidden = false; ed.remove(); });
  go.addEventListener("click", async () => {
    const speaker = Number(sel.value), name = speaker ? "" : askNewName();
    if (name === null) return;
    go.disabled = true;
    const ok = await lineJob(data, `/lines/${i}/split`, { at, rev: data.lines_rev, speaker: speaker === l.speaker ? -1 : speaker, name },
      r => "줄을 나눴어요." + (r.approx ? " 고친 글이라 나뉜 시각은 어림했어요." : "") + staleNote(data));
    if (!ok && go.isConnected) go.disabled = false;
  });
}

function mergeNext(data, i) {
  const a = data.lines[i], b = data.lines[i + 1];
  if (a.speaker !== b.speaker && !confirm(`화자가 달라요. 아랫줄(${spkName(data, b.speaker)})도 ${spkName(data, a.speaker)}의 말로 합칠까요?`)) return;
  lineJob(data, `/lines/${i}/merge`, { rev: data.lines_rev }, "두 줄을 합쳤어요." + staleNote(data));
}

// 줄의 이름을 누르면: 이 줄을 말한 사람 바꾸기, 여러 줄 바꾸기, 나누기·합치기
function lineMenu(btn, data, i) {
  const cur = data.lines[i].speaker;
  const change = async speaker => {
    const name = speaker ? "" : askNewName();
    if (name !== null && speaker !== cur) await setSpeakers(data, [i], speaker, name);
  };
  openMenu(btn, [
    { head: "이 줄을 말한 사람" },
    ...spkNums(data).map(n => ({ label: (n === cur ? "✓ " : "") + spkName(data, n), run: () => change(n) })),
    { label: "+ 새 화자", run: () => change(0) },
    "-",
    { label: "여기부터 여러 줄 바꾸기", run: () => startPick(data, i, true) },
    { label: "두 줄로 나누기", run: () => openSplitter(data, i) },
    ...(i + 1 < data.lines.length ? [{ label: "아랫줄과 합치기", run: () => mergeNext(data, i) }] : []),
    { label: "글 고치기", run: () => openLineEditor(data, i) },
    "-",
    { label: "이 대화 지우기", danger: true, disabled: data.lines.length < 2, run: () => removeLines(data, { lines: [i] }, "대화를 지웠어요.") },
  ]);
}

// 대화 지우기: 글은 없어지고 시간은 앞 줄에 이어 붙는다. 소리는 그대로. 알림에서 바로 되돌릴 수 있다
async function removeLines(data, body, done) {
  const res = await lineJob(data, "/lines/remove", { ...body, rev: data.lines_rev });
  if (!res) return false;
  setStatus(done + (hasSummary(res) ? " 이미 만든 요약은 그대로예요." : ""));
  const b = document.createElement("button");
  b.className = "btn toast-undo";
  b.textContent = "되돌리기";
  b.addEventListener("click", () => { if (viewedId === res.id) undoChange(viewedData); });
  toastEl.append(" ", b);
  return true;
}

function undoChange(data) {
  lineJob(data, "/undo", null, r => `되돌렸어요: ${r.undone}`);
}

// 화자를 다시 나눈 뒤 이어 붙이지 못한 것
function carryNotes(data) {
  const names = data.names_dropped || [], pins = data.pins_lost || [];
  return (names.length ? `<div class="muted-note">지금 나눈 화자에는 붙이지 못한 이름: ${names.map(escapeHtml).join(", ")}. 그 사람의 말이 여러 화자로 나뉘었거나 다른 사람과 합쳐졌어요. 화자 수를 바꾸면 다시 붙을 수 있고, 직접 붙여도 돼요.</div>` : "")
    + (pins.length ? `<div class="muted-note">직접 정한 화자 중 ${pins.length}곳은 새 글에 맞는 자리가 없어 붙이지 못했어요: ${pins.slice(0, 5).map(p => `${fmtClock(p.start)} "${escapeHtml(p.text.slice(0, 20))}"`).join(", ")}${pins.length > 5 ? " 등" : ""}</div>` : "");
}

function bindSpeakerTools(data) {
  if (picking && (picking.id !== data.id || picking.rev !== data.lines_rev)) stopPick();
  const ub = transcriptEl.querySelector(".undo-btn");
  if (ub) ub.addEventListener("click", () => undoChange(data));
  transcriptEl.querySelectorAll(".chip").forEach(b => b.addEventListener("click", () => openSpeaker(b, data, Number(b.dataset.spk))));
  transcriptEl.querySelectorAll(".line-who").forEach(b => b.addEventListener("click", e => { e.stopPropagation(); lineMenu(b, data, Number(b.dataset.i)); }));
  transcriptEl.querySelectorAll("button.line-time").forEach(b => b.addEventListener("click", () => tapePlay(data.lines[b.dataset.i].start)));
  if (picking) drawPick(data);
  drawPlaying();
}
document.addEventListener("keydown", e => { if (e.key === "Escape" && picking) stopPick(); });
