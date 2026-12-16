// 간략·상세 요약: 탭으로 오가며 본다. 고치기는 sumedit.js(전체를 한 번에), 공유는 share.js.
// app.js 다음에 읽힌다 (app.js의 summaryEl·renderResult를 쓴다). 서버가 주는 data.summaries = {brief, detail}의 모양은 server/sumdoc.py에 적혀 있다.

const SUM_NAMES = { brief: "간략 요약", detail: "상세 요약" };
const SUM_LABELS = ["배경", "내용", "결론", "남은 문제"];
let sumTab = { id: null, kind: "brief" };
let sumEdit = null;  // 고치는 중인 요약 (sumedit.js)
let share = null;    // 열어 둔 공유 칸 {id, kind, note, pub} (share.js)
const hasSummary = data => !!(data.summaries && (data.summaries.brief || data.summaries.detail));

// 요약 글의 "화자 N"은 서버가 지금 번호로 맞춰 준다. 여기서는 이름만 입힌다 ("예전 화자 N"은 지금 누구인지 모르는 사람)
const withNames = (data, t) => (t || "").replace(/(예전 )?화자 ?(\d+)/g, (m, old, n) => (old ? m : (data.speaker_names || {})[n] || m));
const attr = t => escapeHtml(t || "").replace(/"/g, "&quot;");
const noBold = t => (t || "").replace(/\*\*(.+?)\*\*/g, "$1");

// renderResult가 부른다: 다른 녹음을 열면 간략부터. 고치는 중에 요약이 바뀌었으면 고친 글은 두고 저장만 막는다
function prepSummary(data) {
  const s = data.summaries || {};
  if (sumTab.id !== data.id) sumTab = { id: data.id, kind: s.brief || !s.detail ? "brief" : "detail" };
  if (share && (share.id !== data.id || !hasSummary(data))) share = null;
  if (share && share.pub && !share.pub.busy && share.pub.seen !== pubSeen(data)) { share.pub = null; loadPub(data); }  // 미리 본 글이 옛것이 됐다
  if (sumEdit && (sumEdit.id !== data.id || !s[sumEdit.kind])) sumEdit = null;
  if (sumEdit && s[sumEdit.kind].rev !== sumEdit.rev) sumEdit.conflict = true;
}

// ---------- 그리기 ----------
function summaryHtml(data, locked) {
  const both = data.summaries, kind = sumTab.kind, s = both[kind];
  const tabs = `<div class="sum-head"><div class="seg" role="tablist">${Object.keys(SUM_NAMES).map(k =>
    `<button class="sum-tab${k === kind ? " active" : ""}" role="tab" aria-selected="${k === kind}" data-kind="${k}">${SUM_NAMES[k].slice(0, 2)}</button>`).join("")}</div>${s && !locked ? `<button class="btn sum-edit-go">수정</button>` : ""}</div>${shareHtml(data)}`;
  if (!locked && sumEdit && sumEdit.kind === kind) return `<div class="sum-ed-host"></div>`;
  if (!s) {
    const ask = kind === "detail" ? "아직 상세 요약이 없어요. 만들어도 지금 간략 요약은 바뀌지 않아요." : "아직 간략 요약이 없어요. 상세 요약에서 뽑아요.";
    return tabs + `<div class="empty-hint">${ask}</div>${locked ? "" : `<div class="step-row"><button class="btn btn-primary sum-make" data-what="${kind}">${SUM_NAMES[kind]} 만들기</button><span class="step-sub by-engine">${escapeHtml(engineText())}</span></div>`}`;
  }
  const info = s.info || {};
  const src = `<div class="summary-src">${[escapeHtml(info.label || ""), info.sec && `${Math.round(info.sec)}초`, s.edited && "직접 고침"].filter(Boolean).join(" · ")}</div>`;
  const p = s.published, sent = p ? `<div class="summary-src${p.unknown || p.changed ? " sum-warn" : ""}">${p.unknown ? "보내졌는지 확인이 필요해요" : "게시함"} · ${fmtWhen(p.at)} · ${escapeHtml(p.to)}${p.changed ? " · <b>게시한 뒤 바뀜</b>" : ""}</div>` : "";
  const behind = kind === "brief" && s.behind && !locked ? `<div class="sum-behind"><b>상세 요약이 바뀌었어요. 간략 요약도 다시 만들까요?</b>
    ${s.edited ? `<span class="step-sub">직접 고친 간략 요약은 새 요약으로 바뀌어요. 하나 보관하니 되돌릴 수 있어요.</span>` : ""}
    <div class="step-row"><button class="btn btn-primary sum-make" data-what="brief">간략 다시 만들기</button><button class="btn sum-asis">그대로 두기</button><span class="step-sub by-engine">${escapeHtml(engineText())}</span></div></div>` : "";
  return tabs + sent + behind + docHtml(data, s.doc) + src;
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

// 머리글의 [복사]·[공유]. 보고 있는 탭에 요약이 없으면 있는 쪽을 쓴다
const sumKind = data => (data.summaries[sumTab.kind] ? sumTab.kind : Object.keys(SUM_NAMES).find(k => data.summaries[k]));
document.querySelector(".head-copy").addEventListener("click", e => { if (hasSummary(viewedData)) copySummary(e.currentTarget, viewedData, sumKind(viewedData)); });
function docHtml(data, doc) {
  const inline = t => escapeHtml(withNames(data, t)).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>");
  const out = [], title = withNames(data, doc.title);  // 회의 제목이 있으면 머리글에만 보인다
  if (title) out.push(`<h2 class="sum-title"${data.title ? " hidden" : ""}>${escapeHtml(title)}</h2>`);
  if (doc.lead) out.push(`<p class="sum-brief">${inline(doc.lead)}</p>`);
  doc.sections.forEach(sec => {
    const rows = sec.items.map(it => {
      const cls = [it.lv && "lv", it.p && "p", /^(없음|내용이 거의 없음)\.?$/.test(it.text) && "sum-none"].filter(Boolean).join(" ");
      const body = sec.type === "todos" && !it.lv && !it.p
        ? `<span>${inline(it.text)}</span>${it.who ? `<span class="sum-who">${escapeHtml(withNames(data, it.who))}</span>` : ""}${it.due ? `<span class="sum-due">${escapeHtml(it.due)}</span>` : ""}`
        : `${it.label ? `<b class="sum-label">${it.label}</b> ` : ""}${inline(it.text)}`;
      return `<li class="${cls}">${body}</li>`;
    });
    if (!rows.length) rows.push(`<li class="sum-none p">없음</li>`);
    out.push(`<div class="sum-sec ${sec.type === "todos" ? "todo" : sec.type}">${sec.name ? `<div class="sum-h">${escapeHtml(withNames(data, sec.name))}</div>` : ""}<ul>${rows.join("")}</ul></div>`);
  });
  return out.join("");
}

// ---------- 누르기 ----------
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

summaryEl.addEventListener("click", e => {
  const data = viewedData, b = e.target.closest("button"), has = c => b && b.classList.contains(c);
  if (!data || !data.summaries) return;
  if (b && b.closest(".share-panel")) { shareClick(b, data); return; }
  if (has("sum-tab")) {
    if (b.dataset.kind === sumTab.kind || !dropSumEdit()) return;
    sumTab.kind = b.dataset.kind;
    renderResult(data);
    summaryEl.querySelector(".sum-tab.active").focus({ preventScroll: true });
  }
  else if (has("sum-make")) askSummary(data, b.dataset.what);
  else if (has("sum-asis")) sumAction(data, "brief", "asis", "간략 요약을 그대로 두었어요.");
  else if (has("sum-edit-go")) openSumEdit(data);
});

// ---------- 만들기·복사 ----------
// local: 이번 한 번만 이 맥의 모델로 (Claude·Codex가 실패했을 때)
function askSummary(data, what = "both", local = false) {
  const s = data.summaries || {};
  const gone = Object.keys(SUM_NAMES).filter(k => (what === "both" || what === k) && s[k] && s[k].edited).map(k => SUM_NAMES[k]);
  if (gone.length && !confirm(`직접 고친 ${gone.join("과 ")}은 새 요약으로 바뀌어요. 고친 요약은 하나 보관하니 되돌릴 수 있어요. 다시 만들까요?`)) return;
  if ((lineDirty() || summaryDirty()) && !confirm("저장하지 않은 글이 있어요. 저장하지 않고 요약을 만들까요?")) return;
  lineDraft = sumEdit = null;
  remakeSummary(data.id, what, local);
}

async function remakeSummary(id, what, local) {
  await sentNotes();
  try {
    await safeFetchJson(`/api/recordings/${id}/summary?what=${what}&tz=${new Date().getTimezoneOffset()}${local ? "&local=true" : engineNow ? `&by=${engineNow.backend}` : ""}`, { method: "POST" }, 0);
    setStatus("요약하는 중...");
    loadHistory();
    pollRecording(id);
  } catch (e) { setStatus("요약 만들기 실패: " + e.message); loadEngine(); }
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
