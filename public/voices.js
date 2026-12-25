// 목소리 등록: 회의에서 고른 구간을 듣고 "누구의 목소리인지" 눌러 저장하고(이 맥에만), 회의의 화자를 그 목소리로 맞춘다.
// 확인 필요한 줄만 모아 듣고 이름을 고르는 창도 여기 있다. 등록과 맞추기는 이 노트북의 localhost에서만 된다 (server/voices.py).
// settings.js 다음에 읽힌다.

const vDlg = document.createElement("dialog");
vDlg.className = "vd";
document.body.appendChild(vDlg);
vDlg.addEventListener("close", () => { stopClip(); vNow = null; });
vDlg.addEventListener("click", e => { if (e.target === vDlg) vDlg.close(); });
let vNow = null;  // 지금 열린 창 {id, ...}. 닫거나 다른 창을 열면 바뀌어서, 늦게 온 답을 버린다
const UNKNOWN_VOICE = "모르는 목소리";

function vOpen(title, st) {
  stopSound();
  vNow = st;
  vDlg.innerHTML = `<div class="vd-head"><b>${title}</b><button class="btn vd-x" aria-label="닫기">닫기</button></div><div class="vd-body"></div><p class="vd-msg" role="status"></p>`;
  vDlg.querySelector(".vd-x").addEventListener("click", () => vDlg.close());
  if (!vDlg.open) vDlg.showModal();
  return vDlg.querySelector(".vd-body");
}
const vMsg = t => { const e = vDlg.querySelector(".vd-msg"); if (e) e.textContent = t || ""; };
const vOn = (q, f) => vDlg.querySelectorAll(q).forEach(b => b.addEventListener("click", () => f(b)));
const vPost = (id, path, body) => safeFetchJson(`/api/recordings/${id}/voices/${path}`, jsonReq("POST", body), 0);
// 목소리 특징을 뽑는 동안의 막대. 켜는 중·몇 %인지는 서버에 묻고(묶음이 끝날 때마다 늘어난다), 특징을 다 뽑은 뒤에는 rest를 보인다
const vBar = (id, kind, at, rest, opt) => busyBar(at, "준비하는 중", { ...opt,
  cancel: () => vPost(id, "cancel", { kind }),
  ask: async () => {
    const p = await safeFetchJson(`/api/recordings/${id}/voices/progress?kind=${kind}`, undefined, 0), at = p.sec == null ? undefined : Date.now() - p.sec * 1000;
    return p.stage === "waking" ? { text: "받아쓰기 프로그램을 켜는 중", at } : p.stage ? { text: "목소리를 살펴보는 중", pct: p.total ? pctOf(p.done, p.total) : null, at } : { text: rest };
  } });
const vLock = on => vDlg.querySelectorAll(".vd-body button, .vd-body input").forEach(b => { b.disabled = on; });

// 등록한 사람들 (이 노트북에서만 받는다). 회의 화면의 안내와 "텍스트 다시 만들기"가 본다
let voiceBook = null;
function takeBook(d) {
  voiceBook = { people: d.people, need: d.need, min_people: d.min_people };
  const host = transcriptEl.querySelector(".vnote-host");
  if (host && viewedData && viewedData.lines) { host.innerHTML = voiceNoteHtml(viewedData); bindVoiceNote(viewedData); }
  return d;
}
const getBook = async () => takeBook(await safeFetchJson("/api/voices", undefined, 0));
const readyVoices = () => voiceBook.people.filter(p => p.ready).length;
const fewVoices = () => !!voiceBook && readyVoices() < voiceBook.min_people;
// 이 회의에 온 것 같은데(화자 이름, 내용 칸에 적은 이름) 아직 충분히 등록하지 않은 사람
function missingNames(id, d, names = []) {
  const m = viewedData && viewedData.id === id ? viewedData : allItems.find(i => i.id === id) || {};
  const ready = d.people.filter(p => p.ready).map(p => p.name), some = d.people.filter(p => !p.ready).map(p => p.name);
  const came = [...Object.values(m.speaker_names || {}), ...names.filter(n => (m.note || "").includes(n)), ...some];
  return [...new Set(came)].filter(n => !new RegExp(`^${UNKNOWN_VOICE}( \\d+)?$`).test(n) && !ready.includes(n));
}
function missingVoices(id, d, names) {
  const left = missingNames(id, d, names);
  return left.length ? `<p class="vd-left">아직 다 등록하지 않은 사람: <b>${left.map(escapeHtml).join(", ")}</b>. 이 회의에 왔다면 마저 등록해야 다른 사람의 말로 붙지 않아요.</p>` : "";
}
const vSec = s => `${Math.floor(s)}초`;

// ---------- 등록: 듣고 이름 누르기 ----------
const vDay = iso => dayStamp(iso).replace(/ \d\d:\d\d$/, "");
// home: 모자란 사람을 찾으러 다른 회의로 건너왔을 때, 적용하려던 처음 회의 {id, title}
async function openEnroll(id, title, home = null) {
  if (home && home.id === id) home = null;
  const st = { id, title, home, last: null, names: [], more: "", elsewhere: [] };
  vOpen("목소리 등록", st).innerHTML = `<p>들려줄 구간을 고르는 중이에요. 창을 닫아도 계속하고, 다시 열면 이어서 보여요.</p>`;
  const ended = vBar(id, "open", vDlg.querySelector(".vd-body"), "들려줄 구간을 고르는 중");
  try {
    const d = await vPost(id, "open");
    ended();
    if (vNow !== st) return;
    st.names = d.suggest;
    st.elsewhere = d.elsewhere;
    drawEnroll(st, d);
  } catch (e) {
    ended();
    if (vNow !== st) return;
    vDlg.querySelector(".vd-body").innerHTML = `<p class="error-text">열지 못했어요: ${escapeHtml(e.message)}</p><div class="set-btns"><button class="btn vd-again">다시 열기</button></div>`;
    vOn(".vd-again", () => openEnroll(id, title, home));
  }
}
function drawEnroll(st, d, play = false) {
  takeBook(d);
  const c = d.clips[0], ready = d.people.filter(p => p.ready).length;
  const names = [...new Set([...d.people.map(p => p.name), ...st.names])];
  const to = st.home || { id: st.id, title: st.title }, left = missingNames(to.id, d, st.names), toName = st.home ? `${vDay(st.home.at)} 회의에` : "이 회의에";
  const few = st.few;
  st.few = ready < d.min_people;
  if (few && !st.few) {  // 방금 쓸 수 있게 됐다: 바로 이 회의에 적용할지 묻는다
    vDlg.querySelector(".vd-body").innerHTML = `<p><b>${ready}명의 목소리가 모였어요.</b> 이제 화자를 다시 맞출 수 있어요. 앞으로 텍스트를 만들 때도 이 목소리를 써요.</p>${missingVoices(to.id, d, st.names)}
      <div class="set-btns">${left.length ? `<button class="btn btn-primary vd-more">마저 등록하기</button><button class="btn btn-text vd-match">${toName} 적용하기</button>`
    : `<button class="btn btn-primary vd-match">${toName} 적용하기</button><button class="btn vd-more">더 등록하기</button>`}</div>`;
    vOn(".vd-match", () => openMatch(to.id, to.title, true));
    vOn(".vd-more", () => { vMsg(""); drawEnroll(st, d); });
    return;
  }
  // 모자란 사람의 말이 있을 만한 다른 회의. 이름표로 어림한 것이라 "수 있어요"라고만 적는다
  const other = st.elsewhere.filter(o => left.includes(o.name));
  const others = other.length ? `<div class="vd-other">${other.map((o, k) => `<div><span>${escapeHtml(o.name)} 님은 ${vDay(o.at)} 회의에서${o.more ? " 더 많이" : "도"} 말했을 수 있어요.</span><button class="btn vd-go-rec" data-k="${k}">그 회의에서 등록하기</button></div>`).join("")}</div>` : "";
  vDlg.querySelector(".vd-body").innerHTML = `<p class="sub">${escapeHtml(st.title)} · 한 사람의 목소리만 또렷하게 들릴 때만 이름을 눌러 주세요. 사람마다 ${d.need}초 넘게 모으면 돼요. 맞추려는 회의와 같은 회의실에서 녹음한 회의로 등록하면 더 잘 맞아요.</p>
    ${d.people.length ? `<div class="vd-people">${d.people.map(p => `<div><b>${escapeHtml(p.name)}</b><span class="vd-bar"><i style="width:${Math.min(100, p.sec / d.need * 100)}%"></i></span><span class="sub">${p.ready ? `${vSec(p.sec)} · 충분해요` : `${vSec(p.sec)} / ${d.need}초`}</span>${p.ready && st.more !== p.name && (d.hidden || {})[p.name] ? `<button class="btn btn-text vd-person" data-n="${attr(p.name)}" aria-label="${attr(p.name)} 더 등록하기">더 등록하기</button>` : ""}</div>`).join("")}</div>` : ""}
    ${st.more ? `<p>${escapeHtml(st.more)}의 목소리와 비슷한 구간이에요. <button class="btn btn-text vd-person" data-n="">모자란 사람 찾기로 돌아가기</button></p>` : !c ? "" : ready && left.length ? `<p class="sub">이미 다 모인 사람과 덜 닮은 말부터 들려줘요. 옆 회의 소리면 [모르겠어요]를 눌러 주세요.</p>` : ""}
    ${c ? `<div class="vd-clip"><button class="btn btn-primary play-btn" data-id="${st.id}" data-a="${c.start}" data-b="${c.end}" aria-label="이 구간 듣기">${PLAY} <span>듣기 (${Math.round(c.end - c.start)}초)</span></button><p>${escapeHtml(c.text)}</p>${c.short ? `<p class="vd-short">짧아서 확실할 때만 눌러 주세요.</p>` : ""}<span class="sub">${fmtClock(c.start)} · 남은 구간 ${d.clips.length}개</span></div>
    <div class="vd-names">${names.map(n => `<button class="btn vd-who">${escapeHtml(n)}</button>`).join("")}</div>
    <form class="who-form"><input maxlength="30" placeholder="목록에 없는 이름" aria-label="목록에 없는 이름" autocomplete="off" enterkeyhint="done"><button class="btn">이 이름으로</button></form>
    <div class="set-btns"><button class="btn vd-skip">섞였어요</button><button class="btn vd-skip">모르겠어요</button>${st.last ? `<button class="btn btn-text vd-undo">방금 누른 것 취소</button>` : ""}</div>`
    : `<p>${st.more ? "이 사람의 구간을 다 들려줬어요." : ready ? "이 회의에서 모자란 사람의 말로 보이는 구간을 다 들려줬어요." : "이 회의에서 더 들려줄 또렷한 구간이 없어요."}</p>${st.last ? `<div class="set-btns"><button class="btn btn-text vd-undo">방금 누른 것 취소</button></div>` : ""}`}
    ${others}
    ${ready >= d.min_people ? `<div class="vd-next">${missingVoices(to.id, d, st.names) || `<span class="sub">${ready}명을 등록했어요.</span>`}<button class="btn ${left.length ? "btn-text" : "btn-primary"} vd-match">${toName} 적용하기</button></div>`
      : `<p class="sub">${d.min_people}명 넘게 충분히 모여야 쓸 수 있어요.</p>`}`;
  const send = async (clip, body, keep) => {
    vLock(true);
    vMsg("");
    stopClip();
    try {
      const r = await vPost(st.id, "clip", { start: clip.start, end: clip.end, more: st.more, ...body });
      if (vNow !== st) return;
      if (r.ask) {
        vLock(false);
        if (confirm(`${r.ask}\n그래도 '${body.name}'의 목소리가 맞나요?\n아니면 취소를 누르고 다시 들어 보세요.`)) send(clip, { ...body, sure: true }, keep);
        return;
      }
      st.last = keep ? clip : null;
      if (body.name && !st.names.includes(body.name)) st.names.unshift(body.name);
      if (body.undo) r.clips = [clip, ...r.clips.filter(x => x.start !== clip.start)];  // 취소한 구간을 바로 다시 들려준다
      drawEnroll(st, r, true);
      if (body.name) vMsg(`'${body.name}'의 목소리로 저장했어요.`);
    } catch (e) { if (vNow === st) { vLock(false); vMsg("저장하지 못했어요: " + e.message); } }
  };
  vOn(".vd-who", b => send(c, { name: b.textContent }, true));
  vOn(".vd-skip", () => send(c, {}, true));
  vOn(".vd-undo", () => send(st.last, { undo: true }, false));
  vOn(".vd-match", () => openMatch(to.id, to.title, true));
  vOn(".vd-go-rec", b => {
    const o = other[Number(b.dataset.k)], i = allItems.find(x => x.id === o.rec), me = allItems.find(x => x.id === st.id);
    openEnroll(o.rec, i ? `${voiceTitle(i)} (${vDay(o.at)})` : vDay(o.at), st.home || { id: st.id, title: st.title, at: me ? me.created_at : "" });
  });
  vOn(".vd-person", async b => {
    vLock(true);
    vMsg("");
    stopClip();
    try {
      const r = await vPost(st.id, "more", { more: b.dataset.n });
      if (vNow !== st) return;
      st.more = b.dataset.n;
      drawEnroll(st, r);
    } catch (e) { if (vNow === st) { vLock(false); vMsg(e.message); } }
  });
  const form = vDlg.querySelector(".vd-body form");
  if (form) form.addEventListener("submit", e => { e.preventDefault(); const name = form.querySelector("input").value.trim().replace(/\s+/g, " "); if (name) send(c, { name }, true); });
  drawPlaying();
  if (play && c) playClip(st.id, c.start, c.end);
}

// ---------- 등록한 목소리로 다시 맞추기: 먼저 몇 줄이 바뀌는지 보여 준다 ----------
async function openMatch(id, title, now = false) {  // now: 온 사람 고르기를 기다리지 않고 바로 센다
  const st = { id }, body = vOpen("등록한 목소리로 다시 맞추기", st);
  let d;
  try { d = await getBook(); } catch (e) { body.innerHTML = `<p class="error-text">${escapeHtml(e.message)}</p>`; return; }
  if (vNow !== st) return;
  const ready = d.people.filter(p => p.ready), little = d.people.filter(p => !p.ready && p.sec >= d.little);
  const toEnroll = `<button class="btn vd-enroll">이 회의에서 목소리 등록하기</button>`;
  if (ready.length + little.length < d.min_people) {
    body.innerHTML = `<p>${d.need}초 넘게 등록한 사람이 ${d.min_people}명은 있어야 해요. 지금 ${ready.length}명이에요.</p><div class="set-btns">${toEnroll}</div>`;
  } else {
    const only = viewedData && viewedData.id === id && viewedData.voice_people;
    body.innerHTML = `<p class="sub">${escapeHtml(title)} · 줄마다 등록한 목소리와 견주어 화자를 다시 정해요. 직접 정한 줄과 직접 고친 글은 그대로 둬요.</p>
      <fieldset class="vd-ppl"><legend>이 회의에 온 사람 (아는 만큼 줄이면 더 잘 맞아요)</legend>${ready.map(p => `<label><input type="checkbox" value="${attr(p.name)}"${!only || only.includes(p.name) ? " checked" : ""}> ${escapeHtml(p.name)}</label>`).join("")}${little.map(p => `<label><input type="checkbox" class="vd-little" value="${attr(p.name)}"> ${escapeHtml(p.name)} <span class="sub">${vSec(p.sec)}뿐이에요. 넣으면 이 사람의 줄은 모두 '확인 필요'로 표시해요</span></label>`).join("")}</fieldset>
      ${missingVoices(id, d)}
      <div class="vd-result"></div><div class="set-btns"><button class="btn btn-primary vd-dry">얼마나 바뀌는지 보기</button>${toEnroll}</div>`;
  }
  vOn(".vd-enroll", () => openEnroll(id, title));
  const box = body.querySelector(".vd-result"), dry = body.querySelector(".vd-dry");
  if (!dry) return;
  const picked = () => { const on = [...body.querySelectorAll(".vd-ppl input:not(.vd-little):checked")].map(x => x.value); return on.length === ready.length ? [] : on; };
  body.querySelectorAll(".vd-ppl input").forEach(x => x.addEventListener("change", () => { box.innerHTML = ""; dry.hidden = false; }));
  const run = async really => {
    const people = picked(), few = [...body.querySelectorAll(".vd-little:checked")].map(x => x.value), rev = viewedData && viewedData.id === id ? viewedData.lines_rev : "";
    if (body.querySelectorAll(".vd-ppl input:checked").length < d.min_people) { vMsg(`${d.min_people}명 넘게 골라 주세요.`); return; }
    if (really && lineDirty()) { vMsg("고치던 글을 먼저 저장하거나 취소해 주세요."); return; }
    const left = missingNames(id, d).filter(n => !few.includes(n));
    if (really && left.length && !confirm(`아직 다 등록하지 않은 사람이 있어요: ${left.join(", ")}\n이 사람들의 말은 다른 사람에게 붙거나 '${UNKNOWN_VOICE}'로 묶여요. 그래도 바꿀까요? 바꾼 뒤에도 되돌릴 수 있어요.`)) return;
    vLock(true);
    vMsg(really ? "바꾸는 중이에요." : "몇 줄이 바뀌는지 세는 중이에요.");
    const ended = vBar(id, "match", really ? box.querySelector(".vd-go") : dry, "줄마다 맞추는 중", { after: true });
    try {
      const r = await vPost(id, "match", { people, little: few, rev, dry: !really });
      ended();
      if (really) {
        if (viewedId === id) redraw(r);
        if (r.status === "summarizing") pollRecording(id);
        loadHistory();
        setStatus(`등록한 목소리로 ${r.count.changed}줄의 화자를 바꿨어요. '되돌리기'로 돌아올 수 있어요.` + staleNote(r));
        if (vNow === st) vDlg.close();
        return;
      }
      if (vNow !== st) return;
      vLock(false);
      vMsg("");
      dry.hidden = true;
      box.innerHTML = `<p><b>${r.lines}줄 중 ${r.changed}줄</b>의 화자가 바뀌어요.</p><ul><li>확인 필요 ${r.unsure}줄 (두 사람과 비슷하거나 아주 짧은 말이에요)</li>${r.unknown ? `<li>${UNKNOWN_VOICE} ${r.unknown}줄</li>` : ""}<li>직접 정한 ${r.pins}줄은 그대로예요</li></ul>
        <table class="vd-talk"><tr><th>말한 시간</th><th>지금</th><th>바꾼 뒤</th></tr>${r.talk.map(([n, a, b]) => `<tr><td>${escapeHtml(n)}</td><td>${fmtSec(a)}</td><td>${fmtSec(b)}</td></tr>`).join("")}</table><button class="btn ${left.length ? "" : "btn-primary "}vd-go">이대로 바꾸기</button>`;
      box.querySelector(".vd-go").addEventListener("click", () => run(true));
    } catch (e) { ended(); if (vNow === st) { vLock(false); vMsg(e.message); } else if (really) setStatus("바꾸지 못했어요: " + e.message); }
  };
  dry.addEventListener("click", () => run(false));
  if (now) run(false);
}

// ---------- 확인 필요한 줄만 모아 보기 ----------
async function openUnsure(data) {
  const st = { id: data.id, skip: new Set(), names: [] };
  vOpen("확인 필요한 줄", st);
  if (canListen) try { st.names = (await safeFetchJson("/api/voices", undefined, 0)).people.filter(p => p.ready).map(p => p.name); } catch { /* 회의에 있는 사람만 보인다 */ }
  if (vNow === st) drawUnsure(st, data);
}
function drawUnsure(st, data, play = false) {
  const left = data.lines.map((l, i) => ({ l, i })).filter(x => x.l.unsure), todo = left.filter(x => !st.skip.has(x.l.start));
  const body = vDlg.querySelector(".vd-body");
  if (!todo.length) {
    body.innerHTML = `<p>${left.length ? `넘긴 ${left.length}줄이 남았어요.` : "확인할 줄이 없어요."}</p>${left.length ? `<div class="set-btns"><button class="btn vd-again">넘긴 줄 다시 보기</button></div>` : ""}`;
    vOn(".vd-again", () => { st.skip.clear(); drawUnsure(st, data); });
    return;
  }
  const { l, i } = todo[0], cur = spkName(data, l.speaker), who = new Map(spkNums(data).map(n => [spkName(data, n), n]));
  st.names.forEach(n => { if (!who.has(n)) who.set(n, 0); });
  const order = [...new Set([cur, l.unsure, ...who.keys()])].filter(n => who.has(n));
  const near = k => (data.lines[k] ? `<p class="sub">${escapeHtml(spkName(data, data.lines[k].speaker))}: ${escapeHtml(data.lines[k].text.slice(0, 80))}</p>` : "");
  body.innerHTML = `<p class="sub">${todo.length}줄 남았어요. 두 사람과 비슷하거나 아주 짧아서 틀렸을 수 있는 줄이에요.</p>
    ${near(i - 1)}<div class="vd-clip">${hasSound() ? `<button class="btn btn-primary play-btn" data-id="${st.id}" data-a="${l.start}" data-b="${l.end}" aria-label="이 줄 듣기">${PLAY} <span>듣기</span></button>` : ""}<p>${escapeHtml(l.text)}</p><span class="sub">${fmtClock(l.start)} · 지금 ${escapeHtml(cur)}</span></div>${near(i + 1)}
    <div class="vd-names">${order.map(n => `<button class="btn vd-who" data-n="${who.get(n)}" data-name="${attr(n)}">${escapeHtml(n)}${n === cur ? " 맞아요" : ""}</button>`).join("")}</div>
    <div class="set-btns"><button class="btn vd-pass">건너뛰기</button><button class="btn btn-text vd-see">대화에서 보기</button></div>`;
  vOn(".vd-who", async b => {
    if (lineDirty()) { vMsg("고치던 글을 먼저 저장하거나 취소해 주세요."); return; }
    vLock(true);
    stopClip();
    const n = Number(b.dataset.n);
    try {
      const r = await safeFetchJson(`/api/recordings/${st.id}/lines/speaker`, jsonReq("POST", { lines: [i], speaker: n, name: n ? "" : b.dataset.name, rev: data.lines_rev }), 0);
      if (viewedId === st.id) redraw(r);
      if (vNow !== st) return;
      vMsg("");
      drawUnsure(st, r, true);
    } catch (e) { if (vNow === st) { vLock(false); vMsg("바꾸지 못했어요: " + e.message); } }
  });
  vOn(".vd-pass", () => { stopClip(); st.skip.add(l.start); drawUnsure(st, data, true); });
  vOn(".vd-see", () => { vDlg.close(); setResultView("transcript"); showLine(i); });
  drawPlaying();
  if (play && hasSound()) playClip(st.id, l.start, l.end);
}

// 대화 위의 안내 (renderLines가 부른다). 등록 안내는 소리를 들을 수 있는 이 노트북에서만, 닫은 회의에는 다시 보이지 않는다
const VHINT = "vn.voicehint";
const closedHints = () => { try { return JSON.parse(localStorage.getItem(VHINT)) || []; } catch { return []; } };
const voiceNote = data => `<div class="vnote-host">${voiceNoteHtml(data)}</div>`;
function voiceNoteHtml(data) {
  const n = data.lines.filter(l => l.unsure).length, m = data.voice_match;
  if (m && m.error) return `<div class="vnote">등록한 목소리와 견주지 못해 예전 방식으로 화자를 나눴어요.${hasSound() ? ` <button class="btn vn-match">다시 맞추기</button>` : ""}</div>`;
  if (!n) {
    if ((m && m.people) || !voiceBook || !hasSound() || data.mode === "translate" || closedHints().includes(data.id)) return "";
    const left = fewVoices() ? [] : missingNames(data.id, voiceBook);
    return `<div class="vnote">${left.length ? `목소리를 마저 등록할 사람: ${left.map(escapeHtml).join(", ")} <button class="btn btn-primary vn-enroll">마저 등록하기</button><button class="btn btn-text vn-match">등록한 목소리로 다시 맞추기</button>` : fewVoices() ? `사람마다 목소리를 한 번 등록하면 화자를 더 잘 나눠요. <button class="btn btn-primary vn-enroll">목소리 등록하기</button>`
      : `등록한 ${readyVoices()}명의 목소리로 이 회의의 화자를 다시 나눌 수 있어요. <button class="btn btn-primary vn-match">등록한 목소리로 다시 맞추기</button>`}<button class="btn btn-text vn-close" aria-label="이 안내 닫기">닫기</button></div>`;
  }
  return `<div class="vnote">등록한 목소리로 맞췄어요. ${n}줄은 확인이 필요해요. <button class="btn vn-unsure">모아 보기</button></div>`;
}
const voiceTitle = d => d.title || dayStamp(d.created_at);
function bindVoiceNote(data) {
  const a = transcriptEl.querySelector(".vn-match"), b = transcriptEl.querySelector(".vn-unsure"), c = transcriptEl.querySelector(".vn-enroll"), x = transcriptEl.querySelector(".vn-close");
  if (c) c.addEventListener("click", () => openEnroll(data.id, voiceTitle(data)));
  if (x) x.addEventListener("click", () => {
    try { localStorage.setItem(VHINT, JSON.stringify([...closedHints(), data.id].slice(-200))); } catch { /* 이번만 */ }
    x.closest(".vnote").remove();
  });
  if (a) a.addEventListener("click", () => openMatch(data.id, voiceTitle(data)));
  if (b) b.addEventListener("click", () => openUnsure(data));
}

// ---------- 설정 → 기본: 등록한 목소리 ----------
async function drawVoices() {
  const box = $s(".vo-box");
  if (!box) return;
  let d;
  try { d = await getBook(); } catch (e) { box.innerHTML = `<p class="error-text">${escapeHtml(e.message)}</p>`; return; }
  if (!box.isConnected) return;
  const recs = allItems.filter(i => i.status === "done" && !i.deleted_at && !i.audio_deleted && i.mode !== "translate");
  const recName = id => { const i = allItems.find(x => x.id === id); return i ? voiceTitle(i) : ""; };
  const open = new Set([...box.querySelectorAll("details[open]")].map(x => x.dataset.name));
  box.innerHTML = `<p class="sub">회의에서 구간을 듣고 누구인지 눌러 두면, 텍스트를 만들 때 그 목소리로 화자를 정해요. 사람마다 ${d.need}초 넘게, ${d.min_people}명부터 쓸 수 있어요. 이 맥에만 저장하고 Claude·Codex를 비롯해 어디에도 보내지 않아요.</p>
    ${d.people.map(p => `<details class="vo-p" data-name="${attr(p.name)}"${open.has(p.name) ? " open" : ""}><summary><b>${escapeHtml(p.name)}</b> <span class="sub">${vSec(p.sec)} · ${p.ready ? "쓰고 있어요" : `${d.need}초가 안 돼 아직 쓰지 않아요`}${p.clips.some(c => c.odd) ? " · 확인할 구간이 있어요" : ""}</span></summary>
      ${p.clips.map(c => `<div class="srv"><div>${recName(c.rec) ? `<button class="play-btn" data-id="${c.rec}" data-a="${c.start}" data-b="${c.end}" aria-label="들어 보기">${PLAY}</button> ${escapeHtml(recName(c.rec))}` : "지운 회의"} <span class="sub">${fmtClock(c.start)}부터 ${Math.round(c.end - c.start)}초${c.odd ? " · 이 사람의 다른 구간과 많이 달라요. 다시 들어 보세요." : ""}</span></div>
        ${d.people.length > 1 ? `<select class="vo-move" data-id="${c.id}" aria-label="다른 사람으로 바꾸기"><option value="">사람 바꾸기</option>${d.people.filter(x => x !== p).map(x => `<option>${escapeHtml(x.name)}</option>`).join("")}</select>` : ""}<button class="btn vo-out" data-id="${c.id}">빼기</button></div>`).join("")}
      <div class="set-btns"><button class="btn vo-name" data-name="${attr(p.name)}">이름 바꾸기</button><button class="btn danger vo-del" data-name="${attr(p.name)}">${escapeHtml(p.name)} 지우기</button></div></details>`).join("") || `<p>아직 등록한 사람이 없어요.</p>`}
    ${recs.length ? `<div class="set-row"><select class="vo-rec" aria-label="목소리를 등록할 회의">${recs.map(i => `<option value="${i.id}">${escapeHtml(i.title ? `${i.title} (${dayStamp(i.created_at)})` : dayStamp(i.created_at))}</option>`).join("")}</select><button class="btn btn-primary vo-go">이 회의에서 등록하기</button></div><p class="sub">맞추려는 회의와 같은 회의실에서 녹음한 회의를 먼저 골라 주세요.</p>` : `<p class="sub">텍스트를 만든 회의가 있어야 등록할 수 있어요.</p>`}
    ${d.people.length ? `<div class="set-btns"><button class="btn danger vo-clear">모두 지우기</button></div>` : ""}`;
  const on = (q, f) => box.querySelectorAll(q).forEach(b => b.addEventListener(b.matches("select") ? "change" : "click", () => f(b)));
  const clip = (b, name, done) => { const form = new FormData(); form.append("name", name); setDo(b, () => safeFetchJson(`/api/voices/clips/${b.dataset.id}`, { method: "POST", body: form }, 0), done, drawVoices); };
  on(".vo-go", () => { const s = box.querySelector(".vo-rec"); openEnroll(s.value, s.selectedOptions[0].textContent); });
  on(".vo-move", b => { if (b.value) clip(b, b.value, `'${b.value}'의 목소리로 바꿨어요.`); });
  on(".vo-out", b => clip(b, "", "구간을 뺐어요."));
  on(".vo-name", b => { const to = prompt("새 이름", b.dataset.name); if (to && to.trim() && to.trim() !== b.dataset.name) setDo(b, () => safeFetchJson("/api/voices/rename", jsonReq("POST", { name: b.dataset.name, to }), 0), "이름을 바꿨어요. 이미 만든 회의의 이름은 그대로예요.", drawVoices); });
  on(".vo-del", b => { if (confirm(`'${b.dataset.name}'의 목소리를 지울까요? 되살릴 수 없어요. 회의의 이름은 그대로예요.`)) setDo(b, () => safeFetchJson("/api/voices?name=" + encodeURIComponent(b.dataset.name), { method: "DELETE" }, 0), "목소리를 지웠어요.", drawVoices); });
  on(".vo-clear", b => { if (confirm("등록한 목소리를 모두 지울까요? 되살릴 수 없어요. 회의의 이름과 글은 그대로예요.")) setDo(b, () => safeFetchJson("/api/voices", { method: "DELETE" }, 0), "모두 지웠어요.", drawVoices); });
  drawPlaying();
}
if (canListen) getBook().catch(() => { /* 안내만 보이지 않는다 */ });
vDlg.addEventListener("close", drawVoices);  // 설정에서 열었으면 모은 것을 다시 보인다
