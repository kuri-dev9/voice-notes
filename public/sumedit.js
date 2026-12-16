// 요약 전체 고치기: [수정]을 누르면 보고 있는 요약 전체가 한 장의 글처럼 열리고, [저장]할 때 한 번만 서버로 보낸다.
// summary.js 다음에 읽힌다. 글은 줄의 목록(lines)으로 들고 있고, 한 줄 안의 글자 넣고 빼기만 브라우저에 맡긴다.
// 줄 나누기·합치기·붙여 넣기·옮기기·실행 취소는 여기서 목록을 바꾼 뒤 다시 그린다 (브라우저가 줄의 종류나 담당·기한을 흩뜨리지 않게).
//
// 줄 = {k: title(요약이 지은 제목) | lead(짧은 요약) | h(묶음 제목) | li(항목) | lv(하위 항목) | p(문단),
//       t: 글, b: 글자마다 굵은지 "0"/"1", type(h: 묶음 종류), who, due, label, raw(처음 글, 손대지 않으면 이대로 저장), was(처음 보인 t+b)}

const KIND_NAMES = { li: "항목", lv: "하위 항목", p: "문단", h: "묶음 제목" };
const sameLine = L => JSON.stringify([L.k, L.t, L.b, L.type, L.who, L.due, L.label]);
const linesKey = lines => lines.filter(L => L.t.trim() || L.k === "h").map(sameLine).join("\n");
const summaryDirty = () => !!sumEdit && linesKey(sumEdit.lines) !== sumEdit.start;

function fromMd(md) {
  let t = "", b = "";
  String(md || "").split(/(\*\*.+?\*\*)/g).forEach(x => {
    const bold = /^\*\*.+\*\*$/.test(x), s = bold ? x.slice(2, -2) : x;
    t += s;
    b += (bold ? "1" : "0").repeat(s.length);
  });
  return { t, b };
}
const runs = L => [...L.b.matchAll(/0+|1+/g)].map(m => ({ bold: m[0][0] === "1", s: L.t.slice(m.index, m.index + m[0].length) }));
const toMd = L => runs(L).map(r => (r.bold && r.s.trim() ? r.s.replace(/^(\s*)([\s\S]*?)(\s*)$/, "$1**$2**$3") : r.s)).join("").replace(/\s+/g, " ").trim();
const slice = (L, x, y) => ({ t: L.t.slice(x, y), b: L.b.slice(x, y) });
const blank = L => ({ ...L, t: "", b: "", who: "", due: "", raw: null });
const guessType = name => (/할 일|액션 아이템/.test(name) ? "todos" : /결정/.test(name) ? "decisions" : /핵심/.test(name) ? "points" : "text");

function docLines(data, doc) {
  const line = (k, raw, more) => {
    const x = fromMd(withNames(data, raw));
    return { k, ...x, raw, was: x.t + x.b, who: "", due: "", ...more };
  };
  const out = [];
  if (!data.title && doc.title) out.push(line("title", doc.title));
  if (doc.lead) out.push(line("lead", doc.lead));
  doc.sections.forEach((s, n) => {
    if (s.name || n) out.push(line("h", s.name, { type: s.type }));
    s.items.forEach(it => out.push(line(it.p ? "p" : it.lv ? "lv" : "li", it.text, { who: it.who || "", due: it.due || "", label: it.label || "" })));
    if (!s.items.length) out.push(line("li", ""));
  });
  return out;
}

// 줄 목록 → 저장할 문서. 손대지 않은 글은 원래 글("화자 N") 그대로 두어 나중에 바꾼 이름도 따라간다
function linesDoc(data, lines, was) {
  const doc = { title: data.title ? was.title : "", lead: "", sections: [] };
  let sec = null;
  for (const L of lines) {
    let text = L.raw != null && L.t + L.b === L.was ? L.raw : toMd(L);
    if (L.k === "title") { doc.title = text; continue; }
    if (L.k === "lead") { doc.lead = [doc.lead, text].filter(Boolean).join(" "); continue; }
    if (L.k === "h") { sec = { type: L.type || guessType(L.t), name: noBold(text), items: [] }; doc.sections.push(sec); continue; }
    if (!text.trim()) continue;
    if (!sec) doc.sections.push(sec = { type: "text", name: "", items: [] });
    const it = { text, ...(L.k === "lv" ? { lv: 1 } : L.k === "p" ? { p: 1 } : {}) };
    const todo = sec.type === "todos" && L.k === "li";
    if (todo) { it.who = L.who.trim(); it.due = L.due.trim(); }
    else if (L.who || L.due) it.text += ` (${[withNames(data, L.who), L.due].filter(Boolean).join(", ")})`;  // 할 일이 아닌 자리로 옮겨도 담당·기한은 글로 남긴다
    if (L.label) { if (todo) it.text = `${L.label}: ${it.text}`; else it.label = L.label; }
    sec.items.push(it);
  }
  doc.sections = doc.sections.filter(s => s.name || s.items.length);
  return doc;
}

// ---------- 열고 닫기 ----------
function dropSumEdit() {
  if (summaryDirty() && !confirm("고치던 요약을 저장하지 않았어요. 저장하지 않고 계속할까요?")) return false;
  sumEdit = null;
  return true;
}

function openSumEdit(data) {
  const cur = data.summaries[sumTab.kind], lines = docLines(data, cur.doc);
  share = null;
  sumEdit = { id: data.id, kind: sumTab.kind, rev: cur.rev, doc: cur.doc, lines, start: linesKey(lines), hist: [], at: -1, cur: 0 };
  const root = sumEdit.root = document.createElement("div");
  root.className = "sum-edit";
  root.innerHTML = `<div class="sum-bar"><div class="sb-main"><button class="btn btn-primary se-save">저장</button><button class="btn se-cancel">취소</button><span class="sub">${SUM_NAMES[sumTab.kind]} 전체를 고치는 중</span></div>
    <div class="sb-note" role="status" hidden></div><div class="sb-tools" role="group" aria-label="지금 줄"></div></div>
    <div class="sum-paper" contenteditable="true" role="textbox" aria-multiline="true" aria-label="${SUM_NAMES[sumTab.kind]}" spellcheck="false"></div>`;
  sumEdit.el = root.querySelector(".sum-paper");
  bindPaper(sumEdit);
  drawPaper();
  snap("open");
  setResultView("summary");
  renderResult(data);
  sumEdit.el.focus({ preventScroll: true });
  setCaret({ n: 0, c: lines[0] ? lines[0].t.length : 0 });
  summaryCard.scrollTop = 0;
}

// renderResult가 화면을 다시 그린 뒤 부른다: 고치던 종이를 그대로 다시 꽂는다
function mountSumEdit() {
  const host = summaryEl.querySelector(".sum-ed-host");
  if (!host || !sumEdit) return;
  const had = sumEdit.focus;
  host.replaceWith(sumEdit.root);
  sumEdit.lines.forEach((_, n) => paintLine(n));  // 화자 이름이 바뀌었을 수 있다
  drawTools();
  drawConflict();
  if (had) { sumEdit.el.focus({ preventScroll: true }); setCaret(had.a, had.z); }
}

function drawConflict() {
  const e = sumEdit, box = e.root.querySelector(".sb-note");
  box.hidden = !e.conflict;
  e.root.querySelector(".se-save").disabled = !!e.conflict || !!e.busy;
  if (!e.conflict || box.childElementCount) return;
  box.innerHTML = `<b>다른 곳에서 이 요약이 먼저 바뀌었어요.</b> 덮어쓰지 않게 저장을 막았어요. 여기서 고친 글은 아직 그대로 있어요.
    <div class="step-row"><button class="btn sc-copy">고친 글 복사</button><button class="btn sc-new">고친 글 버리고 바뀐 요약 보기</button></div>`;
}

async function saveSumEdit() {
  const e = sumEdit, data = viewedData;
  if (!e || e.busy || e.conflict) return;
  readPaper();
  if (!summaryDirty()) { sumEdit = null; renderResult(data); return; }
  const doc = linesDoc(data, e.lines, e.doc);
  if (!doc.sections.some(s => s.items.length)) { setStatus("요약이 비었어요. 항목을 하나는 남겨 주세요."); return; }
  e.busy = true;
  drawConflict();
  try {
    const res = await safeFetchJson(`/api/recordings/${e.id}/summary/${e.kind}`,
      { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ doc, rev: e.rev, label: "전체 고치기" }) }, 0);
    if (sumEdit === e) sumEdit = null;
    loadHistory();
    if (viewedId !== e.id) return;
    renderResult(res);
    setStatus("요약을 저장했어요." + (e.kind === "detail" && res.summaries.brief && res.summaries.brief.behind ? " 간략 요약도 다시 만들지 '간략' 탭에서 물어봐요." : ""));
  } catch (err) {
    e.busy = false;
    if (/그 사이 요약이 바뀌었/.test(err.message)) e.conflict = true;
    if (sumEdit === e) drawConflict();
    setStatus(e.conflict ? "다른 곳에서 먼저 바뀌어서 저장하지 않았어요. 고친 글은 그대로 있어요." : "요약을 저장하지 못했어요: " + err.message);
  }
}

// ---------- 그리기 ----------
const lineType = n => { for (let i = n; i >= 0; i--) { const L = sumEdit.lines[i]; if (L.k === "h") return L.type || guessType(L.t); } return "text"; };
const lineHtmlOf = L => runs(L).map(r => (r.bold && L.k !== "h" && L.k !== "title" ? `<b>${escapeHtml(r.s)}</b>` : escapeHtml(r.s))).join("") || "<br>";

function paintLine(n) {
  const L = sumEdit.lines[n], el = sumEdit.el.children[n], next = sumEdit.lines[n + 1];
  if (!L || !el) return;
  const type = lineType(n), todo = type === "todos" && L.k === "li", card = L.k !== "title" && L.k !== "lead", prev = sumEdit.lines[n - 1];
  const top = card && (L.k === "h" || !prev || prev.k === "title" || prev.k === "lead"), bot = card && (!next || next.k === "h" || next.k === "title" || next.k === "lead");
  el.className = ["ln", "k-" + L.k, todo && "todo", card && "card", top && "top", bot && "bot", !L.t && "mt", n === sumEdit.cur && "cur"].filter(Boolean).join(" ");
  el.dataset.n = n;
  const tail = [withNames(viewedData, L.who), L.due].filter(Boolean).join(" · ");
  if (tail) el.dataset.tail = tail; else delete el.dataset.tail;
  el.dataset.pre = L.t ? (L.label ? L.label + " " : "") : { h: "묶음 제목", title: "제목", lead: "짧은 요약" }[L.k] || (todo ? "할 일" : "내용");
}
function drawPaper() {
  const e = sumEdit;
  if (!e.lines.length) e.lines = [{ k: "li", t: "", b: "", who: "", due: "" }];
  e.el.innerHTML = e.lines.map(L => `<div class="ln">${lineHtmlOf(L)}</div>`).join("");
  e.cur = Math.min(e.cur, e.lines.length - 1);
  e.lines.forEach((_, n) => paintLine(n));
}

// 지금 줄의 도구: 모양, 위·아래로, 할 일의 담당·기한, 주제의 종류
function drawTools() {
  const e = sumEdit, box = e.root.querySelector(".sb-tools"), L = e.lines[e.cur];
  if (!L || box.contains(document.activeElement) && document.activeElement.matches("input")) return;
  const type = lineType(e.cur), fixed = L.k === "title" || L.k === "lead";
  const opt = (v, t, cur) => `<option value="${attr(v)}"${v === cur ? " selected" : ""}>${escapeHtml(t)}</option>`;
  let more = "";
  if (type === "todos" && L.k === "li") {
    const names = (viewedData.lines || []).length ? spkNums(viewedData).map(n => [`화자 ${n}`, spkName(viewedData, n)]) : [];
    const known = names.find(([k, n]) => k === L.who || n === L.who);
    if (L.who && !known && !e.free) names.push([L.who, withNames(viewedData, L.who)]);
    const cur = e.free ? "*" : known ? known[0] : L.who;
    more = `<label>담당 <select class="t-who">${opt("", "없음", cur)}${names.map(([k, n]) => opt(k, n, cur)).join("")}${opt("*", "직접 적기", cur)}</select></label>
      ${e.free ? `<input class="t-free" maxlength="40" placeholder="담당자" aria-label="담당자 직접 적기" value="${attr(L.who)}">` : ""}
      <label>기한 <input class="t-due" maxlength="40" placeholder="없음" value="${attr(L.due)}"></label>`;
  } else if (type === "topic" && L.k !== "h" && !fixed) more = `<label>종류 <select class="t-label">${["", ...SUM_LABELS].map(l => opt(l, l || "없음", L.label || "")).join("")}</select></label>`;
  box.innerHTML = `${fixed ? `<span class="sub">${L.k === "title" ? "제목" : "짧은 요약"}</span>` : `<label>줄 모양 <select class="t-kind">${Object.entries(KIND_NAMES).map(([k, t]) => opt(k, k === "li" && type === "todos" ? "할 일" : t, L.k)).join("")}</select></label>
    <button class="btn t-up" title="이 줄을 위로 (Alt+↑)" aria-label="이 줄을 위로"${e.cur ? "" : " disabled"}>↑</button><button class="btn t-down" title="이 줄을 아래로 (Alt+↓)" aria-label="이 줄을 아래로"${e.cur < e.lines.length - 1 ? "" : " disabled"}>↓</button>`}${more}`;
}
function setCur(n) {
  const e = sumEdit, was = e.cur;
  if (n === was) return;
  e.cur = n;
  e.free = false;
  paintLine(was);
  paintLine(n);
  drawTools();
}

// ---------- 글과 자리 읽기 ----------
function readLine(el) {
  let t = "", b = "";
  const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
  while (w.nextNode()) {
    const s = w.currentNode.data.replace(/[​﻿]/g, "").replace(/[ \n\r\t]/g, " ");
    let bold = false;
    for (let p = w.currentNode.parentElement; p && p !== el; p = p.parentElement) if (/^(B|STRONG)$/.test(p.tagName) || Number(p.style.fontWeight) >= 600 || p.style.fontWeight === "bold") bold = true;
    t += s;
    b += (bold ? "1" : "0").repeat(s.length);
  }
  return { t, b };
}
// 화면의 글을 목록에 옮긴다. 브라우저가 모양을 흩뜨렸으면(줄이 늘거나 줄거나 모르는 태그) 다시 그린다
function readPaper() {
  const e = sumEdit, kids = [...e.el.childNodes], seen = new Set();
  let odd = kids.length !== e.lines.length;
  const lines = kids.map(el => {
    const n = el.dataset ? Number(el.dataset.n) : NaN, base = e.lines[n];
    const x = el.nodeType === 1 ? readLine(el) : { t: el.data || "", b: "0".repeat((el.data || "").length) };
    if (!base || seen.has(n) || (el.querySelector && el.querySelector(":not(b):not(br)"))) odd = true;
    const L = base && !seen.has(n) ? { ...base, ...x } : { ...blank(base || { k: "li" }), ...x };
    if (L.k === "h" || L.k === "title") L.b = "0".repeat(L.t.length);
    seen.add(n);
    return L;
  });
  const at = odd ? getSel() : null;
  e.lines = lines;
  if (odd) { drawPaper(); if (at) setCaret(at.a, at.z); }
}
function posOf(node, off) {
  const e = sumEdit, kids = [...e.el.children];
  if (node === e.el) return off < kids.length ? { n: off, c: 0 } : { n: kids.length - 1, c: readLine(kids[kids.length - 1]).t.length };
  let el = node;
  while (el && el.parentNode !== e.el) el = el.parentNode;
  if (!el) return null;
  const r = document.createRange();
  r.setStart(el, 0);
  r.setEnd(node, off);
  return { n: Math.max(0, kids.indexOf(el)), c: r.toString().length };
}
function getSel() {
  const s = getSelection();
  if (!sumEdit || !s.rangeCount || !sumEdit.el.contains(s.anchorNode)) return null;
  const r = s.getRangeAt(0), a = posOf(r.startContainer, r.startOffset), z = posOf(r.endContainer, r.endOffset);
  return a && z ? { a, z } : null;
}
function setCaret(a, z = a) {
  const at = ({ n, c }) => {
    const el = sumEdit.el.children[Math.min(n, sumEdit.el.children.length - 1)], w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    let last = null;
    while (w.nextNode()) { last = w.currentNode; if (c <= last.length) return [last, c]; c -= last.length; }
    return last ? [last, last.length] : [el, 0];
  };
  const [p, i] = at(a), [q, j] = at(z);
  getSelection().setBaseAndExtent(p, i, q, j);
  setCur(Math.min(z.n, sumEdit.lines.length - 1));
}

// ---------- 실행 취소 ----------
function snap(kind) {
  const e = sumEdit, now = Date.now(), top = e.hist[e.at], s = { lines: e.lines.map(L => ({ ...L })), sel: getSel(), kind, when: now };
  if (kind === "type" && top && top.kind === "type" && now - top.when < 700) { e.hist[e.at] = s; e.hist.length = e.at + 1; return; }
  e.hist.length = e.at + 1;
  e.hist.push(s);
  if (e.hist.length > 200) e.hist.shift();
  e.at = e.hist.length - 1;
}
const keepSel = sel => { const top = sumEdit.hist[sumEdit.at]; if (top && sel) top.sel = sel; };  // 바꾸기 직전의 커서 자리. 실행 취소하면 여기로 온다
function timeTravel(step) {
  const e = sumEdit, s = e.hist[e.at + step];
  if (!s) return;
  e.at += step;
  e.lines = s.lines.map(L => ({ ...L }));
  drawPaper();
  const sel = s.sel || { a: { n: 0, c: 0 } };
  setCaret(sel.a, sel.z);
  drawTools();
}

// ---------- 줄 바꾸기 ----------
function commit(a, z) {  // 목록을 바꾼 뒤: 그리고, 자리를 잡고, 실행 취소에 남긴다
  drawPaper();
  setCaret(a, z);
  drawTools();
  snap("edit");
  sumEdit.el.children[sumEdit.cur]?.scrollIntoView({ block: "nearest" });
}
const joinText = (A, Z) => ({ t: A.t + Z.t, b: A.b + Z.b });
// 두 줄을 하나로. 담당·기한은 남은 쪽에 옮기고, 둘 다 있으면 뒤의 것은 글로 남긴다
function mergeLines(A, Z) {
  const base = A.t ? A : Z.t || Z.k !== "h" ? { ...Z, who: Z.who || A.who, due: Z.due || A.due } : A;
  const out = { ...base, ...joinText(A, Z) };
  if (A.t) {
    const left = [A.who && Z.who && Z.who !== A.who && withNames(viewedData, Z.who), A.due && Z.due && Z.due !== A.due && Z.due].filter(Boolean).join(", ");
    out.who = A.who || Z.who;
    out.due = A.due || Z.due;
    if (left) { out.t += ` (${left})`; out.b += "0".repeat(left.length + 3); }
  }
  return out;
}
function removeRange({ a, z }) {  // 고른 글을 지우고 커서 자리를 준다 (그리지는 않는다)
  const ls = sumEdit.lines, A = ls[a.n], Z = ls[z.n];
  if (a.n === z.n) { ls[a.n] = { ...A, ...joinText(slice(A, 0, a.c), slice(A, z.c)) }; return a; }
  if (!a.c && !z.c && A.t) { ls.splice(a.n, z.n - a.n, blank(A)); return a; }  // 줄을 통째로 골랐다: 다음 줄은 건드리지 않는다
  const L = { ...A, ...slice(A, 0, a.c) }, R = { ...Z, ...slice(Z, z.c) };
  ls.splice(a.n, z.n - a.n + 1, !L.t && R.t ? R : !R.t ? (L.t ? L : blank(A)) : mergeLines(L, R));
  return a;
}
function typeText(at, text, bold) {
  const L = sumEdit.lines[at.n], l = slice(L, 0, at.c), r = slice(L, at.c), b = bold ?? (l.b.slice(-1) || "0");
  sumEdit.lines[at.n] = { ...L, t: l.t + text + r.t, b: l.b + b.repeat(text.length) + r.b };
  return { n: at.n, c: at.c + text.length };
}
function splitLine(sel) {
  const at = removeRange(sel), ls = sumEdit.lines, L = ls[at.n], next = { h: "li", title: "p", lead: "p" }[L.k] || L.k;
  if (!at.c && L.t) { ls.splice(at.n, 0, { ...blank(L), k: next, type: undefined }); commit({ n: at.n + 1, c: 0 }); return; }
  ls.splice(at.n, 1, { ...L, ...slice(L, 0, at.c) }, { ...blank(L), ...slice(L, at.c), k: next, type: undefined });
  commit({ n: at.n + 1, c: 0 });
}
function moveLine(d) {
  const e = sumEdit, n = e.cur, to = n + d, ls = e.lines, sel = getSel();
  keepSel(sel);
  if (to < 0 || to >= ls.length || /^(title|lead)$/.test(ls[n].k) || /^(title|lead)$/.test(ls[to].k)) return;
  ls.splice(to, 0, ls.splice(n, 1)[0]);
  const c = sel ? sel.z.c : ls[to].t.length;
  e.cur = to;
  commit({ n: to, c });
}
function toggleBold({ a, z }) {
  const ls = sumEdit.lines, parts = [];
  for (let n = a.n; n <= z.n; n++) if (!/^(h|title)$/.test(ls[n].k)) parts.push([n, n === a.n ? a.c : 0, n === z.n ? z.c : ls[n].t.length]);
  const on = parts.some(([n, x, y]) => ls[n].b.slice(x, y).includes("0")) ? "1" : "0";
  parts.forEach(([n, x, y]) => { ls[n] = { ...ls[n], b: ls[n].b.slice(0, x) + on.repeat(y - x) + ls[n].b.slice(y) }; });
  commit(a, z);
}
// 붙여 넣기. whole: 줄을 통째로 오리거나 복사한 것이라 담당·기한까지 그대로 끼운다
function insertLines(sel, rows, whole) {
  const at = removeRange(sel), ls = sumEdit.lines, L = ls[at.n];
  if (!rows.length) { commit(at); return; }
  if (whole || (!L.t && rows.length > 1)) {
    const put = rows.map(r => (whole ? { ...r } : { ...blank(L), ...r }));
    const n = !L.t ? at.n : at.c ? at.n + 1 : at.n;
    ls.splice(n, L.t ? 0 : 1, ...put);
    commit({ n: n + put.length - 1, c: put[put.length - 1].t.length });
    return;
  }
  const l = slice(L, 0, at.c), r = slice(L, at.c), next = { h: "li", title: "p", lead: "p" }[L.k] || L.k;
  const put = rows.map((x, i) => ({ ...(i ? { ...blank(L), k: next, type: undefined } : L), t: x.t, b: x.b }));
  Object.assign(put[0], joinText(l, put[0]));
  const last = put[put.length - 1], c = last.t.length;
  Object.assign(last, joinText(last, r));
  ls.splice(at.n, 1, ...put);
  commit({ n: at.n + put.length - 1, c });
}

function bindPaper(e) {
  const el = e.el, multi = s => s && s.a.n !== s.z.n, flat = s => s && s.a.n === s.z.n && s.a.c === s.z.c;
  el.addEventListener("beforeinput", ev => {
    const type = ev.inputType;
    if (ev.isComposing || /Composition/.test(type)) return;  // 한글을 조합하는 중에는 건드리지 않는다
    const stop = () => { ev.preventDefault(); readPaper(); };
    const sel = getSel();
    if (!sel) return;
    if (!/^history/.test(type)) keepSel(sel);
    if (/^insert(Paragraph|LineBreak)$/.test(type)) { stop(); splitLine(getSel()); }
    else if (type === "historyUndo" || type === "historyRedo") { ev.preventDefault(); timeTravel(type === "historyUndo" ? -1 : 1); }
    else if (type === "formatBold") { stop(); if (!flat(sel)) toggleBold(sel); }
    else if (/^format|^insertFrom|^delete(ByCut|ByDrag)|List$|HorizontalRule|Link/.test(type)) ev.preventDefault();  // 붙여 넣기와 오리기는 아래에서 한다
    else if (/^delete/.test(type)) {
      const back = !/Forward/.test(type), n = sel.a.n;
      if (multi(sel)) { stop(); commit(removeRange(sel)); }
      else if (flat(sel) && back && !sel.a.c) { stop(); if (n) { const c = e.lines[n - 1].t.length; e.lines.splice(n - 1, 2, mergeLines(e.lines[n - 1], e.lines[n])); commit({ n: n - 1, c }); } }
      else if (flat(sel) && !back && sel.a.c >= e.lines[n].t.length) { stop(); if (n < e.lines.length - 1) { e.lines.splice(n, 2, mergeLines(e.lines[n], e.lines[n + 1])); commit(sel.a); } }
    } else if (multi(sel)) { stop(); commit(typeText(removeRange(sel), ev.data || "")); }
  });
  const typed = () => { if (sumEdit !== e) return; readPaper(); paintLine(e.cur); snap("type"); };
  el.addEventListener("input", ev => { if (!ev.isComposing) typed(); });
  el.addEventListener("compositionend", typed);
  el.addEventListener("keydown", ev => {
    const mod = ev.metaKey || ev.ctrlKey, key = ev.key.toLowerCase();
    if ((ev.keyCode === 229 || ev.isComposing)) { const s = getSel(); if (!ev.isComposing && multi(s)) { readPaper(); commit(removeRange(s)); } return; }  // 여러 줄을 고른 채 한글을 치기 시작했다
    if (mod && key === "s") { ev.preventDefault(); saveSumEdit(); }
    else if (mod && key === "z") { ev.preventDefault(); timeTravel(ev.shiftKey ? 1 : -1); }
    else if (mod && key === "y") { ev.preventDefault(); timeTravel(1); }
    else if (ev.altKey && (ev.key === "ArrowUp" || ev.key === "ArrowDown")) { ev.preventDefault(); readPaper(); moveLine(ev.key === "ArrowUp" ? -1 : 1); }
  });
  const take = ev => {
    const s = getSel();
    if (!s || flat(s)) return null;
    ev.preventDefault();
    readPaper();
    const rows = e.lines.slice(s.a.n, s.z.n + 1).map((L, i, all) => ({ ...L, ...slice(L, i ? 0 : s.a.c, i === all.length - 1 ? s.z.c : undefined) }));
    const whole = !s.a.c && (s.z.n > s.a.n && !s.z.c || s.z.c === e.lines[s.z.n].t.length);
    if (whole && s.z.n > s.a.n && !s.z.c) rows.pop();
    ev.clipboardData.setData("text/plain", rows.map(L => L.t).join("\n"));
    ev.clipboardData.setData("text/vn-sum", JSON.stringify({ whole, rows }));
    return { s, whole };
  };
  el.addEventListener("copy", take);
  el.addEventListener("cut", ev => {
    const x = take(ev);
    if (!x) return;
    keepSel(x.s);
    const { a, z } = x.s, n = !z.c && z.n > a.n ? z.n - a.n : z.n - a.n + 1;
    if (x.whole && e.lines.length > n) { e.lines.splice(a.n, n); commit({ n: Math.min(a.n, e.lines.length - 1), c: 0 }); }  // 줄을 통째로 오리면 빈 줄을 남기지 않는다
    else commit(removeRange(x.s));
  });
  el.addEventListener("paste", ev => {
    ev.preventDefault();
    const s = getSel(), mine = ev.clipboardData.getData("text/vn-sum");
    if (!s) return;
    keepSel(s);
    readPaper();
    if (mine) { try { const d = JSON.parse(mine); insertLines(s, d.rows, d.whole); return; } catch { /* 글로 붙인다 */ } }
    const rows = ev.clipboardData.getData("text/plain").replace(/\r/g, "").split("\n").map(x => x.replace(/\s+/g, " ").replace(/^ ?(#{1,6}|[-*•□☐■]) /, "")).filter((x, i, all) => x.trim() || all.length === 1);
    insertLines(s, rows.map(x => fromMd(x)));
  });
  el.addEventListener("drop", ev => ev.preventDefault());
  el.addEventListener("dragstart", ev => ev.preventDefault());

  const root = e.root;
  root.addEventListener("mousedown", ev => { if (ev.target.closest(".t-up, .t-down")) ev.preventDefault(); });  // 커서를 잃지 않게
  root.addEventListener("click", async ev => {
    const b = ev.target.closest("button"), has = c => b && b.classList.contains(c);
    if (!b) return;
    ev.stopPropagation();
    if (has("se-save")) saveSumEdit();
    else if (has("se-cancel")) { readPaper(); if (dropSumEdit()) renderResult(viewedData); }
    else if (has("t-up") || has("t-down")) { readPaper(); moveLine(has("t-up") ? -1 : 1); }
    else if (has("sc-copy")) setStatus(await copyText(e.lines.filter(L => L.t).map(L => (L.k === "h" ? "\n" : L.k === "lv" ? "  - " : L.k === "li" ? "• " : "") + L.t + (L.who || L.due ? ` (${[withNames(viewedData, L.who), L.due].filter(Boolean).join(" / ")})` : "")).join("\n").trim()) ? "고친 글을 복사했어요." : "복사하지 못했어요.");
    else if (has("sc-new")) {
      if (!dropSumEdit()) return;
      try { const d = await safeFetchJson(`/api/recordings/${e.id}`); if (viewedId === e.id) renderResult(d); } catch (err) { setStatus(err.message); renderResult(viewedData); }
    }
  });
  root.addEventListener("input", ev => {
    const c = ev.target.classList, L = e.lines[e.cur];
    if (el.contains(ev.target) || !L) return;
    if (c.contains("t-kind")) {
      L.k = ev.target.value;
      if (L.k === "h") { L.b = "0".repeat(L.t.length); L.type = undefined; }
      drawPaper();
      drawTools();
      root.querySelector(".t-kind").focus();
    } else if (c.contains("t-label")) L.label = ev.target.value;
    else if (c.contains("t-due")) L.due = ev.target.value;
    else if (c.contains("t-free")) L.who = ev.target.value;
    else if (c.contains("t-who")) {
      e.free = ev.target.value === "*";
      L.who = e.free ? "" : ev.target.value;
      drawTools();
      root.querySelector(e.free ? ".t-free" : ".t-who").focus();
    }
    paintLine(e.cur);
    snap("type");
  });
}
document.addEventListener("selectionchange", () => {
  if (!sumEdit || !sumEdit.root.isConnected) return;
  const s = document.activeElement === sumEdit.el ? getSel() : null;
  if (document.activeElement && document.activeElement !== document.body) sumEdit.focus = s;  // 다시 그릴 때 커서를 되찾을 자리
  if (s) setCur(s.z.n);
});
