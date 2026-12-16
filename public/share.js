// 공유: 간략이나 상세 요약을 메일에 채우기, 웹페이지에 붙일 모양으로 복사, 웹페이지 파일(.html)로 저장.
// 여기서는 아무것도 밖으로 보내지 않는다. 서버의 .env에 PUBLISH_URL이 있을 때만 그곳으로 보내는 칸(게시)이 하나 더 보인다.
// 나가는 것은 제목, 날짜, 요약뿐이다 (대화, 메모, 음성은 넣지 않는다). summary.js 다음에 읽힌다.

// 메일 주소(mailto:)에 넣을 수 있는 길이. 넘으면 메일 앱이 글을 자르거나 열리지 않아서 복사해 붙이게 한다
const MAIL_MAX = /Mac/.test(navigator.platform) ? 8000 : 2000;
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
  return { title, date, html: out.join("\n"), text: `${date}\n\n${s.plain}` };
}
function sharePage(p) {
  return `<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>${escapeHtml(p.title)}</title>
<style>
body { max-width: 720px; margin: 40px auto; padding: 0 20px; font: 16px/1.7 system-ui, -apple-system, "Apple SD Gothic Neo", "Malgun Gothic", sans-serif; color: #1d1d1f; background: #fff; word-break: keep-all; overflow-wrap: anywhere; }
h1 { font-size: 1.7em; line-height: 1.35; margin: 0 0 4px; } h1 + p { color: #636368; margin: 0 0 24px; }
h2 { font-size: 1.15em; margin: 28px 0 8px; padding-top: 16px; border-top: 1px solid #e0e0e0; } ul { margin: 0; padding-left: 1.3em; } li { margin: 4px 0; }
</style>
</head>
<body>
${p.html}
</body>
</html>
`;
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
function mailLink(p, body = true) {
  return `mailto:?subject=${encodeURIComponent(p.title)}${body ? `&body=${encodeURIComponent(p.text.replace(/\n/g, "\r\n"))}` : ""}`;
}
function openLink(href, download) {
  const a = document.createElement("a");
  a.href = href;
  if (download) a.download = download;
  a.click();
}

// ---------- 화면 ----------
const shareKind = data => (share && data.summaries[share.kind] ? share.kind : sumKind(data));
function openShare(data) {
  if (!dropSumEdit()) return;
  share = { id: data.id, kind: sumKind(data) };
  setResultView("summary");
  renderResult(data);
  summaryCard.scrollTop = 0;
  loadPub(data);
}
// 게시할 곳(PUBLISH_URL)이 있는지. 소리 듣기처럼 이 노트북에서만 물어볼 수 있다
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
  const kind = shareKind(data), both = Object.keys(SUM_NAMES).filter(k => data.summaries[k]), p = sharePack(data, kind);
  return `<div class="sum-behind share-panel" role="region" aria-label="공유"><div class="share-head"><b>공유</b><div class="seg">${both.map(k =>
      `<button class="share-kind${k === kind ? " active" : ""}" data-kind="${k}" aria-pressed="${k === kind}">${SUM_NAMES[k]}</button>`).join("")}</div><button class="btn share-close">닫기</button></div>
    <div class="share-doc" tabindex="0" aria-label="나갈 내용 미리 보기">${p.html}</div>
    <div class="step-sub">제목, 날짜, 요약만 들어가요. 대화, 메모, 음성은 넣지 않아요.</div>
    <div class="step-row"><button class="btn btn-primary share-mail">메일로 보내기</button><button class="btn share-copy">웹페이지용 복사</button><button class="btn share-file">웹페이지 파일 저장</button></div>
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

async function shareClick(b, data) {
  const has = c => b.classList.contains(c), kind = shareKind(data), p = sharePack(data, kind);
  const note = t => { if (share) share.note = t; const el = summaryEl.querySelector(".share-note"); if (el) el.textContent = t; setStatus(t); };
  if (has("share-close")) { if (share.pub && share.pub.busy) return; share = null; renderResult(data); }
  else if (has("share-kind")) { if (share.pub && share.pub.busy) return; share.kind = b.dataset.kind; share.note = ""; if (share.pub) share.pub.error = ""; renderResult(data); summaryEl.querySelector(".share-kind.active").focus({ preventScroll: true }); }
  else if (has("share-mail")) {
    const url = mailLink(p);
    if (url.length <= MAIL_MAX) { openLink(url); note("메일 앱을 열었어요. 받는 사람을 적고 보내면 돼요."); return; }
    const ok = await copyRich(p.html, `${p.title}\n${p.text}`);
    if (ok) openLink(mailLink(p, false));
    note(ok ? "글이 길어서 내용을 복사해 뒀어요. 열린 메일에 붙여 넣으세요." : "글이 길어 메일에 바로 넣을 수 없고, 복사도 막혀 있어요. '웹페이지 파일 저장'으로 만들어 첨부해 주세요.");
  } else if (has("share-copy")) note(await copyRich(p.html, `${p.title}\n${p.text}`) ? "복사했어요. 웹페이지 편집 화면이나 메일에 붙여 넣으면 제목과 목록 모양이 그대로 들어가요." : "복사하지 못했어요. 이 브라우저가 클립보드를 막고 있어요.");
  else if (has("share-file")) {
    const url = URL.createObjectURL(new Blob([sharePage(p)], { type: "text/html" }));
    const d = new Date(data.created_at), day = [d.getFullYear(), d.getMonth() + 1, d.getDate()].map(n => String(n).padStart(2, "0")).join("");
    openLink(url, `${p.title.replace(/[\\/:*?"<>|\x00-\x1f]+/g, "_").replace(/^[ ._]+|[ ._]+$/g, "").slice(0, 60) || "회의 요약"}_${day}.html`);
    setTimeout(() => URL.revokeObjectURL(url), 60000);
    note("웹페이지 파일로 저장했어요. 내려받은 폴더에 있어요.");
  } else if (has("pub-send")) sendPublish(data, kind);
}

async function sendPublish(data, kind) {
  const s = share, p = s.pub;
  if (!p || p.busy) return;
  p.busy = true;
  p.error = "";
  renderResult(data);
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
  }
}
document.querySelector(".head-share").addEventListener("click", () => {
  if (share && share.pub && share.pub.busy) return;
  if (share && colsEl.dataset.view === "summary" && colsEl.dataset.split !== "talk") { share = null; renderResult(viewedData); } else openShare(viewedData);
});
