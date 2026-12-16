// 간략·상세 요약: 탭으로 오가며 보고, 항목을 눌러 그 자리에서 고치고 지우고 넣고 옮긴다.
// app.js 다음에 읽힌다 (app.js의 summaryEl·renderResult를 쓴다). 서버가 주는 data.summaries = {brief, detail}의 모양은 server/sumdoc.py에 적혀 있다.

const SUM_NAMES = { brief: "간략 요약", detail: "상세 요약" };
const SUM_LABELS = ["배경", "내용", "결론", "남은 문제"];
let sumTab = { id: null, kind: "brief" };
let sumEdit = null;  // 고치는 항목 {id, kind, rev, s(묶음), i(항목, -1이면 묶음 이름, -2면 제목, -3이면 짧은 요약), isNew, vals, start}
const summaryDirty = () => !!sumEdit && JSON.stringify(sumEdit.vals) !== sumEdit.start;
const hasSummary = data => !!(data.summaries && (data.summaries.brief || data.summaries.detail));

// 요약 글의 "화자 N"은 서버가 지금 번호로 맞춰 준다. 여기서는 이름만 입힌다 ("예전 화자 N"은 지금 누구인지 모르는 사람)
const withNames = (data, t) => (t || "").replace(/(예전 )?화자 ?(\d+)/g, (m, old, n) => (old ? m : (data.speaker_names || {})[n] || m));
const attr = t => escapeHtml(t || "").replace(/"/g, "&quot;");
const noBold = t => (t || "").replace(/\*\*(.+?)\*\*/g, "$1");

// renderResult가 부른다: 다른 녹음을 열면 간략부터, 요약이 새로 바뀌었으면 고치던 칸은 닫는다
function prepSummary(data) {
  const s = data.summaries || {};
  if (sumTab.id !== data.id) sumTab = { id: data.id, kind: s.brief || !s.detail ? "brief" : "detail" };
  if (pub && (pub.id !== data.id || (!pub.busy && pub.seen !== pubSeen(data)))) pub = null;  // 미리 본 글이 옛것이 됐다
  if (sumEdit && (sumEdit.id !== data.id || data.status !== "done" || !s[sumEdit.kind] || s[sumEdit.kind].rev !== sumEdit.rev)) sumEdit = null;
}

// ---------- 게시 ----------
// 나갈 글을 서버에서 받아 그대로 보여 주고, [보내기]를 누를 때만 서버가 .env에 정해 둔 곳으로 한 번 보낸다
let pub = null;  // {id, seen(열었을 때의 요약), to, kinds, kind, busy, error}
const pubSeen = data => JSON.stringify([data.title, data.speaker_names, Object.values(data.summaries || {}).map(s => [s.rev, s.published])]);
const fmtWhen = at => new Date(at).toLocaleString("ko-KR", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false });

function publishHtml() {
  if (!pub) return "";
  if (!pub.to) return `<div class="sum-behind pub-panel"><b>보낼 곳이 아직 없어요.</b> <span class="step-sub">정해지면 서버의 .env 파일에 PUBLISH_URL을 넣어 주세요. 그 전에는 아무것도 보내지 않아요.</span>
    <div class="step-row"><button class="btn pub-close">닫기</button></div></div>`;
  const { payload } = pub.kinds[pub.kind], done = viewedData.summaries[pub.kind].published;
  return `<div class="sum-behind pub-panel"><b>받는 곳: ${escapeHtml(pub.to)}</b>
    <div class="sum-fields">${Object.keys(pub.kinds).map(k => `<label><input type="radio" name="pub-kind" value="${k}"${k === pub.kind ? " checked" : ""}${pub.busy ? " disabled" : ""}>${SUM_NAMES[k]}</label>`).join("")}</div>
    <div class="step-sub">이 글이 나가요. 음성과 대화 내용은 보내지 않아요.</div>
    <pre class="pub-text">${escapeHtml(payload.text)}</pre>
    <details><summary>함께 나가는 값 전체 보기</summary><pre class="pub-text">${escapeHtml(JSON.stringify(payload, null, 2))}</pre></details>
    ${pub.error ? `<p class="error-text">${escapeHtml(pub.error)}</p>` : ""}
    ${done && !pub.error ? `<div class="step-sub">${fmtWhen(done.at)}에 ${escapeHtml(done.to)}(으)로 ${done.unknown ? "보냈지만 받았는지 확인하지 못했어요. 먼저 받는 곳을 확인해 주세요." : "이미 보냈어요."}</div>` : ""}
    <div class="step-row"><button class="btn btn-primary pub-send"${pub.busy ? " disabled" : ""}>${pub.busy ? "보내는 중..." : done ? "다시 보내기" : "보내기"}</button><button class="btn pub-close"${pub.busy ? " disabled" : ""}>닫기</button></div></div>`;
}

async function openPublish(data, error) {
  if (!dropSumEdit()) return;
  const want = pub && pub.id === data.id ? pub.kind : sumKind(data);
  await sentNotes();
  try {
    const d = await safeFetchJson(`/api/recordings/${data.id}/publish?tz=${new Date().getTimezoneOffset()}`, undefined, 0);
    if (viewedId !== data.id) return;
    const kind = !d.kinds || d.kinds[want] ? want : Object.keys(d.kinds)[0];
    pub = { id: data.id, seen: pubSeen(viewedData), to: d.to, kinds: d.kinds, kind, error };
    renderResult(viewedData);
    setResultView("summary");
    summaryCard.scrollTop = 0;
  } catch (e) { setStatus("게시할 수 없어요: " + e.message); }
}

async function sendPublish(data) {
  const p = pub;
  if (!p || p.busy) return;
  p.busy = true;
  p.error = "";
  renderResult(data);
  let error = "";
  try {
    const res = await safeFetchJson(`/api/recordings/${data.id}/publish`, { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ kind: p.kind, rev: p.kinds[p.kind].rev, tz: new Date().getTimezoneOffset() }) }, 0);
    error = res.publish_error ? res.publish_error.message : "";
    p.busy = false;
    if (viewedId !== data.id) return;
    if (!error) pub = null;
    renderResult(res);
    if (!error) { setStatus(`${SUM_NAMES[p.kind]}을 ${p.to}(으)로 보냈어요.`); return; }
    setStatus(error);
    await openPublish(res, error);  // 보낸 기록이 바뀌었으니 미리 보기도 새로 받는다
  } catch (e) {
    error = e instanceof TypeError || e.message === "일시적 연결 문제" ? "앱 서버의 답을 받지 못했어요. 보내졌는지 확인해 주세요." : e.message;
    p.busy = false;
    p.error = error;
    if (viewedId === data.id) { if (pub === p) renderResult(viewedData); setStatus(error); }
  }
}

// ---------- 그리기 ----------
function summaryHtml(data, locked) {
  const both = data.summaries, kind = sumTab.kind, s = both[kind];
  const tabs = `<div class="sum-head"><div class="seg" role="tablist">${Object.keys(SUM_NAMES).map(k =>
    `<button class="sum-tab${k === kind ? " active" : ""}" role="tab" aria-selected="${k === kind}" data-kind="${k}">${SUM_NAMES[k].slice(0, 2)}</button>`).join("")}</div>${s && !locked ? `<span class="sub">글을 누르면 바로 고쳐요</span>` : ""}</div>${locked ? "" : publishHtml()}`;
  if (!s) {
    const ask = kind === "detail" ? "아직 상세 요약이 없어요. 만들어도 지금 간략 요약은 바뀌지 않아요." : "아직 간략 요약이 없어요. 상세 요약에서 뽑아요.";
    return tabs + `<div class="empty-hint">${ask}</div>${locked ? "" : `<div class="step-row"><button class="btn btn-primary sum-make" data-what="${kind}">${SUM_NAMES[kind]} 만들기</button></div>`}`;
  }
  const info = s.info || {};
  const src = `<div class="summary-src">${[escapeHtml(info.label || ""), info.sec && `${Math.round(info.sec)}초`, s.edited && "직접 고침"].filter(Boolean).join(" · ")}</div>`;
  const p = s.published, sent = p ? `<div class="summary-src${p.unknown || p.changed ? " sum-warn" : ""}">${p.unknown ? "보내졌는지 확인이 필요해요" : "게시함"} · ${fmtWhen(p.at)} · ${escapeHtml(p.to)}${p.changed ? " · <b>게시한 뒤 바뀜</b>" : ""}</div>` : "";
  const behind = kind === "brief" && s.behind && !locked ? `<div class="sum-behind"><b>상세 요약이 바뀌었어요. 간략 요약도 다시 만들까요?</b>
    ${s.edited ? `<span class="step-sub">직접 고친 간략 요약은 새 요약으로 바뀌어요. 하나 보관하니 되돌릴 수 있어요.</span>` : ""}
    <div class="step-row"><button class="btn btn-primary sum-make" data-what="brief">간략 다시 만들기</button><button class="btn sum-asis">그대로 두기</button></div></div>` : "";
  return tabs + sent + behind + docHtml(data, s.doc, locked) + src;
}

// ⋯ 메뉴의 "요약 되돌리기": 보고 있는 탭의 요약에 할 수 있는 것
function summaryUndoItems(data) {
  const s = data.summaries[sumTab.kind];
  if (!s) return [];
  const go = (a, done) => sumAction(data, sumTab.kind, a, done);
  return [s.undo && { label: `바로 전으로 되돌리기 (${s.undo})`, run: () => go("undo", "바로 전으로 되돌렸어요.") },
    s.edited && { label: "처음 만든 요약으로", run: () => {
      if (confirm("직접 고친 것을 모두 빼고 처음 만든 요약으로 바꿀까요? '바로 전으로 되돌리기'로 돌아올 수 있어요.")) go("first", "처음 만든 요약으로 바꿨어요.");
    } },
    s.kept && { label: s.kept.edited ? "고쳤던 요약으로 바꾸기" : "다른 요약으로 바꾸기", run: () => go("kept", "보관해 둔 요약과 맞바꿨어요. 다시 누르면 돌아와요.") }].filter(Boolean);
}

// 머리글의 [복사]·[게시]. 보고 있는 탭에 요약이 없으면 있는 쪽을 쓴다
const sumKind = data => (data.summaries[sumTab.kind] ? sumTab.kind : Object.keys(SUM_NAMES).find(k => data.summaries[k]));
function showPublish(data) {
  setResultView("summary");
  summaryCard.scrollTop = 0;
  if (!pub) openPublish(data);
}
document.querySelector(".head-copy").addEventListener("click", e => { if (hasSummary(viewedData)) copySummary(e.currentTarget, viewedData, sumKind(viewedData)); });
document.querySelector(".head-pub").addEventListener("click", () => {
  if (pub && pub.busy) return;
  if (pub && colsEl.dataset.view === "summary") { pub = null; renderResult(viewedData); } else showPublish(viewedData);
});

function docHtml(data, doc, locked) {
  const inline = t => escapeHtml(withNames(data, t)).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>");
  const e = sumEdit, on = (s, i) => e && !locked && e.s === s && e.i === i;
  const tap = (s, i) => (locked ? "" : ` data-s="${s}" data-i="${i}" tabindex="0" role="button" title="눌러서 고치기"`);
  const out = [], title = withNames(data, doc.title);  // 회의 제목이 있으면 머리글에만 보인다
  if (on(0, -2)) out.push(editorHtml(data));
  else if (title) out.push(`<h2 class="sum-title"${data.title ? " hidden" : ""}${tap(0, -2)}>${escapeHtml(title)}</h2>`);
  if (on(0, -3)) out.push(editorHtml(data));
  else if (doc.lead) out.push(`<p class="sum-brief"${tap(0, -3)}>${inline(doc.lead)}</p>`);
  doc.sections.forEach((sec, s) => {
    const todo = sec.type === "todos";
    const head = on(s, -1) ? editorHtml(data) : sec.name ? `<div class="sum-h"${tap(s, -1)}>${escapeHtml(withNames(data, sec.name))}</div>` : "";
    const rows = sec.items.map((it, i) => {
      if (on(s, i) && !e.isNew) return `<li class="sum-editing">${editorHtml(data)}</li>`;
      const cls = [it.lv && "lv", it.p && "p", /^(없음|내용이 거의 없음)\.?$/.test(it.text) && "sum-none"].filter(Boolean).join(" ");
      const body = todo && !it.lv && !it.p
        ? `<span>${inline(it.text)}</span>${it.who ? `<span class="sum-who">${escapeHtml(withNames(data, it.who))}</span>` : ""}${it.due ? `<span class="sum-due">${escapeHtml(it.due)}</span>` : ""}`
        : `${it.label ? `<b class="sum-label">${it.label}</b> ` : ""}${inline(it.text)}`;
      return `<li class="${cls}"${tap(s, i)}>${body}</li>`;
    });
    if (e && !locked && e.s === s && e.isNew) rows.splice(e.i, 0, `<li class="sum-editing">${editorHtml(data)}</li>`);
    if (!rows.length) rows.push(`<li class="sum-none p">없음</li>`);
    out.push(`<div class="sum-sec ${sec.type === "todos" ? "todo" : sec.type}">${head}<ul>${rows.join("")}</ul>
      ${locked ? "" : `<button class="sum-add" data-s="${s}">+ ${todo ? "할 일" : "항목"} 넣기</button>`}</div>`);
  });
  return out.join("");
}

function editorHtml(data) {
  const e = sumEdit, v = e.vals, sec = viewedData.summaries[e.kind].doc.sections[e.s];
  const item = e.i >= 0, count = item ? sec.items.length : 0;
  let who = "";
  if (v.who != null) {
    const names = (data.lines || []).length ? spkNums(data).map(n => [`화자 ${n}`, spkName(data, n)]) : [];
    const known = v.free ? null : names.find(([k, n]) => k === v.who || n === v.who);
    if (!v.free && v.who && !known) names.push([v.who, withNames(data, v.who)]);
    const cur = v.free ? "*" : known ? known[0] : v.who;
    who = `<div class="sum-fields"><label>담당 <select class="se-who"><option value="">없음</option>${names.map(([k, n]) =>
      `<option value="${attr(k)}"${k === cur ? " selected" : ""}>${escapeHtml(n)}</option>`).join("")}<option value="*"${cur === "*" ? " selected" : ""}>직접 적기</option></select></label>
      ${v.free ? `<input class="se-free" maxlength="40" placeholder="담당자" aria-label="담당자 직접 적기" value="${attr(v.who)}">` : ""}
      <label>기한 <input class="se-due" maxlength="40" placeholder="없음" value="${attr(v.due)}"></label></div>`;
  }
  const label = v.label == null ? "" : `<div class="sum-fields"><label>종류 <select class="se-label">${["", ...SUM_LABELS].map(l =>
    `<option value="${l}"${l === v.label ? " selected" : ""}>${l || "없음"}</option>`).join("")}</select></label></div>`;
  return `<div class="sum-editor"><textarea class="se-text" rows="1" aria-label="내용">${escapeHtml(v.text)}</textarea>${who}${label}
    <div class="le-btns"><button class="btn btn-primary se-save">저장</button><button class="btn se-cancel">취소</button>
    ${item && !e.isNew ? `<button class="btn se-up" title="위로" aria-label="위로 옮기기"${e.i ? "" : " disabled"}>↑</button><button class="btn se-down" title="아래로" aria-label="아래로 옮기기"${e.i < count - 1 ? "" : " disabled"}>↓</button>` : ""}
    ${(item && !e.isNew) || e.i === -3 ? `<button class="btn danger se-del">지우기</button>` : ""}</div></div>`;
}

// ---------- 고치기 ----------
function dropSumEdit() {
  if (summaryDirty() && !confirm("고치던 요약을 저장하지 않았어요. 저장하지 않고 계속할까요?")) return false;
  sumEdit = null;
  return true;
}

function openSumEdit(data, s, i, isNew) {
  if (!dropSumEdit()) return;
  const cur = data.summaries[sumTab.kind], sec = cur.doc.sections[s];
  const it = isNew ? { text: "", ...(sec.type === "todos" ? { who: "", due: "" } : sec.type === "topic" ? { label: "내용" } : {}) }
    : i >= 0 ? sec.items[i] : { text: i === -1 ? sec.name : i === -2 ? cur.doc.title : cur.doc.lead };
  const vals = { text: noBold(withNames(data, it.text)),
    ...(i >= 0 && sec.type === "todos" && !it.lv && !it.p ? { who: it.who || "", due: it.due || "" } : {}),
    ...(i >= 0 && sec.type === "topic" ? { label: it.label || "" } : {}) };
  sumEdit = { id: data.id, kind: sumTab.kind, rev: cur.rev, s, i, isNew: !!isNew, vals, start: JSON.stringify(vals) };
  renderResult(data);
  const ta = summaryEl.querySelector(".se-text");
  if (ta) { ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length); }
}

// 칸에 적은 것을 문서에 넣는다. 손대지 않은 글은 원래 글("화자 N", 굵은 글씨) 그대로 두어 나중에 바꾼 이름도 따라간다
function applySumEdit(data, doc) {
  const e = sumEdit, v = e.vals, was = JSON.parse(e.start), text = v.text.replace(/\s+/g, " ").trim();
  const keep = v.text === was.text;
  if (e.i === -1) { if (!keep && text) doc.sections[e.s].name = text; return; }
  if (e.i === -2) { if (!keep) doc.title = text; return; }
  if (e.i === -3) { if (!keep) doc.lead = text; return; }
  const items = doc.sections[e.s].items, it = e.isNew ? {} : items[e.i];
  if (!keep || e.isNew) it.text = text;
  if (v.who != null) { it.who = v.who.trim(); it.due = v.due.trim(); }
  if (v.label != null) { if (v.label) it.label = v.label; else delete it.label; }
  if (e.isNew) { if (text) items.splice(e.i, 0, it); }
  else if (!text) items.splice(e.i, 1);
}

async function saveSum(data, label, change, after) {
  const e = sumEdit, cur = data.summaries[e.kind], doc = JSON.parse(JSON.stringify(cur.doc));
  change(doc);
  summaryEl.querySelectorAll(".sum-editor button").forEach(b => { b.disabled = true; });
  try {
    const res = await safeFetchJson(`/api/recordings/${data.id}/summary/${e.kind}`,
      { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ doc, rev: cur.rev, label }) }, 0);
    sumEdit = null;
    loadHistory();
    if (viewedId !== data.id) return;
    renderResult(res);
    if (after != null) openSumEdit(res, e.s, after);
    setStatus("요약을 저장했어요." + (e.kind === "detail" && res.summaries.brief && res.summaries.brief.behind ? " 간략 요약도 다시 만들지 '간략' 탭에서 물어봐요." : ""));
  } catch (err) {
    setStatus("요약 저장 실패: " + err.message);
    summaryEl.querySelectorAll(".sum-editor button").forEach(b => { b.disabled = false; });
  }
}

async function sumAction(data, kind, action, done) {
  if (!dropSumEdit()) return;
  try {
    const res = await safeFetchJson(`/api/recordings/${data.id}/summary/${kind}/${action}`, { method: "POST" }, 0);
    loadHistory();
    if (viewedId !== data.id) return;
    renderResult(res);
    setStatus(done);
  } catch (e) { setStatus("바꾸지 못했어요: " + e.message); }
}

summaryEl.addEventListener("input", e => {
  if (e.target.name === "pub-kind" && pub) { pub.kind = e.target.value; pub.error = ""; renderResult(viewedData); return; }
  if (!sumEdit) return;
  const c = e.target.classList, v = sumEdit.vals;
  if (c.contains("se-text")) { v.text = e.target.value; autoGrow(e.target); }
  else if (c.contains("se-due")) v.due = e.target.value;
  else if (c.contains("se-free")) v.who = e.target.value;
  else if (c.contains("se-label")) v.label = e.target.value;
  else if (c.contains("se-who")) {
    v.free = e.target.value === "*";
    v.who = v.free ? "" : e.target.value;
    if (!v.free) delete v.free;
    renderResult(viewedData);
    const next = summaryEl.querySelector(v.free ? ".se-free" : ".se-who");
    if (next) next.focus();
  }
});
summaryEl.addEventListener("keydown", e => {
  if (e.isComposing) return;  // 한글을 조합하는 중
  if (e.key === "Escape" && e.target.closest(".sum-editor")) summaryEl.querySelector(".se-cancel").click();
  else if (e.key === "Enter" && e.target.closest(".sum-editor") && !e.target.closest("button, select")) { e.preventDefault(); summaryEl.querySelector(".se-save").click(); }
  else if ((e.key === "Enter" || e.key === " ") && e.target.matches("[data-i][role=button]")) { e.preventDefault(); e.target.click(); }
});
summaryEl.addEventListener("click", e => {
  const data = viewedData, b = e.target.closest("button"), has = c => b && b.classList.contains(c);
  if (!data || !data.summaries) return;
  if (has("pub-close")) { pub = null; renderResult(data); return; }
  if (has("pub-send")) { sendPublish(data); return; }
  if (has("sum-tab")) {
    if (b.dataset.kind === sumTab.kind || !dropSumEdit()) return;
    sumTab.kind = b.dataset.kind;
    renderResult(data);
    summaryEl.querySelector(".sum-tab.active").focus({ preventScroll: true });
  }
  else if (has("sum-make")) askSummary(data, b.dataset.what);
  else if (has("sum-asis")) sumAction(data, "brief", "asis", "간략 요약을 그대로 두었어요.");
  else if (has("sum-add")) openSumEdit(data, Number(b.dataset.s), data.summaries[sumTab.kind].doc.sections[b.dataset.s].items.length, true);
  else if (has("se-cancel")) { if (dropSumEdit()) renderResult(data); }
  else if (has("se-save")) {
    if (!summaryDirty()) { sumEdit = null; renderResult(data); return; }
    if (!sumEdit.vals.text.trim() && sumEdit.i >= 0 && !sumEdit.isNew && !confirm("글이 비었어요. 이 항목을 지울까요?")) return;
    saveSum(data, sumEdit.isNew ? "항목 넣기" : "고치기", doc => applySumEdit(data, doc));
  } else if (has("se-del")) saveSum(data, "지우기", doc => { if (sumEdit.i === -3) doc.lead = ""; else doc.sections[sumEdit.s].items.splice(sumEdit.i, 1); });
  else if (has("se-up") || has("se-down")) {
    if (!sumEdit.vals.text.trim()) return;
    const { s, i } = sumEdit, to = i + (has("se-up") ? -1 : 1);
    saveSum(data, "순서 바꾸기", doc => {
      applySumEdit(data, doc);
      const items = doc.sections[s].items;
      items.splice(to, 0, items.splice(i, 1)[0]);
    }, to);
  } else if (!b && !String(getSelection())) {  // 글을 긁어 고르는 중이면 열지 않는다
    const el = e.target.closest("[data-i][role=button]");
    if (el) openSumEdit(data, Number(el.dataset.s), Number(el.dataset.i));
  }
});

// ---------- 만들기·복사 ----------
function askSummary(data, what = "both") {
  const s = data.summaries || {};
  const gone = Object.keys(SUM_NAMES).filter(k => (what === "both" || what === k) && s[k] && s[k].edited).map(k => SUM_NAMES[k]);
  if (gone.length && !confirm(`직접 고친 ${gone.join("과 ")}은 새 요약으로 바뀌어요. 고친 요약은 하나 보관하니 되돌릴 수 있어요. 다시 만들까요?`)) return;
  if ((lineDirty() || summaryDirty()) && !confirm("저장하지 않은 글이 있어요. 저장하지 않고 요약을 만들까요?")) return;
  lineDraft = sumEdit = null;
  remakeSummary(data.id, what);
}

async function remakeSummary(id, what) {
  await sentNotes();
  try {
    await safeFetchJson(`/api/recordings/${id}/summary?what=${what}&tz=${new Date().getTimezoneOffset()}`, { method: "POST" }, 0);
    setStatus("요약하는 중...");
    loadHistory();
    pollRecording(id);
  } catch (e) { setStatus("요약 만들기 실패: " + e.message); }
}

// 보고 있는 탭의 요약을 서식 없는 칸(캘린더 등)에 붙이기 좋은 글로. 글은 서버(sumdoc.to_plain)가 만들고 제목만 지금 것을 붙인다
function summaryPlain(data, kind = sumTab.kind) {
  const s = data.summaries[kind], title = data.title || noBold(withNames(data, s.doc.title));
  return (title ? `[${title}]\n\n` : "") + s.plain;
}

async function copySummary(btn, data, kind) {
  const ok = await copyText(summaryPlain(data, kind));
  btn.textContent = ok ? "복사됨" : "복사 실패";
  setStatus(ok ? `${SUM_NAMES[kind]}을 복사했어요.` : "복사하지 못했어요. 이 브라우저가 클립보드를 막고 있어요. 요약 글을 직접 선택해 복사해 주세요.");
  clearTimeout(btn.resetTimer);
  btn.resetTimer = setTimeout(() => { btn.textContent = "복사"; }, 1800);
}
