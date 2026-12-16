// 화자 정리: 화자마다 들어 보고 이름 붙이기, 줄을 골라 화자 바꾸기, 줄 나누기·합치기, 바로 전으로 되돌리기, 소리 듣기.
// app.js보다 먼저 읽힌다. 여기 함수는 화면을 그릴 때 app.js가 부르고, app.js의 값(transcriptEl, viewedId 등)은 그때 쓴다.

// ---------- 소리 듣기 ----------
// 필요한 구간만 서버에서 받는다. 서버도 이 노트북(localhost)이 아니거나 녹음 중이면 거절한다
const canListen = ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);
const player = new Audio();
let playing = null;  // {key, stop(글자 되돌리기)}
const PLAY = "▶", STOP = "■";

function playBtn(start, end, label = "") {
  return canListen ? `<button class="play-btn" data-a="${start}" data-b="${end}" title="이 부분 들어 보기" aria-label="${fmtClock(start)}부터 들어 보기">${PLAY}${label ? ` <span>${label}</span>` : ""}</button>` : "";
}

function drawPlaying() {
  document.querySelectorAll(".play-btn").forEach(b => {
    const on = !!playing && playing === `${viewedId}:${b.dataset.a}:${b.dataset.b}`;
    b.classList.toggle("on", on);
    b.firstChild.textContent = (on ? STOP : PLAY) + (b.childElementCount ? " " : "");
  });
}

function stopSound() {
  if (!playing) return;
  playing = null;
  player.pause();
  player.removeAttribute("src");
  player.load();
  drawPlaying();
}

async function playClip(id, a, b) {
  const key = `${id}:${a}:${b}`;
  if (playing === key) { stopSound(); return; }
  if (rec) { setStatus("녹음 중에는 소리를 틀 수 없어요."); return; }
  const url = `/api/recordings/${id}/audio?start=${Math.max(0, a - 0.15).toFixed(2)}&end=${(Number(b) + 0.2).toFixed(2)}`;
  playing = key;
  drawPlaying();
  player.src = url;
  try { await player.play(); }
  catch (e) {
    if (playing !== key || e.name === "AbortError") return;  // 다른 곳을 눌렀다
    stopSound();
    let why = e.message;
    try { const r = await fetch(url, { headers: { Range: "bytes=0-43" } }); if (!r.ok) why = (await r.json()).detail; } catch { /* 위의 이유 그대로 */ }
    setStatus("소리를 틀지 못했어요: " + why);
  }
}
player.addEventListener("ended", stopSound);
document.addEventListener("click", e => {
  const b = e.target.closest(".play-btn");
  if (!b) return;
  e.stopPropagation();
  e.preventDefault();
  playClip(viewedId, Number(b.dataset.a), Number(b.dataset.b));
}, true);

// ---------- 공통 ----------
const spkNums = data => [...new Set(data.lines.map(l => l.speaker))].sort((a, b) => a - b);
const spkName = (data, n) => (data.speaker_names || {})[n] || `화자 ${n}`;
const spkOptions = (data, cur) => spkNums(data).map(n => `<option value="${n}"${n === cur ? " selected" : ""}>${escapeHtml(spkName(data, n))}</option>`).join("")
  + `<option value="0">+ 새 화자</option>`;
// 요약 글의 "화자 N"은 요약을 만들 때의 번호다. 서버가 지금 이름으로 이어 준 표를 쓴다
const withNames = (data, t) => (t || "").replace(/화자 ?(\d+)/g, (m, n) => (data.summary_names || {})[n] || m);
const staleNote = data => (data.summary ? " 요약에도 반영하려면 '요약 다시 만들기'를 눌러 주세요." : "");

// 새 화자를 고르면 이름을 묻는다. 취소하면 null
function askNewName() {
  const name = prompt("새 화자의 이름 (모르면 비워 두세요)", "");
  return name === null ? null : name.trim();
}

// 바꾼 뒤에도 보던 줄이 제자리에 있게 그린다
function redraw(res) {
  const top = [...transcriptEl.querySelectorAll(".transcript-line")].find(e => e.getBoundingClientRect().bottom > 60);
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

// ---------- 화자 정리 칸 ----------
let spkPanel = null;  // {id, rev, data} 앞서 받은 내용 (다시 그릴 때 깜빡이지 않게)
const fmtSec = s => (s >= 60 ? `${Math.floor(s / 60)}분 ${Math.round(s % 60)}초` : `${Math.round(s)}초`);

async function loadSpeakerPanel(data) {
  const box = transcriptEl.querySelector(".spk-panel");
  if (spkPanel && spkPanel.id === data.id) drawSpeakerPanel(data, box);
  else box.innerHTML = `<div class="spk-card">화자마다 대표 발언을 고르는 중...</div>`;
  let d;
  try { d = await safeFetchJson(`/api/recordings/${data.id}/speakers`, undefined, 0); }
  catch (e) { if (box.isConnected) box.innerHTML = `<div class="spk-card">화자 정리 칸을 불러오지 못했어요: ${escapeHtml(e.message)}</div>`; return; }
  if (!box.isConnected || (d.rev && d.rev !== data.lines_rev)) return;  // 그 사이 화면이나 대화가 바뀌었다
  spkPanel = { id: data.id, ...d };
  if (box.contains(document.activeElement)) return;  // 벌써 이름을 적는 중이면 다시 그리지 않는다
  drawSpeakerPanel(data, box);
}

function drawSpeakerPanel(data, box) {
  const people = spkPanel.speakers.filter(p => data.lines.some(l => l.speaker === p.speaker));
  const names = data.speaker_names || {}, left = people.filter(p => !names[p.speaker]).length;
  const closed = localStorage.getItem("vn.spkClosed") === data.id;
  box.innerHTML = `<details class="spk-card"${closed ? "" : " open"}><summary>${left ? "화자를 확인해 주세요" : "화자 정리"}
      <span class="muted">${people.length}명${left ? ` · 이름 없는 화자 ${left}명` : " · 모두 이름을 붙였어요"}</span></summary>
    <div class="tc-note">${canListen ? "들어 보고 누구인지 이름을 적어 주세요." : "대표 발언을 보고 이름을 적어 주세요. 소리는 이 노트북에서 localhost 주소로 열었을 때만 들을 수 있어요."} 두 화자가 같은 사람이면 같은 이름을 적어 합쳐요.</div>
    ${people.map(p => `<div class="who-row" data-spk="${p.speaker}">
      <div class="avatar" style="background:${speakerColorByNum(p.speaker)}">${escapeHtml(names[p.speaker] ? names[p.speaker][0] : String(p.speaker))}</div>
      <div class="spk-body"><div class="spk-head"><input class="spk-input" maxlength="30" placeholder="화자 ${p.speaker}의 이름" aria-label="화자 ${p.speaker}의 이름" autocomplete="off" enterkeyhint="done" value="${escapeHtml(names[p.speaker] || "").replace(/"/g, "&quot;")}">
        <span class="muted">${fmtSec(p.sec)} 말함 · ${p.lines}줄</span></div><div class="spk-tips" hidden></div>
        ${p.samples.map(s => `<div class="spk-sample">${playBtn(s.start, s.end)}<button class="spk-go" data-i="${s.line}" title="대화에서 이 줄 보기"><span class="muted">${fmtClock(s.start)}</span> ${escapeHtml(s.text)}</button></div>`).join("")}</div></div>`).join("")}</details>`;
  box.querySelector("details").addEventListener("toggle", e => {
    if (e.target.open) localStorage.removeItem("vn.spkClosed"); else localStorage.setItem("vn.spkClosed", data.id);
  });
  box.querySelectorAll(".spk-go").forEach(b => b.addEventListener("click", () => showLine(Number(b.dataset.i))));
  box.querySelectorAll(".who-row").forEach(row => {
    const n = row.dataset.spk, inp = row.querySelector("input"), tips = row.querySelector(".spk-tips");
    const was = inp.value;
    let busy = false;
    const save = async v => {
      if (busy) return;
      busy = true;
      const ok = await saveName(data, n, v);
      busy = false;
      if (!ok && inp.isConnected) inp.value = was;
    };
    const drawTips = () => {
      const taken = Object.values(names), q = inp.value === was ? "" : inp.value.trim();
      const list = (spkPanel.suggest || []).filter(t => !taken.includes(t) && t.includes(q) && t !== q).slice(0, 8);
      tips.hidden = !list.length;
      tips.innerHTML = list.length ? `<span class="muted">추천</span>` + list.map(t => `<button>${escapeHtml(t)}</button>`).join("") : "";
      tips.querySelectorAll("button").forEach(b => {
        b.addEventListener("pointerdown", e => e.preventDefault());  // 칸에서 초점이 빠지며 먼저 저장되지 않게
        b.addEventListener("click", () => { inp.value = b.textContent; save(b.textContent); });
      });
    };
    inp.addEventListener("focus", drawTips);
    inp.addEventListener("input", drawTips);
    inp.addEventListener("blur", () => { tips.hidden = true; });
    inp.addEventListener("change", () => save(inp.value));
    inp.addEventListener("keydown", e => { if (e.isComposing) return; if (e.key === "Enter") inp.blur(); else if (e.key === "Escape") { inp.value = was; inp.blur(); } });
  });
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
    ${n && !picking.range ? `<button class="btn btn-ghost pk-range">여기부터 여기까지</button>
      <label>화자를 <select class="pk-spk"><option value="" selected>고르기</option>${spkOptions(data)}</select></label>` : ""}
    <button class="btn btn-ghost pk-cancel">취소</button>`;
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
    <div class="le-btns"><button class="btn btn-primary sp-go" disabled>나누기</button><button class="btn btn-ghost sp-cancel">취소</button></div></div>`);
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
    if (!canListen) return;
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

function lineMenu(btn, data, i) {
  openMenu(btn, [
    { label: "두 줄로 나누기", run: () => openSplitter(data, i) },
    ...(i + 1 < data.lines.length ? [{ label: "아랫줄과 합치기", run: () => mergeNext(data, i) }] : []),
    { label: "여기부터 여러 줄 고르기", run: () => startPick(data, i, true) },
    { label: "글 고치기", run: () => openLineEditor(data, i) },
  ]);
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
  loadSpeakerPanel(data);
  transcriptEl.querySelector(".pick-btn").addEventListener("click", () => (picking ? stopPick() : startPick(data)));
  const ub = transcriptEl.querySelector(".undo-btn");
  if (ub) ub.addEventListener("click", () => undoChange(data));
  transcriptEl.querySelectorAll(".line-more").forEach(b => b.addEventListener("click", e => { e.stopPropagation(); lineMenu(b, data, Number(b.dataset.i)); }));
  transcriptEl.querySelectorAll(".name-btn").forEach(b => b.addEventListener("click", () => {
    const n = b.dataset.spk, name = prompt(`화자 ${n}의 이름 (비우면 지워요). 이 녹음의 화자 ${n} 줄 모두에 붙어요.`, (data.speaker_names || {})[n] || "");
    if (name !== null) saveName(data, n, name);
  }));
  transcriptEl.querySelectorAll(".line-spk").forEach(sel => {
    const i = Number(sel.dataset.i), was = data.lines[i].speaker;
    // 줄이 수백 개일 수 있어 목록은 누를 때 채운다
    const fill = () => { if (sel.childElementCount < 2) sel.innerHTML = spkOptions(data, was); };
    ["pointerdown", "focus", "mouseenter"].forEach(t => sel.addEventListener(t, fill));
    sel.addEventListener("change", async () => {
      const speaker = Number(sel.value), name = speaker ? "" : askNewName();
      if (name === null || !await setSpeakers(data, [i], speaker, name)) sel.value = String(was);
    });
  });
  if (picking) drawPick(data);
  drawPlaying();
}
document.addEventListener("keydown", e => { if (e.key === "Escape" && picking) stopPick(); });
