// 왼쪽 [달력]: 녹음한 날에 점(여럿이면 개수)을 찍고, 날짜를 누르면 그날 회의의 시간과 제목을 보여 준다.
// app.js의 allItems·filtered()·openRecording()을 쓴다. 날짜는 기기의 시간대와 상관없이 한국 시간으로 센다.
const calEl = document.querySelector(".cal");
const KST_MS = 9 * 36e5, WEEK = "일월화수목금토";
let calOn = false;
try { calOn = localStorage.getItem("vn.side") === "cal"; } catch { /* 목록으로 */ }
// 한국 시각을 UTC 자리에 담은 Date: 읽을 때는 getUTC…만 쓴다
const kstDate = iso => new Date((iso ? new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : iso + "Z") : new Date()).getTime() + KST_MS);
const keyOf = d => d.toISOString().slice(0, 10);
let calDay = keyOf(kstDate());

function calItems() {
  const days = {};
  filtered().forEach(i => {
    const d = kstDate(i.created_at);
    if (!isNaN(d)) (days[keyOf(d)] = days[keyOf(d)] || []).push({ i, hm: d.toISOString().slice(11, 16) });
  });
  Object.values(days).forEach(x => x.sort((a, b) => a.i.created_at < b.i.created_at ? -1 : 1));
  return days;
}

function drawCal() {
  histListEl.hidden = calOn;
  calEl.hidden = !calOn;
  document.querySelectorAll(".side-seg button").forEach(b => {
    b.classList.toggle("active", (b.dataset.v === "cal") === calOn);
    b.setAttribute("aria-pressed", String((b.dataset.v === "cal") === calOn));
  });
  if (!calOn) return;
  const days = calItems(), today = keyOf(kstDate()), sel = new Date(calDay + "T00:00:00Z");
  const y = sel.getUTCFullYear(), m = sel.getUTCMonth(), last = new Date(Date.UTC(y, m + 1, 0)).getUTCDate();
  const cells = Array(new Date(Date.UTC(y, m, 1)).getUTCDay()).fill("<span></span>");
  for (let n = 1; n <= last; n++) {
    const d = new Date(Date.UTC(y, m, n)), key = keyOf(d), c = (days[key] || []).length;
    cells.push(`<button data-day="${key}" class="${[key === calDay && "sel", key === today && "today"].filter(Boolean).join(" ")}" tabindex="${key === calDay ? 0 : -1}" aria-pressed="${key === calDay}"
      aria-label="${m + 1}월 ${n}일 ${WEEK[d.getUTCDay()]}요일${key === today ? ", 오늘" : ""}${c ? `, 녹음 ${c}개` : ""}">${n}${c ? `<i class="${c > 1 ? "n" : ""}">${c > 1 ? c : ""}</i>` : ""}</button>`);
  }
  const had = calEl.contains(document.activeElement) && document.activeElement;
  const back = had && (had.dataset.day ? ".cal-grid [tabindex='0']" : had.dataset.id ? `[data-id="${had.dataset.id}"]` : had.className && "." + had.className.split(" ").pop());
  const list = days[calDay] || [];
  calEl.innerHTML = `<div class="cal-head"><button class="btn btn-text cal-prev" aria-label="이전 달">‹</button><b aria-live="polite">${y}년 ${m + 1}월</b><button class="btn btn-text cal-next" aria-label="다음 달">›</button><button class="btn btn-text cal-today">오늘</button></div>
    <div class="cal-week" aria-hidden="true">${[...WEEK].map(w => `<span>${w}</span>`).join("")}</div><div class="cal-grid" role="group" aria-label="${y}년 ${m + 1}월">${cells.join("")}</div>
    <div class="cal-sel">${m + 1}월 ${sel.getUTCDate()}일 ${WEEK[sel.getUTCDay()]}요일</div>
    <div class="cal-list">${list.map(({ i, hm }) => `<button class="cal-item${i.id === viewedId && page === "notes" ? " active" : ""}" data-id="${i.id}"><span class="cal-hm">${hm}</span><span>${escapeHtml(i.title || "제목 없음" + (i.duration ? ` · ${fmtDur(i.duration)}` : ""))}</span></button>`).join("")
      || `<div class="empty-hint">이날은 녹음이 없어요.</div>`}</div>`;
  const f = back && calEl.querySelector(back);
  if (f) f.focus({ preventScroll: true });
}
function calGo(key) { calDay = key; drawCal(); }
// 달을 옮기면 그 달에서 마지막으로 녹음한 날을, 없으면 1일을 고른다
function calMonth(step) {
  const d = new Date(calDay + "T00:00:00Z"), key = keyOf(new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + step, 1)));
  calGo(Object.keys(calItems()).filter(k => k.slice(0, 7) === key.slice(0, 7)).sort().pop() || key);
}
calEl.addEventListener("click", e => {
  const b = e.target.closest("button");
  if (!b) return;
  if (b.dataset.day) calGo(b.dataset.day);
  else if (b.dataset.id) openRecording(b.dataset.id);
  else if (b.classList.contains("cal-today")) calGo(keyOf(kstDate()));
  else calMonth(b.classList.contains("cal-prev") ? -1 : 1);
});
calEl.addEventListener("keydown", e => {
  if (!e.target.dataset.day) return;
  const step = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 }[e.key];
  if (step) calGo(keyOf(new Date(Date.parse(calDay + "T00:00:00Z") + step * 864e5)));
  else if (e.key === "PageUp" || e.key === "PageDown") calMonth(e.key === "PageUp" ? -1 : 1);
  else return;
  e.preventDefault();
});
document.querySelectorAll(".side-seg button").forEach(b => b.addEventListener("click", () => {
  calOn = b.dataset.v === "cal";
  try { localStorage.setItem("vn.side", b.dataset.v); } catch { /* 이번에만 */ }
  drawCal();
}));
