// 시작 화면 아래의 움직이는 사용법 카드. 장면은 guide.css의 애니메이션으로 움직이고, 기본 모습이 다 끝난 그림이라 멈추면 그 그림이 남는다.
// 화면이 처음 보일 때 한 바퀴만 돌고 멈춘다 (계속 돌면 노트북이 뜨거워진다). 이름을 누르면 그 장면만 다시 보여 준다.
// 녹음이 시작되거나, 가려지거나, 탭이 숨으면 바로 멈추고, "동작 줄이기" 설정이면 움직이지 않는다
(() => {
  const PHONE = /Android|iPhone|iPad|Mobile/.test(navigator.userAgent) || (/Mac/.test(navigator.platform) && navigator.maxTouchPoints > 1);
  const still = matchMedia("(prefers-reduced-motion: reduce)");
  const H = 200;
  // 나오는 차례는 --d(초)로 적는다
  const at = d => `style="--d:${d}s"`;
  const words = (text, from, step = 0.16) => text.split(" ").map((w, i) => `<span class="gd-in" ${at((from + i * step).toFixed(2))}>${w}</span>`).join(" ");
  // 읽히지 않는 QR 모양: 세 모서리와 아무렇게나 찍은 점
  const qr = () => {
    let out = "", n = 7;
    for (let y = 0; y < 17; y++) for (let x = 0; x < 17; x++) {
      n = (n * 73 + 41) % 1009;
      if (!((x < 6 || x > 10) && y < 6) && !(x < 6 && y > 10) && n % 5 < 2) out += `M${x} ${y}h1v1h-1z`;
    }
    const eye = (x, y) => `<path d="M${x} ${y}h5v5h-5zM${x + 1} ${y + 1}v3h3v-3z" fill-rule="evenodd"/>`;
    return `<svg class="gd-qr" viewBox="-1 -1 19 19">${eye(0, 0)}${eye(12, 0)}${eye(0, 12)}<path d="${out}"/></svg>`;
  };
  const wave = `<div class="gd-wave">${[10, 22, 15, 30, 19, 34, 24, 12, 28, 17, 32, 14, 23, 11].map((h, i) => `<i style="height:${h}px;--d:${(0.9 + i * 0.05).toFixed(2)}s"></i>`).join("")}</div>`;
  const SCENES = {
    notes: [
      { name: "말이 글로", sec: 4.2, text: "녹음 시작을 누르면 말하는 대로 글이 나와요.", html: `
        <div class="gd-row"><div class="gd-btn swap"><span class="a">● 녹음 시작</span><span class="b">■ 녹음 중지</span></div>${wave}</div>
        <div class="gd-lines"><p>${words("다음 주 발표 자료부터 정할까요?", 1.3)}</p><p>${words("네, 초안은 제가 만들게요.", 2.4)}</p></div>` },
      { name: "화자 구분", sec: 4.2, text: "목소리로 화자를 나눠요. 이름을 적으면 그 사람 말이 모두 바뀌어요.", html: `
        <div class="gd-lines talk">${[["민지", 1, "발표 자료부터 정할까요?"], ["준호", 2, "초안은 제가 만들게요."], ["민지", 1, "그럼 수요일에 같이 봐요."]].map(([who, n, t], i) =>
          `<p class="gd-in s${n}" ${at(0.2 + i * 0.45)}><b class="swap" ${at(2.1 + n * 0.35)}><span class="a">화자 ${n}</span><span class="b">${who}</span></b>${t}</p>`).join("")}</div>` },
      { name: "요약", sec: 4, text: "멈춘 뒤 [요약 만들기]를 누르면 결정한 일과 할 일을 정리해요.", html: `
        <div class="gd-two"><div class="gd-paper gray"><i></i><i></i><i></i><i></i><i></i><i></i></div><span class="gd-arrow gd-in" ${at(0.7)}>→</span>
        <div class="gd-paper sum gd-in" ${at(1)}><b>결정</b><p class="gd-in" ${at(1.5)}>수요일에 초안 함께 보기</p><b>할 일</b><p class="gd-in" ${at(2.1)}>☐ 준호: 발표 초안</p><p class="gd-in" ${at(2.6)}>☐ 민지: 회의실 잡기</p></div></div>` },
      { name: "휴대폰", phone: false, sec: 4, text: "Voice Notes 아이콘의 [휴대폰에서 접속]을 눌러 QR을 찍으면 휴대폰으로 녹음해요.", html: `
        <div class="gd-two"><div class="gd-qrbox">${qr()}<i class="gd-scan"></i></div><span class="gd-arrow gd-in" ${at(1.7)}>→</span>
        <div class="gd-phone gd-in" ${at(2)}><small>어떤 회의인가요?</small><i></i><i></i><span class="gd-btn">● 녹음 시작</span></div></div>` },
    ],
    translate: [
      { name: "언어 고르기", sec: 3.6, text: "말하는 언어를 고르고 번역 시작을 누르세요.", html: `
        <div class="gd-col"><div class="gd-select swap" ${at(1)}><span class="a">영어 → 한국어</span><span class="b">일본어 → 한국어</span></div>
        <div class="gd-btn gd-full tap" ${at(2)}>● 번역 시작</div></div>` },
      { name: "한국어로 크게", sec: 4.6, text: "외국어 한 마디가 끝나면 한국어로 크게 보여 줘요.", html: `
        <div class="gd-lines big"><p><small>${words("Could we move the demo to Friday?", 0.3, 0.12)}</small><strong class="gd-in" ${at(1.5)}>시연을 금요일로 옮길 수 있을까요?</strong></p>
        <p><small>${words("The new version is almost ready.", 2.3, 0.12)}</small><strong class="gd-in" ${at(3.3)}>새 버전이 거의 준비됐어요.</strong></p></div>` },
      { name: "화상 회의", phone: false, sec: 4, text: "번역 설정에서 켜면 화상 회의 상대의 목소리도 함께 받아요.", html: `
        <div class="gd-two mix"><div class="gd-src"><div class="gd-meet gd-in" ${at(0.2)}><i></i><i></i><i></i><i></i></div><small>회의 탭 소리</small></div>
        <span class="gd-arrow gd-in" ${at(1.1)}>＋</span><div class="gd-src"><div class="gd-mic gd-in" ${at(0.8)}><svg viewBox="0 0 24 24"><path d="M12 14c1.66 0 3-1.34 3-3V5c0-1.66-1.34-3-3-3S9 3.34 9 5v6c0 1.66 1.34 3 3 3zm5-3c0 2.76-2.24 5-5 5s-5-2.24-5-5H5c0 3.53 2.61 6.43 6 6.92V21h2v-3.08c3.39-.49 6-3.39 6-6.92h-2z"/></svg></div><small>내 마이크</small></div>
        <span class="gd-arrow gd-in" ${at(1.7)}>→</span><div class="gd-out gd-in" ${at(2)}><strong>한국어 번역</strong></div></div>` },
      { name: "녹음과 오가기", sec: 4.2, text: "도중에 위쪽 탭을 바꿔도 같은 녹음으로 이어져요.", html: `
        <div class="gd-col"><div class="gd-tabs"><i class="gd-knob"></i><b>녹음</b><b>번역</b></div><div class="gd-track"><i class="n"></i><i class="t"></i><i class="n last"></i></div><small class="gd-in" ${at(3)}>녹음 하나에 모두 저장돼요</small></div>` },
    ],
  };

  const all = [];
  const fold = on => { try { localStorage.setItem("vn.guide", on ? "0" : "1"); } catch { /* 기억만 못 한다 */ } };
  let folded = false;
  try { folded = localStorage.getItem("vn.guide") === "0"; } catch { /* 펴 둔다 */ }

  document.querySelectorAll(".guide").forEach(root => {
    const scenes = SCENES[root.dataset.guide].filter(s => !(PHONE && s.phone === false));
    root.innerHTML = `<button class="gd-fold"><span class="gd-tri" aria-hidden="true"></span>사용법</button>
      <div class="gd-body"><div class="gd-chips">${scenes.map(s => `<button class="gd-chip">${s.name}<i></i></button>`).join("")}</div>
      <div class="gd-stage" aria-hidden="true"><div class="gd-st">${scenes.map(s => `<div class="gd-scene" hidden>${s.html}</div>`).join("")}</div></div>
      <p class="gd-text"></p></div>`;
    const $ = q => root.querySelector(q);
    const chips = [...root.querySelectorAll(".gd-chip")], views = [...root.querySelectorAll(".gd-scene")];
    const foldBtn = $(".gd-fold"), body = $(".gd-body"), stage = $(".gd-stage"), st = $(".gd-st");
    let timer = null, toured = false, seen = false;

    // 무대는 고정 크기로 그리고 폭에 맞춰 통째로 줄인다. 좁은 화면에서는 글이 너무 작아지지 않게 무대도 좁게 잡는다
    new ResizeObserver(() => {
      const w = stage.clientWidth;
      if (!w) return;
      const W = w < 440 ? 340 : 520, k = Math.min(1, w / W);
      st.style.width = `${W}px`;
      st.style.transform = `translateX(${(w - W * k) / 2}px) scale(${k})`;
      stage.style.height = `${H * k}px`;
    }).observe(stage);

    const can = () => seen && !folded && !still.matches && !document.hidden && !document.body.classList.contains("recording");
    const show = i => {
      chips.forEach((c, j) => { c.classList.toggle("on", j === i); c.setAttribute("aria-pressed", String(j === i)); c.style.setProperty("--sec", `${scenes[i].sec}s`); });
      views.forEach((v, j) => { v.hidden = j !== i; });
      $(".gd-text").textContent = scenes[i].text;
    };
    const stop = () => { clearTimeout(timer); timer = null; root.classList.remove("play"); };
    const play = (i, then) => {
      stop();
      show(i);
      if (!can()) return;
      void root.offsetWidth;  // 같은 장면도 처음부터 다시
      root.classList.add("play");
      timer = setTimeout(() => { stop(); if (then) then(); }, scenes[i].sec * 1000);
    };
    const tour = () => {
      if (toured || !can()) return;
      toured = true;
      const step = i => play(i, () => { if (i + 1 < scenes.length) step(i + 1); });
      step(0);
    };
    const draw = () => { foldBtn.setAttribute("aria-expanded", String(!folded)); body.hidden = folded; if (folded) { stop(); seen = false; } };
    chips.forEach((c, i) => c.addEventListener("click", () => { toured = true; play(i); }));
    foldBtn.addEventListener("click", () => { folded = !folded; fold(folded); all.forEach(g => g.draw()); });
    new IntersectionObserver(es => { seen = es[es.length - 1].intersectionRatio >= 0.5; if (seen) tour(); else stop(); }, { threshold: [0, 0.5] }).observe(stage);
    all.push({ draw, stop, tour });
    show(0);
    draw();
  });

  const stopAll = () => all.forEach(g => g.stop());
  document.addEventListener("visibilitychange", () => (document.hidden ? stopAll() : all.forEach(g => g.tour())));
  document.addEventListener("click", e => { if (e.target.closest(".rec-btn, .tr-rec-btn, .resume-btn")) stopAll(); }, true);
  new MutationObserver(() => { if (document.body.classList.contains("recording")) stopAll(); }).observe(document.body, { attributeFilter: ["class"] });
  still.addEventListener("change", () => { if (still.matches) stopAll(); });
})();
