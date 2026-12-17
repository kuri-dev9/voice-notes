// 설정 화면 (왼쪽 메뉴 "설정" 아래에서 고른다): 기본(서버 켜고 끄기, 글자 크기) · 휴대폰 · AI 연결(받아쓰기·요약에 쓸 AI의 순위, 번역 모델, Claude·Codex·Ollama 연결) · 모델(하는 일마다 무엇을 쓰는지 보기).
// 바꾸기는 서버가 이 노트북의 localhost에서만 받는다 (server/settings_api.py). 키나 로그인 정보는 여기에 오지 않는다.
// 요약을 무엇으로 만드는지(engineNow)는 다른 기기에서도 요약 버튼 옆에 보인다.
const setPage = document.querySelector('[data-panel="settings"]');
const setBody = setPage.querySelector(".set-body");
const SET = "/api/settings";
let canLocal = false;  // Claude·Codex가 모두 실패했을 때 이 맥의 Ollama로 만들 수 있나 (주소가 다른 컴퓨터면 순위에 넣어야 쓴다)
let phoneTimer = null;
const SET_NAMES = { base: "기본", phone: "휴대폰", ai: "AI 연결", models: "모델" };
let serverTimer = null;
let setTab = "base", setData = null, pullTimer = null;
const jsonReq = (method, body) => ({ method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
const gb = n => n == null ? "확인 못 함" : `${(n / 1e9).toFixed(n < 1e10 ? 1 : 0)}GB`;
const $s = q => setBody.querySelector(q);

// ---------- 요약 버튼 옆: 지금 무엇으로 만드나 ----------
const AWAY = e => e.company || (e.remote ? "다른 컴퓨터" : "");  // 회의 글이 이 맥 밖으로 가는 곳
const orderText = o => o.map(e => e.name).join(" → ");
function engineText() {
  const o = engineNow ? engineNow.order || [engineNow] : [];
  if (!o.length) return "";
  const first = AWAY(o[0]), rest = [...new Set(o.slice(1).map(AWAY).filter(x => x && x !== first))];
  return [o.length > 1 ? orderText(o) : o[0].label, first && `회의 글을 ${first}에 보내요`, rest.length && `앞의 것이 안 되면 ${rest.join(", ")}에${first ? "도" : ""} 보내요`].filter(Boolean).join(" · ");
}
function takeSettings(d) {
  setData = d;
  engineNow = d.summary && { ...d.summary, order: d.order };
  canLocal = !!d.local_mac;
  document.querySelectorAll(".by-engine").forEach(e => { e.textContent = engineText(); });
  return d;
}
async function loadEngine() {
  try { takeSettings(await safeFetchJson(SET, undefined, 1)); } catch { /* 다음에 다시 */ }
}
loadEngine();
const setNav = document.querySelector(".set-nav");
setNav.querySelector("[data-s=phone]").hidden = !canListen;
document.addEventListener("visibilitychange", () => { if (!document.hidden) loadEngine(); });

// ---------- 틀 ----------
setBtn.addEventListener("click", () => { openSettings(); sidebarEl.classList.add("open"); });  // 폰에서는 펼친 항목을 고를 수 있게 서랍을 열어 둔다
setNav.querySelectorAll("button").forEach(b => b.addEventListener("click", () => { openSettings(b.dataset.s); sidebarEl.classList.remove("open"); }));
function openSettings(tab = setTab) {
  setTab = tab;
  if (page !== "settings") showTab("settings");
  setNav.querySelectorAll("button").forEach(b => { b.classList.toggle("active", b.dataset.s === tab); b.setAttribute("aria-pressed", String(b.dataset.s === tab)); });
  setPage.querySelector(".set-title").textContent = `설정 · ${SET_NAMES[tab]}`;
  clearTimeout(serverTimer);
  clearTimeout(pullTimer);
  clearTimeout(phoneTimer);
  if (tab === "base") return drawBase();
  if (tab === "phone") return drawPhone();
  if (!canListen) { setBody.innerHTML = `<div class="set-card"><p>AI 연결과 모델은 이 노트북에서 localhost 주소로 열었을 때만 보고 바꿀 수 있어요.</p>${engineNow ? `<p class="sub">지금 요약에 쓰는 모델: ${escapeHtml(engineText())}</p>` : ""}</div>`; return; }
  setBody.innerHTML = `<div class="empty-hint">확인하는 중...</div>`;
  (tab === "ai" ? drawAi() : drawModels()).catch(e => { if (setTab === tab) setBody.innerHTML = `<p class="error-text">설정을 읽지 못했어요: ${escapeHtml(e.message)}</p>`; });
}
// 바꾸기 하나: 서버에 보내고, 성공하면 다시 그린다
async function setDo(btn, req, done, after = () => openSettings()) {
  const t = btn && btn.textContent;
  if (btn) { btn.disabled = true; if (btn.matches("button")) btn.textContent = "잠시만요..."; }
  try {
    const d = await req();
    if (d && "summary" in d) {
      takeSettings(d);
      if (!rec) { refreshNotesEngine(); refreshSttStatus(); }  // 녹음 중이면 그 녹음이 쓰는 것을 그대로 보인다
    }
    if (done) setStatus(done);
    await after(d);
  } catch (e) {
    setStatus(e.message);
    if (btn && btn.isConnected) { btn.disabled = false; if (btn.matches("button")) btn.textContent = t; else openSettings(); }
  }
}

// ---------- 기본: 서버 상태와 켜고 끄기 (이 노트북에서만), 글자 크기 ----------
const SRV_NAMES = { on: "켜짐", off: "꺼짐", starting: "켜는 중", stopping: "끄는 중", failed: "켜지 못함", retry: "다시 시도하는 중" };
function srvBtn(d, name) {
  const st = d[name].state, go = st === "off" || st === "failed", wait = st === "starting" || st === "stopping";
  if (!d.manager || (name === "worker" && d.auto && st !== "failed")) return "";
  const no = go ? name === "tunnel" && !d.password : !!d.busy[name];
  return `<button class="btn${go ? " btn-primary" : ""} srv-go" data-op="${name}/${go ? "start" : "stop"}"${wait || no ? " disabled" : ""}>${wait ? SRV_NAMES[st] + "..." : go ? "켜기" : "끄기"}</button>`;
}
function drawServer() {
  const box = $s(".srv-box"), d = server;
  if (!box) return;
  if (!d) { box.innerHTML = `<p class="sub">서버 상태를 읽지 못했어요.</p>`; return; }
  const rest = { off: "쉬는 중 · 필요하면 저절로 켜져요", starting: "켜지는 중" };
  const row = (name, title, what, why) => `<div class="srv"><div><b>${title}</b> ${state(d[name].state === "on", (name === "worker" && d.manager && d.auto && rest[d[name].state]) || SRV_NAMES[d[name].state])}<span class="sub">${what}</span>${
    d[name].error ? `<span class="error-text">${escapeHtml(d[name].error)}</span>` : ""}${why ? `<span class="sub">${why}</span>` : ""}</div>${srvBtn(d, name)}</div>`;
  const busy = name => (d.manager && d[name].state === "on" && d.busy[name] ? escapeHtml(d.busy[name]) : "");
  box.innerHTML = `${d.manager ? "" : `<p class="set-note">여기서 켜고 끄는 관리 프로그램이 꺼져 있어요. 터미널의 voice-notes 폴더에서 <code>./vn.sh start</code> 를 한 번 실행해 주세요.</p>`}
    ${row("worker", "받아쓰기 프로그램", "녹음할 때 글 보여 주기, 텍스트 만들기, 화자 구분, 번역, Claude·Codex 연결에 써요.", (d.auto ? "" : busy("worker")) + `<label class="srv-auto"><input type="checkbox"${d.auto ? " checked" : ""}> 쓸 때만 켜기 (다 쓰면 바로 꺼서 메모리를 비워요)</label>`)}
    ${row("tunnel", "외부 주소 (휴대폰)", "켤 때마다 주소가 바뀌어요.", d.password ? busy("tunnel") : `<button class="btn btn-text srv-pw">비밀번호를 먼저 정해 주세요</button>`)}
    <div class="srv"><div><b>Ollama</b> ${state(d.ollama.ok, d.ollama.ok ? `연결됨 · 모델 ${d.ollama.models}개` : "연결 안 됨")}<span class="sub">요약, 번역, 용어집에 써요.</span></div></div>
    <div class="srv"><div><b>웹 화면</b> ${state(true, "켜짐")}<span class="sub">끄면 이 화면도 닫혀서 여기서는 끄지 않아요.</span></div></div>`;
  $s(".srv-auto input").addEventListener("change", e => setDo(e.target, () => safeFetchJson(SET, jsonReq("PUT", { worker_auto: e.target.checked }), 0),
    e.target.checked ? "쓸 때만 켜요." : "이제 여기서 직접 켜고 꺼요.", async () => { await checkWorker(); await serverNow(); }));
  if ($s(".srv-pw")) $s(".srv-pw").addEventListener("click", () => openSettings("phone"));
}
async function serverNow() {
  clearTimeout(serverTimer);
  const was = server && server.worker.state;
  await loadServer();
  if (setTab !== "base" || page !== "settings") return;
  drawServer();
  if (server && was !== server.worker.state) checkWorker();
  const wait = server && ["worker", "tunnel"].some(k => ["starting", "stopping"].includes(server[k].state));
  serverTimer = setTimeout(serverNow, wait ? 2000 : 10000);
}
// 켜고 끄기를 누른 뒤
function serverChanged() {
  if (setTab === "base") serverNow(); else if (setTab === "phone") phoneNow();
}
// 받아쓰기 프로그램이 켜졌다: 연결 상태를 다시 확인한다 (적고 있는 칸이 있으면 그대로 둔다)
function workerBack() {
  if ((setTab === "ai" || setTab === "models") && !(setBody.contains(document.activeElement) && document.activeElement.matches("input, select"))) openSettings();
}

function drawBase() {
  setBody.innerHTML = `${canListen ? `<div class="set-card"><h2>서버 상태</h2><div class="srv-box"><div class="empty-hint">확인하는 중...</div></div></div>` : ""}<div class="set-card"><h2>글자 크기</h2><div class="set-row"><button class="btn fs-down" aria-label="글자 작게">−</button><output aria-live="polite"></output><button class="btn fs-up" aria-label="글자 크게">+</button>
    <button class="btn btn-text fs-base">기본으로</button></div><p class="sub">이 브라우저에만 기억해요. 실시간 번역의 큰 글씨는 바뀌지 않아요.</p></div>${canListen ? `<div class="set-card"><h2>기억한 목소리</h2><div class="vo-box"><div class="empty-hint">확인하는 중...</div></div></div>` : `<div class="set-card"><h2>로그인</h2><p class="sub">이 기기에서 30일 동안 기억해요. 빌린 기기라면 다 쓰고 로그아웃해 주세요.</p><button class="btn log-out">로그아웃</button></div>`}`;
  if (!canListen) $s(".log-out").addEventListener("click", async e => {
    if (rec || upload) { setStatus("녹음하거나 올리는 중에는 로그아웃할 수 없어요"); return; }
    if ((lineDirty() || summaryDirty()) && !confirm("저장하지 않은 글이 있어요. 로그아웃할까요?")) return;
    lineDraft = sumEdit = null;
    try { await safeFetchJson("/logout", { method: "POST" }, 0); location.href = "/login"; } catch (x) { setStatus("로그아웃하지 못했어요: " + x.message); }
  });
  const draw = () => {
    const n = fontSize();
    $s("output").textContent = n + "px";
    $s(".fs-down").disabled = n <= FONT.min;
    $s(".fs-up").disabled = n >= FONT.max;
    $s(".fs-base").disabled = n === FONT.base;
  };
  [[".fs-down", () => fontSize() - 1], [".fs-up", () => fontSize() + 1], [".fs-base", () => FONT.base]].forEach(([q, n]) => $s(q).addEventListener("click", () => { setFontSize(n()); draw(); }));
  draw();
  if (canListen) { serverNow(); drawVoices(); }
}

// ---------- 기억한 목소리 (이 노트북에서만) ----------
async function drawVoices() {
  const box = $s(".vo-box");
  if (!box) return;
  let d;
  try { d = await safeFetchJson("/api/voices", undefined, 0); } catch (e) { box.innerHTML = `<p class="error-text">${escapeHtml(e.message)}</p>`; return; }
  if (!box.isConnected) return;
  spkPanel = null;  // 이름 창의 추천도 새로 받는다
  const row = (name, sub, btn, cls) => `<div class="srv"><div><b>${escapeHtml(name)}</b><span class="sub">${sub}</span></div><button class="btn ${cls}" data-name="${attr(name)}" aria-label="${attr(name)} ${btn}">${btn}</button></div>`;
  box.innerHTML = `<p class="sub">이름을 넣은 화자의 목소리 특징을 기억했다가, 다른 회의에서 "○○ 님 같아요"라고 추천해요. 이름을 저절로 붙이지는 않아요. 이 맥에만 저장하고 Claude·Codex를 비롯해 어디에도 보내지 않아요.</p>
    <label class="srv-auto"><input type="checkbox" class="vo-on"${d.on ? " checked" : ""}> 목소리 기억하기</label>
    ${d.on ? d.people.map(p => row(p.name, `회의 ${p.at.length}개 · ${p.at.slice(0, 5).map(monthDay).join(", ")}`, "지우기", "vo-del")).join("") || `<p class="sub">아직 없어요. 회의에서 화자 이름을 넣으면 기억해요.</p>` : `<p class="sub">꺼져 있어요. 기억한 것은 지웠고 추천하지 않아요. 다시 켜면 이름을 넣어 둔 회의에서 다시 기억해요.</p>`}
    ${d.block.map(n => row(n, "지웠어요. 앞으로도 기억하지 않아요.", "다시 기억하기", "vo-back")).join("")}
    ${d.people.length ? `<div class="set-btns"><button class="btn danger vo-clear">모두 지우기</button></div>` : ""}`;
  const on = (q, f) => box.querySelectorAll(q).forEach(b => b.addEventListener(b.matches("input") ? "change" : "click", () => f(b)));
  const post = (b, path, done) => setDo(b, () => safeFetchJson("/api/voices/" + path, jsonReq("POST", { name: b.dataset.name }), 0), done, drawVoices);
  on(".vo-on", b => {
    if (!b.checked && !confirm("기억한 목소리를 모두 지우고 추천을 끌까요? 회의와 이름은 그대로예요.")) { b.checked = true; return; }
    setDo(b, () => safeFetchJson("/api/voices", jsonReq("PUT", { on: b.checked }), 0), b.checked ? "목소리를 기억해요." : "기억한 목소리를 지우고 껐어요.", drawVoices);
  });
  on(".vo-del", b => { if (confirm(`${b.dataset.name} 님의 목소리를 지울까요? 앞으로 다른 회의에서 이 이름을 넣어도 기억하지 않아요. 회의의 이름은 그대로예요.`)) post(b, "forget", "목소리를 지웠어요."); });
  on(".vo-back", b => post(b, "remember", "다시 기억해요."));
  on(".vo-clear", b => { if (confirm("기억한 목소리를 모두 지울까요? 지금까지의 회의에서는 다시 기억하지 않고, 앞으로 이름을 넣는 회의부터 새로 기억해요. 회의의 이름은 그대로예요.")) setDo(b, () => safeFetchJson("/api/voices", { method: "DELETE" }, 0), "모두 지웠어요.", drawVoices); });
}

// ---------- 휴대폰에서 열기 (이 노트북에서만) ----------
function drawPhone() {
  if (!canListen) { openSettings("base"); return; }
  setBody.innerHTML = `<div class="set-card"><h2>1. 비밀번호 <span class="ph-pw"></span></h2><p class="sub">외부 주소로 열 때 넣어요. 이 노트북에서는 묻지 않아요. 아는 사람은 모든 회의를 보고 고치고 지울 수 있어요.</p>
      <form class="set-form ph-form"><label>새 비밀번호 (8자 이상) <input type="password" name="pw" autocomplete="new-password" minlength="8" maxlength="200" required></label><label>한 번 더 <input type="password" name="pw2" autocomplete="new-password" maxlength="200" required></label><button class="btn btn-primary">정하기</button></form></div>
    <div class="set-card ph-net"><div class="empty-hint">확인하는 중...</div></div>`;
  const form = $s(".ph-form");
  form.addEventListener("submit", e => {
    e.preventDefault();
    if (form.pw.value !== form.pw2.value) { setStatus("두 비밀번호가 달라요"); return; }
    if (form.dataset.has && !confirm("비밀번호를 바꿀까요? 로그인해 둔 다른 기기는 모두 로그아웃돼요.")) return;
    setDo(form.querySelector("button"), () => safeFetchJson("/api/remote/password", jsonReq("PUT", { password: form.pw.value }), 0), "비밀번호를 정했어요.", drawPhone);
  });
  phoneNow();
}
async function phoneNow() {
  clearTimeout(phoneTimer);
  let d;
  try { d = await safeFetchJson("/api/remote", undefined, 0); } catch (e) { if ($s(".ph-net")) $s(".ph-net").innerHTML = `<p class="error-text">${escapeHtml(e.message)}</p>`; return; }
  await loadServer();
  if (setTab !== "phone" || page !== "settings" || !$s(".ph-net")) return;
  const t = d.tunnel, sv = srvState("tunnel");
  $s(".ph-pw").innerHTML = state(d.password, d.password ? `정했어요${d.devices ? ` · 로그인한 기기 ${d.devices}대` : ""}` : "아직 없음");
  $s(".ph-form").dataset.has = d.password ? "1" : "";
  $s(".ph-form button").textContent = d.password ? "바꾸기" : "정하기";
  $s(".ph-net").innerHTML = `<h2>2. 외부 주소 ${state(t.state === "on", { on: "켜짐", wait: "응답 없음", off: "꺼짐" }[t.state])}</h2>
    ${t.url ? `<div class="ph-url"><div class="ph-qr" role="img" aria-label="외부 주소 QR 코드">${t.qr}</div><div><p><a href="${attr(t.url)}" target="_blank" rel="noreferrer">${escapeHtml(t.url)}</a></p><button class="btn ph-copy">복사</button>
      <p class="sub">${t.state === "on" ? "휴대폰 카메라로 QR을 찍고 비밀번호를 넣으면 열려요. 같은 와이파이든 밖이든 같은 주소예요." : "방금 켰으면 몇 분 걸릴 수 있어요. 계속 이러면 껐다가 다시 켜 주세요."}</p></div></div>` : ""}
    ${!d.password ? "<p>비밀번호를 먼저 정해 주세요. 그 전에는 외부 주소를 켤 수 없어요.</p>" : sv ? `${server.tunnel.error ? `<p class="error-text">${escapeHtml(server.tunnel.error)}</p>` : ""}<div class="set-btns">${srvBtn(server, "tunnel")}<span class="sub">${sv === "on" && server.busy.tunnel ? escapeHtml(server.busy.tunnel) : ""}</span></div>` : `<p>켜려면 터미널의 voice-notes 폴더에서 <code>./vn.sh start</code></p>`}
    <p class="sub">외부 주소는 새로 켤 때마다 바뀌어요. 소리 듣기, 음성 삭제, 설정, 게시는 이 노트북에서만 돼요.</p>`;
  if (t.url) $s(".ph-copy").addEventListener("click", async () => setStatus(await copyText(t.url) ? "주소를 복사했어요" : "복사하지 못했어요"));
  phoneTimer = setTimeout(phoneNow, sv === "starting" || sv === "stopping" ? 3000 : t.state === "on" ? 60000 : 10000);
}

// ---------- AI 연결 맨 위: 어떤 AI를 먼저 쓸까요 ----------
const CLI_NAMES = { claude: "Claude", codex: "Codex" };
const optHtml = (v, t, cur, off) => `<option value="${attr(v)}"${v === cur ? " selected" : ""}${off ? " disabled" : ""}>${escapeHtml(t)}</option>`;
// 깔린 Ollama 모델의 고르기 칸. 지금 값이 깔려 있지 않으면 그것도 (고를 수는 없게) 보인다
function ollamaOpts(ol, cur) {
  const names = ol.models.map(m => m.name);
  return [...names, ...(names.includes(cur) ? [] : [cur])].map(n => optHtml(n, n + (names.includes(n) ? "" : ol.ok ? " (깔려 있지 않음)" : ""), cur, !names.includes(n))).join("");
}
// 받아쓰기: Apple이 먼저면 안 될 때 Whisper로 넘어가고, Whisper를 먼저 쓰면 Whisper만 쓴다 (server/app.py stt_status)
const STT_JOBS = {
  notes: { title: "녹음 중 받아쓰기", text: "녹음하는 동안 화면에 글을 보여 줘요." },
  translate: { title: "실시간 번역의 받아쓰기", text: "실시간 번역에서 말을 글로 바꿔요. 애플을 먼저 써도 말이 끝나면 Whisper로 한 번 더 확인해요(한·영은 거의 모든 말, 일본어가 있으면 애플이 알아듣기 어려워한 말만).", only: "실시간 번역에서 말을 글로 바꿔요." },
};
const APPLE_STT = "Apple 받아쓰기", DRAFT_NAMES = { nllb600m: "NLLB 600M", m2m418m: "M2M 418M" }, HERE = "이 맥 안에서만";
const whisperName = r => (!r.whisper || /whisper-large-v3-turbo$/.test(r.whisper) ? "Whisper large-v3-turbo" : r.whisper.split("/").pop());
const whisperOnly = sts => sts[0].setting === "whisper";
// Apple이 1순위인데 지금은 못 쓰는 까닭 (언어마다 다를 수 있다). 쓸 수 있으면 ""
function appleDown(sts) {
  const bad = sts.filter(s => s.engine === "whisper"), why = [...new Set(bad.map(s => s.reason))];
  if (whisperOnly(sts) || !bad.length) return "";
  return bad.length === sts.length && why.length === 1 ? why[0] : bad.map(s => `${s.langs}: ${s.reason}`).join(" / ");
}
// 흐린 번역의 순서 [이름…]. .env로 다른 모델을 정했으면 그것 하나
const draftOrder = d => (d.name === "apple" || d.note ? ["Apple 번역", DRAFT_NAMES.nllb600m] : [d.name ? DRAFT_NAMES[d.name] || d.name : "꺼짐"]);
const draftDown = d => `${d.name ? "애플이 안 돼서 지금은 NLLB로 해요" : "애플도 NLLB도 못 써요"} (${escapeHtml(d.note)})`;
const pkRow = (n, name, sub, btns = "") => `<li>${n ? `<b class="pk-n">${n}순위</b>` : ""}<div class="pk-what"><span>${escapeHtml(name)}</span><span class="sub">${sub}</span></div>${btns && `<div class="pk-btns">${btns}</div>`}</li>`;
function sttRows(kind, r) {
  const sts = r.stt[kind], wh = whisperName(r), down = appleDown(sts), t = STT_JOBS[kind].title;
  const btn = (to, dir, label, off) => `<button class="btn pk-${dir} pk-stt" data-kind="${kind}" data-to="${to}" aria-label="${t}: ${label}"${off ? " disabled" : ""}>${dir === "up" ? "↑" : "↓"}</button>`;
  return `<h4>${t}</h4><p class="sub">${whisperOnly(sts) && STT_JOBS[kind].only || STT_JOBS[kind].text}</p><ol class="pk-list">${whisperOnly(sts)
    ? pkRow(1, wh, `${HERE} · Whisper만 써요. 안 돼도 애플로 넘어가지 않아요`, `<button class="btn pk-stt" data-kind="${kind}" data-to="apple" aria-label="${t}: 애플을 1순위로">애플을 1순위로</button>`)
    : pkRow(1, APPLE_STT, `${HERE}${down ? ` · <span class="error-text">지금은 못 써서 Whisper로 해요 (${escapeHtml(down)})</span>` : ""}`, btn("", "up", "Apple을 위로", true) + btn("whisper", "down", "Apple을 아래로"))
      + pkRow(2, wh, `${HERE} · 애플이 안 될 때`, btn("whisper", "up", "Whisper를 위로") + btn("", "down", "Whisper를 아래로", true))}</ol>`;
}
function pickCard(now, ai, ol, r) {
  const o = now.order, has = (b, m) => o.some(e => e.backend === b && e.model === m), cliModels = n => ["", ...((ai.cli && ai.cli[n] && ai.cli[n].models) || [])];
  const rows = o.map((e, i) => {
    const list = e.backend in CLI_NAMES ? [...new Set([...cliModels(e.backend), e.model])].filter(m => m === e.model || !has(e.backend, m)) : null;
    const down = e.backend === "ollama" && !ol.ok ? "Ollama가 꺼져 있어요" : e.backend === "ollama" && !ol.models.some(m => m.name === e.model) ? "깔려 있지 않은 모델이에요" : "";
    return `<li data-i="${i}"><b class="pk-n">${i + 1}순위</b><div class="pk-what"><span>${escapeHtml(e.backend in CLI_NAMES ? CLI_NAMES[e.backend] : e.name)}</span>${list ? `<select class="pk-model" aria-label="${i + 1}순위 ${CLI_NAMES[e.backend]} 모델">${list.map(m => optHtml(m, m || "기본 모델", e.model)).join("")}</select>` : ""}
      <span class="sub">${AWAY(e) ? `${i ? "앞의 것이 안 되면 " : ""}회의 글이 ${escapeHtml(AWAY(e))}${e.company ? "(인터넷)" : ""}에 전송돼요` : "이 맥 안에서만"}${down ? ` · <span class="error-text">${down}</span>` : ""}</span></div>
      <div class="pk-btns"><button class="btn pk-up" aria-label="${i + 1}순위를 위로"${i ? "" : " disabled"}>↑</button><button class="btn pk-down" aria-label="${i + 1}순위를 아래로"${i < o.length - 1 ? "" : " disabled"}>↓</button><button class="btn pk-del" aria-label="${i + 1}순위 빼기"${o.length > 1 ? "" : ` disabled title="하나는 남아 있어야 해요"`}>빼기</button></div></li>`;
  }).join("");
  const local = ol.models.filter(m => !has("ollama", m.name)).map(m => optHtml("ollama|" + m.name, m.name)).join("");
  const far = Object.entries(CLI_NAMES).map(([n, label]) => `<optgroup label="${label} (인터넷, ${escapeHtml(now.company[n])})">${now.connected.includes(n)
    ? cliModels(n).filter(m => !has(n, m)).map(m => optHtml(`${n}|${m}`, `${label} · ${m || "기본 모델"}`)).join("") : optHtml("", `${label} (연결하면 고를 수 있어요)`, null, true)}</optgroup>`).join("");
  const off = Object.keys(CLI_NAMES).filter(n => !now.connected.includes(n)).map(n => CLI_NAMES[n]), t = ai.translate.backend, cloud = t === "claude" || t === "openai", draft = draftOrder(r.draft);
  const polish = `<h4>번역 다듬기</h4><p class="sub">실시간 번역에서 말이 끝난 뒤 크게 보이는 번역이에요. 안 되면 애플 번역이 남아요.</p>${cloud || t === "off" ? `<p>${cloud ? `${t === "claude" ? "Claude" : "OpenAI"} (실패하면 ${escapeHtml(now.translate_model)})` : "꺼짐"} <span class="sub">.env의 TRANSLATE_BACKEND로 정해요</span></p>`
    : `<div class="set-form"><label>Ollama 모델 · ${ol.this_mac ? HERE : "다른 컴퓨터로 글이 가요"} <select class="pk-tr">${ollamaOpts(ol, now.translate_model)}</select></label></div>`}`;
  return `<div class="set-card pick"><h2>어떤 AI를 먼저 쓸까요</h2><p class="sub">1순위부터 쓰고, 안 될 때만 다음 것을 써요.</p>
    <h3>받아쓰기</h3>${sttRows("notes", r)}${sttRows("translate", r)}
    <h4>녹음 후 텍스트로 만들기</h4><p class="sub">이 일은 Whisper로만 할 수 있어서 바꿀 수 없어요.</p><ol class="pk-list">${pkRow(1, whisperName(r), HERE)}</ol>
    <h3>번역</h3>
    <h4>흐린 번역</h4><p class="sub">실시간 번역에서 다듬은 번역이 나오기 전에 먼저 보이는 번역이에요. ${draft.length > 1 ? "NLLB는 더 부정확해서 애플이 안 될 때만 쓰고, 순서는 바꿀 수 없어요." : ".env의 WORKER_DRAFT_MT로 정해요."}</p>
    <ol class="pk-list">${draft.map((n, i) => pkRow(i + 1, n, i ? `${HERE} · 애플이 안 될 때` : HERE + (r.draft.note && draft.length > 1 ? ` · <span class="error-text">${draftDown(r.draft)}</span>` : ""))).join("")}</ol>
    ${polish}
    <h3>요약</h3><p class="sub">1순위부터 쓰고, 만들지 못했을 때만 다음 것으로 처음부터 다시 만들어요. 여기 없는 곳으로는 회의 글을 보내지 않아요.</p>
    <ol class="pk-list pk-sum">${rows || `<li class="sub">요약이 꺼져 있어요 (.env의 SUMMARY_BACKEND=off). 추가하면 켜져요.</li>`}</ol>
    ${o.length < now.order_max ? `<form class="set-form pk-add"><label>${o.length + 1}순위로 추가 <select name="ai"><option value="">고르세요</option>${local ? `<optgroup label="${ol.this_mac ? "이 맥" : "다른 컴퓨터"} (Ollama)">${local}</optgroup>` : ""}${far}</select></label><button class="btn">추가</button></form>` : `<p class="sub">${now.order_max}순위까지 다 찼어요. 바꾸려면 하나를 빼 주세요.</p>`}
    ${off.length ? `<p class="sub">${off.join(", ")}: 아래에서 연결하면 고를 수 있어요.</p>` : ""}</div>`;
}
function bindPick(now, ol) {
  const o = now.order.map(e => ({ backend: e.backend, model: e.model })), name = x => (x.backend === "ollama" ? x.model : CLI_NAMES[x.backend] || "Claude API");
  const away = x => now.company[x.backend] || (x.backend === "anthropic" ? "Anthropic" : x.backend === "ollama" && !ol.this_mac ? "다른 컴퓨터" : "");
  // 회의 글이 새로 나가게 되는 곳마다 묻는다: 순위에 처음 넣을 때, 1순위로 올라와 늘 보내게 될 때 (서버도 같은 것을 확인한다)
  const save = (el, next, done) => {
    const agree = [];
    for (const [i, x] of next.entries()) {
      const to = away(x), added = !o.some(y => y.backend === x.backend);
      if (!to || agree.includes(x.backend) || !(added || (i === 0 && o[0].backend !== x.backend))) continue;
      const when = i ? `${next.slice(0, i).map(name).join(", ")}가 안 되면` : "요약을 만들 때마다";
      if (!confirm(`${when} 회의 글, 제목, 메모, 용어가 ${to}${/[cx]$/.test(to) ? "으로" : "로"} 전송돼요. 소리는 보내지 않아요.\n\n${name(x)}를 ${i + 1}순위로 쓸까요?`)) return openSettings();
      agree.push(x.backend);
    }
    setDo(el, () => safeFetchJson(SET, jsonReq("PUT", { summary_order: next, agree }), 0), done || "순위를 바꿨어요. 다음 요약부터 써요.");
  };
  setBody.querySelectorAll(".pk-sum li[data-i]").forEach(li => {
    const i = +li.dataset.i, swap = j => { const n = [...o]; [n[i], n[j]] = [n[j], n[i]]; return n; };
    li.querySelector(".pk-up").addEventListener("click", e => save(e.target, swap(i - 1)));
    li.querySelector(".pk-down").addEventListener("click", e => save(e.target, swap(i + 1)));
    li.querySelector(".pk-del").addEventListener("click", e => save(e.target, o.filter((_, k) => k !== i), `${name(o[i])}를 순위에서 뺐어요.`));
    const m = li.querySelector(".pk-model");
    if (m) m.addEventListener("change", () => save(m, o.map((x, k) => (k === i ? { ...x, model: m.value } : x))));
  });
  setBody.querySelectorAll(".pk-stt[data-to]").forEach(b => b.addEventListener("click", () => {
    const { kind, to } = b.dataset;
    if (to === "whisper" && !confirm(`${STT_JOBS[kind].title}에 Whisper를 먼저 쓰면 글이 늦게 뜨고 노트북이 뜨거워질 수 있어요.\n\nWhisper를 1순위로 쓸까요? (그러면 Whisper만 쓰고 애플로는 넘어가지 않아요)`)) return;
    setDo(b, () => safeFetchJson(SET, jsonReq("PUT", { [kind + "_stt"]: to }), 0), `${to === "whisper" ? "Whisper를" : "애플을"} 먼저 써요. 다음 녹음부터예요.`);
  }));
  const add = $s(".pk-add"), tr = $s(".pk-tr");
  if (add) add.addEventListener("submit", e => {
    e.preventDefault();
    const [backend, model] = add.ai.value.split(/\|(.*)/s);
    if (!backend) { setStatus("추가할 AI를 골라 주세요"); return; }
    save(add.querySelector("button"), [...o, { backend, model }]);
  });
  if (tr) tr.addEventListener("change", () => setDo(tr, () => safeFetchJson(SET, jsonReq("PUT", { translate_model: tr.value }), 0), "다음 번역부터 이 모델로 해요."));
}

// ---------- AI 연결 ----------
const offNote = what => (workerOff ? `<div class="set-note set-off" data-what="${attr(what)}">${workerOffHtml(what)}</div>` : "");
const state = (on, t) => `<span class="set-state${on ? " on" : ""}">${t}</span>`;
async function drawAi(fresh) {
  const [ai, ol, pull, now, models] = await Promise.all([safeFetchJson(`${SET}/ai${fresh ? "?fresh=true" : ""}`, undefined, 0), safeFetchJson(SET + "/ollama", undefined, 0), safeFetchJson(SET + "/ollama/pull", undefined, 0), safeFetchJson(SET, undefined, 0), safeFetchJson(SET + "/models", undefined, 0), checkWorker()]);
  takeSettings(now);
  if (setTab !== "ai" || page !== "settings") return;
  const cli = name => {
    const s = ai.cli && ai.cli[name], label = name === "claude" ? "Claude" : "Codex", on = now.connected.includes(name), using = now.order.some(e => e.backend === name);
    const head = t => `<h2>${label} ${t}</h2><p class="sub">이 맥에 깔린 ${name} 프로그램과 거기에 된 로그인을 그대로 써요. 요약에만 쓰고, 순위에 넣기 전에는 아무것도 보내지 않아요.</p>`;
    if (!s) return `<div class="set-card">${head(state(false, "확인 못 함"))}<p>${escapeHtml(ai.why || "")}</p></div>`;
    const why = !s.installed ? `이 맥에 ${name} 프로그램이 없어요.` : !s.logged_in ? `로그인이 안 돼 있어요. 터미널에서 <code>${escapeHtml(s.login_cmd)}</code> 를 실행한 뒤 '다시 확인'을 눌러 주세요.` : "";
    return `<div class="set-card" data-cli="${name}">${head(state(on && !why, on ? (why ? "연결됨 · 로그인 필요" : using ? "연결됨 · 요약 순위에 있음" : "연결됨") : "연결 안 함"))}
      <p>${s.installed ? `설치됨 ${escapeHtml(s.version)} · ${s.logged_in ? `로그인됨${s.method ? ` (${escapeHtml(s.method)})` : ""}` : "로그인 안 됨"}` : "설치 안 됨"}</p>${why ? `<p>${why}</p>` : ""}
      <div class="set-btns">${on ? `<button class="btn cli-off">연결 끊기</button>` : `<button class="btn btn-primary cli-on"${why ? " disabled" : ""}>연결</button>`}
        <button class="btn cli-check" title="'안녕' 한마디만 보내 답이 오는지 봐요"${why || !on ? " disabled" : ""}>연결 확인</button></div><p class="sub cli-out" role="status">${on && !using ? "요약에 쓰려면 맨 위의 순위에 추가해 주세요." : ""}</p></div>`;
  };
  const t = ai.translate, cloud = [["Claude", "claude", t.claude_key, t.claude_model, "ANTHROPIC_API_KEY"], ["OpenAI", "openai", t.openai_key, t.openai_model, "OPENAI_API_KEY"]];
  setBody.innerHTML = offNote("받아쓰기와 번역이 되지 않고, Claude·Codex도 이 프로그램을 거쳐 연결해요.") + pickCard(now, ai, ol, models) + cli("claude") + cli("codex") + `
    <div class="set-btns"><button class="btn ai-fresh">설치·로그인 다시 확인</button></div>
    <div class="set-card"><h2>Ollama ${state(ol.ok, ol.ok ? `연결됨 · 모델 ${ol.models.length}개` : "연결 안 됨")}</h2><p class="sub">내 컴퓨터에서 AI 모델을 돌리는 프로그램이에요. 요약, 번역, 용어집이 써요.</p>
      <form class="set-form ol-url"><label>주소 <input name="url" value="${attr(ol.url)}" autocomplete="off" spellcheck="false" inputmode="url"></label><button class="btn">저장하고 확인</button></form>
      ${ol.this_mac ? "" : `<p class="sum-warn">이 맥 밖의 컴퓨터예요. 요약·번역할 회의 글이 그 컴퓨터로 가요.</p>`}${ol.ok ? "" : `<p class="error-text">${escapeHtml(ol.why)}</p>`}
      <h3>깔린 모델</h3><ul class="ol-list">${ol.models.map(m => `<li><span>${escapeHtml(m.name)}</span><span class="sub">${gb(m.size)}</span></li>`).join("") || `<li class="sub">없음</li>`}</ul>
      <h3>새 모델 받기</h3><form class="set-form ol-new"><label>이름 <input name="name" placeholder="예: gemma4:12b" autocomplete="off" spellcheck="false" autocapitalize="off"></label><button class="btn"${ol.ok ? "" : " disabled"}>크기 확인</button></form>
      <p class="sub">이름은 <a href="https://ollama.com/search" target="_blank" rel="noreferrer">ollama.com</a>에서 찾아요. 크기를 보고 [받기]를 눌러야 받아요.</p><div class="ol-look"></div></div>
    <div class="set-card"><h2>클라우드 번역 ${state(t.backend === "claude" || t.backend === "openai", t.backend === "claude" || t.backend === "openai" ? "켜짐" : "꺼짐")}</h2>
      <p>${cloud.map(([n, b, key, m]) => `${n}: ${key ? "키 있음" : "키 없음"}${t.backend === b ? " · 쓰는 중" : ""} (${escapeHtml(m)})`).join("<br>")}</p>
      <details><summary>켜는 방법</summary><p class="sub">실시간 번역을 인터넷의 모델로 하는 방식이에요. 화면에서는 켤 수 없어요. 프로그램 폴더의 <code>.env</code>에 <code>TRANSLATE_BACKEND=claude</code>(또는 <code>openai</code>)와 <code>${cloud[0][4]}</code>(또는 <code>${cloud[1][4]}</code>)를 적고 <code>./vn.sh restart --local</code> 로 다시 시작해요. 켜면 받아쓴 문장과 바로 앞 몇 줄, 용어가 그 회사로 가요. 소리는 보내지 않아요. 위의 Claude·Codex 연결과는 따로예요.</p></details></div>`;

  bindPick(now, ol);
  $s(".ai-fresh").addEventListener("click", e => { e.target.disabled = true; e.target.textContent = "확인하는 중..."; drawAi(true).catch(x => setStatus(x.message)); });
  setBody.querySelectorAll("[data-cli]").forEach(card => {
    const name = card.dataset.cli, label = name === "claude" ? "Claude" : "Codex", on = (q, f) => { const b = card.querySelector(q); if (b) b.addEventListener("click", () => f(b)); };
    on(".cli-on", b => {
      const known = now.consent.includes(name);
      if (!known && !confirm(`요약 순위에 ${label}를 넣으면 회의 글, 제목, 메모, 용어가 ${now.company[name]}${name === "codex" ? "로" : "으로"} 전송돼요. 소리는 보내지 않아요.\n\n연결할까요? (연결만으로는 보내지 않아요)`)) return;
      setDo(b, () => safeFetchJson(`${SET}/ai/${name}`, jsonReq("POST", { ok: true }), 0), `${label}를 연결했어요. 맨 위의 순위에 추가하면 요약에 써요.`);
    });
    on(".cli-off", b => setDo(b, () => safeFetchJson(`${SET}/ai/${name}`, { method: "DELETE" }, 0), `${label} 연결을 끊었어요. ${label} 프로그램의 로그인은 그대로예요.`));
    on(".cli-check", b => setDo(b, () => safeFetchJson(`${SET}/ai/${name}/check`, jsonReq("POST"), 0), "", r => {
      card.querySelector(".cli-out").textContent = `답이 왔어요${r.model ? ` · ${r.model}` : ""} · ${r.sec}초`;
      b.disabled = false;
      b.textContent = "연결 확인";
    }));
  });
  $s(".ol-url").addEventListener("submit", e => {
    e.preventDefault();
    const url = e.target.url.value.trim(), b = e.target.querySelector("button"), put = ok => safeFetchJson(SET, jsonReq("PUT", { ollama_url: url, ok }), 0);
    setDo(b, () => put(false).catch(x => {
      if (!x.message.startsWith("이 맥 밖의")) throw x;
      if (!confirm(`${url}\n\n이 맥 밖의 주소예요. 저장하면 요약·번역할 회의 글이 그 컴퓨터로 전송돼요. 바꿀까요?`)) throw new Error("주소를 바꾸지 않았어요");
      return put(true);
    }), "Ollama 주소를 저장했어요. 다음 요약·번역부터 써요.");
  });
  $s(".ol-new").addEventListener("submit", e => {
    e.preventDefault();
    const name = e.target.name.value.trim(), b = e.target.querySelector("button");
    if (name) setDo(b, () => safeFetchJson(`${SET}/ollama/size?name=${encodeURIComponent(name)}`, undefined, 0), "", r => { b.disabled = false; b.textContent = "크기 확인"; drawLook(r); });
  });
  if (pull.state) drawPull(pull);
}

function drawLook(r) {
  const notes = [r.have && "이미 깔려 있어요. 받으면 새 버전으로 바뀔 수 있어요.", !r.this_mac && "다른 컴퓨터에 받아요. 그 컴퓨터의 남은 용량은 알 수 없어요.", r.full && "남은 용량이 모자라요.",
    r.heavy === "too" && `이 맥의 메모리(${Math.round(r.mem / 2 ** 30)}GB)로는 돌지 않을 수 있어요.`, r.heavy === "heavy" && `이 맥의 메모리(${Math.round(r.mem / 2 ** 30)}GB)에 무거워요. 요약하는 동안 다른 프로그램이 느려질 수 있어요.`].filter(Boolean);
  $s(".ol-look").innerHTML = `<div class="ol-box"><b>${escapeHtml(r.name)}</b><p>받을 크기 ${gb(r.size)} · 남은 용량 ${gb(r.free)}</p>${notes.map(n => `<p class="sum-warn">${n}</p>`).join("")}
    <div class="set-btns"><button class="btn btn-primary ol-get"${r.full ? " disabled" : ""}>받기</button></div></div>`;
  $s(".ol-get").addEventListener("click", e => setDo(e.target, () => safeFetchJson(SET + "/ollama/pull", jsonReq("POST", { name: r.name }), 0), "", drawPull));
}
function drawPull(p) {
  const box = $s(".ol-look"), pct = p.total ? Math.min(100, Math.floor(p.done / p.total * 100)) : 0;
  if (!box || setTab !== "ai" || page !== "settings") return;
  const end = { done: "다 받았어요. 맨 위에서 고를 수 있어요.", stopped: "받기를 취소했어요. 다시 받으면 이어서 받아요.", error: `받지 못했어요: ${p.error || ""}` }[p.state];
  box.innerHTML = `<div class="ol-box" role="status"><b>${escapeHtml(p.name)}</b>${end ? `<p${p.state === "error" ? ` class="error-text"` : ""}>${escapeHtml(end)}</p>`
    : `<div class="progress"><i style="width:${pct}%"></i></div><p class="sub">${gb(p.done)} / ${gb(p.total)} (${pct}%)</p><div class="set-btns"><button class="btn ol-stop">취소</button></div>`}</div>`;
  if (end) return;
  box.querySelector(".ol-stop").addEventListener("click", e => setDo(e.target, () => safeFetchJson(SET + "/ollama/pull", { method: "DELETE" }, 0), "", () => {}));
  pullTimer = setTimeout(async () => {
    try {
      const n = await safeFetchJson(SET + "/ollama/pull", undefined, 2);
      if (n.state === "done" && setTab === "ai" && page === "settings") drawAi(); else drawPull(n);
    } catch (e) { setStatus("받기 상태를 읽지 못했어요: " + e.message); }
  }, 1000);
}

// ---------- 모델 ----------
async function drawModels() {
  const [r, ol, now] = await Promise.all([safeFetchJson(SET + "/models", undefined, 0), safeFetchJson(SET + "/ollama", undefined, 0), safeFetchJson(SET, undefined, 0), checkWorker()]);
  takeSettings(now);
  if (setTab !== "models" || page !== "settings") return;
  const here = ol.this_mac ? "이 맥 (Ollama, GPU)" : "다른 컴퓨터 (Ollama)", go = `<button class="btn md-go">AI 연결에서 바꾸기</button>`;
  const order = now.order, usable = e => (e.backend === "ollama" ? ol.ok : e.backend === "anthropic" || !workerOff);
  const cloud = r.translate === "claude" || r.translate === "openai";
  const wh = escapeHtml(whisperName(r)), draft = draftOrder(r.draft), ranked = a => (a.length > 1 ? a.map((n, i) => `${i + 1}순위 ${escapeHtml(n)}`).join("<br>") : escapeHtml(a[0]));
  const sttRow = (kind, when) => {
    const sts = r.stt[kind], only = whisperOnly(sts), down = appleDown(sts);
    return [STT_JOBS[kind].title, only ? `${wh}만` : ranked([APPLE_STT, whisperName(r)]), only ? "이 맥 (GPU)" : "이 맥", when, `${only ? "Whisper만 쓰고, 안 돼도 애플로 넘어가지 않아요." : down ? `지금은 애플을 못 써서 Whisper로 해요 (${escapeHtml(down)}).` : "애플이 안 될 때만 Whisper로 넘어가요."} ${go}`];
  };
  const rows = [
    sttRow("notes", "녹음하면서 화면에 글을 보여 줄 때"),
    sttRow("translate", "실시간 번역에서 말을 글로 바꿀 때"),
    ["녹음 후 텍스트로 만들기", wh, "이 맥 (GPU)", "[텍스트로 만들기]를 눌러 녹음 전체를 다시 들을 때. 실시간 번역에서 외국어를 한 번 더 확인할 때", "이 일은 Whisper로만 할 수 있어서 바꿀 수 없어요"],
    ["말소리 찾기", "Silero VAD", "이 맥 (CPU)", "조용한 곳을 건너뛰고, 없는 말을 지어낸 줄을 걸러 낼 때", "바꿀 수 없어요"],
    ["화자 구분", r.speaker === "ecapa" ? "ECAPA" : "CAM++", "이 맥 (CPU)", "누가 말했는지 목소리로 나눌 때", "바꿀 수 없어요"],
    ["흐린 번역", ranked(draft), draft.length > 1 ? "이 맥" : "이 맥 (CPU)", "실시간 번역에서 다듬은 번역이 나오기 전 흐리게 보이는 번역", draft.length > 1 ? `${r.draft.note ? `${draftDown(r.draft)}. ` : ""}NLLB는 더 부정확해서 애플이 안 될 때만 쓰고, 순서는 바꿀 수 없어요.` : ".env의 WORKER_DRAFT_MT로 정해요"],
    ["번역 다듬기", cloud ? `${r.translate === "claude" ? "Claude" : "OpenAI"} (실패하면 ${escapeHtml(r.translate_model)})` : r.translate === "off" ? "꺼짐" : escapeHtml(r.translate_model), cloud ? "인터넷" : here, "실시간 번역에서 말이 끝난 뒤 크게 보이는 번역. 외국어 줄에 한국어 번역을 붙일 때", cloud || r.translate === "off" ? ".env의 TRANSLATE_BACKEND로 정해요" : `안 되면 애플 번역이 남아요. ${go}`],
    ["요약", order.length ? order.map((e, i) => `${i + 1}순위 ${escapeHtml(e.name)}`).join("<br>") : "꺼짐", [...new Set(order.map(e => (e.company ? `인터넷 (${e.company})` : here)))].join("<br>") || "-", "[요약 만들기]를 눌러 간략·상세 요약을 만들 때", `앞의 것이 안 될 때만 다음 것으로 넘어가요. ${go}`],
    ["용어집 채우기", escapeHtml(r.glossary_model || "꺼짐"), here, "요약을 처음 만든 뒤 회의 글에서 업무 용어를 고를 때", "요약 순위에 든 첫 Ollama 모델을 같이 써요(없으면 마지막으로 고른 것). 요약을 Claude·Codex로 해도 이 일은 Ollama가 해요."],
  ];
  // 쓸 수 있나: 번역까지는 받아쓰기 프로그램이 켜져 있거나 저절로 켜질 수 있어야 하고, 번역·요약·용어집은 Ollama도 있어야 한다
  rows.forEach((row, i) => {
    const needOll = i === 8 || (i === 6 && !cloud);
    const on = i === 7 ? order.some(usable) : !(i < 7 && workerOff) && !(needOll && !ol.ok);
    row[2] += `<br>${state(on, on ? "쓸 수 있음" : "꺼짐")}`;
  });
  const heads = ["하는 일", "지금 쓰는 모델", "도는 곳", "언제 쓰나", "바꾸는 방법"];
  setBody.innerHTML = `${offNote("받아쓰기, 화자 구분, 번역, Claude·Codex가 되지 않아요. 녹음은 저장돼요.")}
    ${ol.ok ? "" : `<p class="set-note">${escapeHtml(ol.why)}</p>`}
    <table class="md"><thead><tr>${heads.map(h => `<th scope="col">${h}</th>`).join("")}</tr></thead><tbody>${rows.map(row => `<tr>${row.map((c, i) => i ? `<td data-h="${heads[i]}">${c}</td>` : `<th scope="row">${c}</th>`).join("")}</tr>`).join("")}</tbody></table>
    <div class="set-card"><h2>바꾸는 순서</h2><ol><li>'AI 연결'에서 Claude·Codex를 연결하거나 Ollama에 새 모델을 받아요.</li><li>같은 화면 맨 위의 '어떤 AI를 먼저 쓸까요'에서 받아쓰기·요약의 순위와 번역 모델을 골라요.</li><li>다음 녹음과 다음에 만드는 것부터 써요. 하고 있는 녹음은 바뀌지 않아요. 만들고 있던 요약과 번역은 시작할 때 정한 대로 끝나요(그 사이 순위에서 뺀 곳으로는 보내지 않아요).</li></ol>
      <p class="sub">요약 순위에 Claude나 Codex를 넣으면 회의 글이 인터넷으로 나가요. 나머지 일은 바뀌지 않아요.</p></div>
    <div class="set-btns"><button class="btn danger set-reset"${now.saved ? "" : " disabled"}>처음 설정으로</button><span class="sub">받아쓰기·요약 순위, 번역 모델, Ollama 주소, Claude·Codex 연결을 처음으로 돌려요. 글자 크기와 회의는 그대로예요.</span></div>`;
  setBody.querySelectorAll(".md-go").forEach(b => b.addEventListener("click", () => openSettings("ai")));
  $s(".set-reset").addEventListener("click", e => {
    if (confirm("받아쓰기·요약 순위, 번역 모델, Ollama 주소, Claude·Codex 연결을 처음 설정으로 돌릴까요? 받은 모델과 각 프로그램의 로그인은 지워지지 않아요.")) setDo(e.target, () => safeFetchJson(SET + "/reset", jsonReq("POST"), 0), "처음 설정으로 돌렸어요.");
  });
}
