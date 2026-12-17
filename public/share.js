// 공유: [공유]를 누르면 간략이나 상세 요약을 바로 복사한다. 일반 글과 서식 있는 글(HTML)을 함께 담아 붙이는 곳이 맞는 쪽을 쓴다.
// 여기서는 아무것도 밖으로 보내지 않는다. 서버의 .env에 PUBLISH_URL이 있을 때만 그곳으로 보내는 항목(게시)이 하나 더 보인다.
// 담기는 것은 제목, 날짜, 요약뿐이다 (대화, 메모, 음성은 넣지 않는다). summary.js 다음에 읽힌다.

const pubSeen = data => JSON.stringify([data.title, data.speaker_names, Object.values(data.summaries || {}).map(s => [s.rev, s.published])]);
const fmtWhen = at => new Date(at).toLocaleString("ko-KR", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false });

function sharePack(data, kind) {
  const s = data.summaries[kind], doc = s.doc, title = data.title || noBold(withNames(data, doc.title)) || "회의 요약";
  const date = new Date(data.created_at).toLocaleDateString("ko-KR", { dateStyle: "long" });
  const line = t => escapeHtml(withNames(data, t)).replace(/`([^`]+)`/g, "$1").replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
  const out = [`<h1>${escapeHtml(title)}</h1>`, `<p>${date}</p>`];
  if (doc.lead) out.push(`<p>${line(doc.lead)}</p>`);
  for (const sec of doc.sections) {
    if (sec.name) out.push(`<h2>${line(sec.name)}</h2>`);
    let ul = [];  // [[글, [하위 글]]]
    const flush = () => { if (ul.length) out.push(`<ul>${ul.map(([t, sub]) => `<li>${t}${sub.length ? `<ul>${sub.map(x => `<li>${x}</li>`).join("")}</ul>` : ""}</li>`).join("")}</ul>`); ul = []; };
    for (const it of sec.items) {
      const tail = [it.who && `담당: ${line(it.who)}`, it.due && `기한: ${line(it.due)}`].filter(Boolean).join(", ");
      const t = (it.label ? `<strong>${it.label}</strong>: ` : "") + line(it.text) + (tail ? ` (${tail})` : "");
      if (it.p) { flush(); out.push(`<p>${t}</p>`); } else if (it.lv && ul.length) ul[ul.length - 1][1].push(t); else ul.push([t, []]);
    }
    flush();
    if (!sec.items.length) out.push("<p>없음</p>");
  }
  // 서식 없는 입력 칸(캘린더 등)에 그대로 붙일 글. 본문은 서버(sumdoc.to_plain)가 만든 "■ 묶음 / • 항목"이고, 마크다운 기호와 탭은 남기지 않는다
  const body = s.plain.replace(/\t/g, " ").replace(/\*\*/g, "").replace(/^(\s*)(?:•|\*) /gm, "$1 · ").replace(/^#+ /gm, "").replace(/^ {2}- /gm, "    - ").replace(/^□ /gm, " □ ");
  return { html: out.join("\n"), text: `${title} (${date})\n\n${body}` };
}
async function copyRich(html, text) {
  try {
    await navigator.clipboard.write([new ClipboardItem({ "text/html": new Blob([html], { type: "text/html" }), "text/plain": new Blob([text], { type: "text/plain" }) })]);
    return true;
  } catch {  // localhost나 https가 아니면 위의 것이 없다
    let ok = false;
    const put = e => { e.preventDefault(); e.stopImmediatePropagation(); e.clipboardData.setData("text/html", html); e.clipboardData.setData("text/plain", text); ok = true; };
    document.addEventListener("copy", put, { capture: true, once: true });
    try { document.execCommand("copy"); } catch { /* 아래에서 실패로 알린다 */ }
    document.removeEventListener("copy", put, { capture: true });
    return ok;
  }
}
async function copyShare(data, kind) {
  const p = sharePack(data, kind), old = sumEdit && sumEdit.kind === kind && summaryDirty();
  const ok = await copyRich(p.html, p.text) || await copyText(p.text);
  setStatus(!ok ? "복사하지 못했어요. 이 브라우저가 클립보드를 막고 있어요."
    : old ? `저장된 ${SUM_NAMES[kind]}을 복사했어요. 고치던 글은 저장해야 들어가요.` : `${SUM_NAMES[kind]}을 복사했어요. 붙여 넣으세요.`);
}

// ---------- 게시 (PUBLISH_URL이 있을 때만) ----------
const shareKind = data => (share && data.summaries[share.kind] ? share.kind : sumKind(data));
function openShare(data) {
  if (!dropSumEdit()) return;
  share = { id: data.id, kind: sumKind(data) };
  setResultView("summary");
  renderResult(data);
  summaryCard.scrollTop = 0;
  loadPub(data);
}
// 게시 칸에 보일 글과 받는 곳. 소리 듣기처럼 이 노트북에서만 물어볼 수 있다
async function loadPub(data, error) {
  if (!canListen || data.status !== "done") return;
  const s = share;
  await sentNotes();
  try {
    const d = await safeFetchJson(`/api/recordings/${data.id}/publish?tz=${new Date().getTimezoneOffset()}`, undefined, 0);
    if (share !== s || !s || viewedId !== data.id || !d.to) return;
    s.pub = { to: d.to, kinds: d.kinds, seen: pubSeen(viewedData), error };
    renderResult(viewedData);
  } catch { /* 게시만 안 보인다 */ }
}

function shareHtml(data) {
  if (!share || share.id !== data.id) return "";
  const kind = shareKind(data), both = Object.keys(SUM_NAMES).filter(k => data.summaries[k]);
  return `<div class="sum-behind share-panel" role="region" aria-label="게시"><div class="share-head"><b>게시</b><div class="seg">${both.map(k =>
      `<button class="share-kind${k === kind ? " active" : ""}" data-kind="${k}" aria-pressed="${k === kind}">${SUM_NAMES[k]}</button>`).join("")}</div><button class="btn share-close">닫기</button></div>
    <div class="share-note" role="status">${escapeHtml(share.note || "")}</div>${pubHtml(data, kind)}</div>`;
}
function pubHtml(data, kind) {
  const pub = share.pub;
  if (!pub || !pub.kinds[kind]) return "";
  const { payload } = pub.kinds[kind], done = data.summaries[kind].published;
  return `<div class="share-pub"><b>${escapeHtml(pub.to)}(으)로 게시</b>
    <details><summary>나가는 글 보기</summary><pre class="pub-text">${escapeHtml(payload.text)}</pre><pre class="pub-text">${escapeHtml(JSON.stringify(payload, null, 2))}</pre></details>
    ${pub.error ? `<p class="error-text">${escapeHtml(pub.error)}</p>` : ""}
    ${done && !pub.error ? `<div class="step-sub">${fmtWhen(done.at)}에 ${escapeHtml(done.to)}(으)로 ${done.unknown ? "보냈지만 받았는지 확인하지 못했어요. 먼저 받는 곳을 확인해 주세요." : "이미 보냈어요."}</div>` : ""}
    <div class="step-row"><button class="btn pub-send"${pub.busy ? " disabled" : ""}>${pub.busy ? "보내는 중..." : done ? "다시 보내기" : "보내기"}</button></div></div>`;
}

function shareClick(b, data) {
  const has = c => b.classList.contains(c), busy = share.pub && share.pub.busy;
  if (has("share-close")) { if (busy) return; share = null; renderResult(data); }
  else if (has("share-kind")) { if (busy) return; share.kind = b.dataset.kind; share.note = ""; if (share.pub) share.pub.error = ""; renderResult(data); summaryEl.querySelector(".share-kind.active").focus({ preventScroll: true }); }
  else if (has("pub-send")) sendPublish(data, shareKind(data));
}

async function sendPublish(data, kind) {
  const s = share, p = s.pub;
  if (!p || p.busy) return;
  p.busy = true;
  p.error = "";
  renderResult(data);
  const at = summaryEl.querySelector(".share-pub"), ended = at ? busyBar(at, `${p.to}(으)로 보내는 중`) : () => {};
  try {
    const res = await safeFetchJson(`/api/recordings/${data.id}/publish`, { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ kind, rev: p.kinds[kind].rev, tz: new Date().getTimezoneOffset() }) }, 0);
    const error = res.publish_error ? res.publish_error.message : "";
    p.busy = false;
    if (viewedId !== data.id) return;
    if (share === s) { s.pub = null; s.note = error ? "" : `${SUM_NAMES[kind]}을 ${p.to}(으)로 보냈어요.`; }
    renderResult(res);
    setStatus(error || `${SUM_NAMES[kind]}을 ${p.to}(으)로 보냈어요.`);
    if (share === s) loadPub(res, error);  // 보낸 기록이 바뀌었으니 미리 보기도 새로 받는다
  } catch (e) {
    p.busy = false;
    p.error = e instanceof TypeError || e.message === "일시적 연결 문제" ? "앱 서버의 답을 받지 못했어요. 보내졌는지 확인해 주세요." : e.message;
    if (viewedId === data.id) { if (share === s) renderResult(viewedData); setStatus(p.error); }
  } finally { ended(); }
}

// ---------- [공유] 메뉴 ----------
let pubTo;  // 게시할 곳의 이름. 처음 누를 때 한 번 묻고, 없으면 ""
document.querySelector(".head-share").addEventListener("click", async e => {
  e.stopPropagation();
  const btn = e.currentTarget, data = viewedData;
  if (!data || !hasSummary(data)) return;
  if (canListen && pubTo === undefined && data.status === "done") {
    try { pubTo = (await safeFetchJson(`/api/recordings/${data.id}/publish`, undefined, 0)).to || ""; } catch { /* 게시만 안 보인다 */ }
    if (viewedData !== data) return;
  }
  const item = (kind, label) => (data.summaries[kind] ? { label, run: () => copyShare(data, kind) } : { label: `${label} (아직 안 만들었어요)`, disabled: true });
  openMenu(btn, [item("brief", "요약 복사"), item("detail", "상세 복사"),
    ...(pubTo ? ["-", { label: `${pubTo}(으)로 게시`, run: () => { if (!(share && share.pub && share.pub.busy)) openShare(viewedData); } }] : [])]);
});
