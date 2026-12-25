"""폰 크기에서 모든 화면을 열어 넘침·겹침·잘린 글·작은 단추를 찾는다 (가짜 서버·가짜 마이크·지어낸 회의, 크기마다 15초쯤).
사용법: PLAYWRIGHT_BROWSERS_PATH=bench/.pw/browsers python bench/scripts/phone_ui_check.py <스크린샷 폴더> [360 | 390 | 430 | 844]
"""
import functools
import json
import os
import sys
import time
import wave
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fake_server import A, URL
from playwright.sync_api import sync_playwright

print = functools.partial(print, flush=True)
OUT, PART = Path(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else ""
OUT.mkdir(parents=True, exist_ok=True)
SIZES = [(360, 740), (390, 844), (430, 932), (844, 390)]
UA = "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"

# ---------- 지어낸 회의 ----------
TALK = ["다음 주 발표 자료부터 정할까요?", "네, 초안은 제가 만들게요. 수요일 오전까지 공유하고, 의견을 받아서 목요일에 한 번 더 고치겠습니다.",
        "좋아요. 회의실은 3층으로 잡아 둘게요.", "참고로 https://example.com/very/long/address/that/does/not/break/easily 에 지난 자료가 있어요."]
now = datetime.now(timezone.utc)
for n, (title, extra) in enumerate([("발표 준비 회의", {}), ("아주 긴 제목을 가진 회의: 하반기 계획과 예산, 그리고 그 밖의 여러 가지 이야기", {}),
                                    ("버린 회의", {"deleted_at": now.isoformat()})]):
    rid = f"2026010{n + 1}_100000_aaaaa{n}"
    lines = [{"speaker": i % 3 + 1, "start": i * 6.0, "end": i * 6.0 + 5, "text": TALK[i % 4], "lang": "ko"} for i in range(24)]
    (A.TRANSCRIPTS_DIR / f"{rid}.json").write_text(json.dumps({"lines": lines, "speakers": 3}, ensure_ascii=False))
    (A.TRANSCRIPTS_DIR / f"{rid}.txt").write_text("\n".join(x["text"] for x in lines))
    (A.SUMMARIES_DIR / f"{rid}.txt").write_text("발표 준비\n\n## 결정\n- 초안을 수요일까지 만든다\n- 회의실은 3층을 쓴다\n\n## 할 일\n- 준호: 발표 초안 만들기 (수요일)\n- 민지: 회의실 잡기\n")
    with wave.open(str(A.RECORDINGS_DIR / f"{rid}.wav"), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(bytes(32000 * 150))
    A.upsert_meta({"id": rid, "filename": f"{rid}.wav", "title": title, "created_at": (now - timedelta(days=n)).isoformat(), "status": "done", "duration": 150, "speakers": 3,
                   "transcript": "\n".join(x["text"] for x in lines), "note": "메모 한 줄", **extra})

AUDIT = r"""([W, H]) => {   // 넘치면 innerWidth가 늘어나므로 기기 폭으로 잰다
  const out = { 넘침: [], 잘림: [], 가림: [], 작음: [] };
  const name = e => (e.className && typeof e.className === "string" ? "." + e.className.trim().split(/\s+/).join(".") : e.tagName.toLowerCase()) + " " + JSON.stringify((e.innerText || e.value || e.ariaLabel || "").trim().slice(0, 18));
  const drawer = document.querySelector(".sidebar.open") || document.querySelector(".tr-card.full") || document.fullscreenElement;
  const scrolls = e => { for (let p = e.parentElement; p; p = p.parentElement) { const o = getComputedStyle(p); if (/auto|scroll|hidden/.test(o.overflowX) && p !== document.body && !p.matches(".main, .page, .app")) return true; } return false; };
  if (Math.max(innerWidth, document.body.scrollWidth) > W) out.넘침.push("문서 " + innerWidth);
  for (const e of document.querySelectorAll("body *")) {
    if (!e.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }) || e.closest("svg, .gd-stage, option, [inert]") && !(drawer && drawer.contains(e))) continue;
    if (drawer && !drawer.contains(e)) continue;
    const r = e.getBoundingClientRect(), c = getComputedStyle(e);
    if (!r.width || !r.height) continue;
    if (e.scrollWidth > e.clientWidth + 1 && /auto|scroll/.test(c.overflowX) && !e.matches(".chips, textarea")) out.넘침.push(name(e) + ` 옆으로 스크롤 ${e.scrollWidth}>${e.clientWidth}`);
    if ((r.right > W + 1 || r.left < -1) && !scrolls(e)) out.넘침.push(name(e) + ` ${Math.round(r.left)}~${Math.round(r.right)}`);
    if (e.scrollWidth > e.clientWidth + 1 && e.clientWidth && c.display !== "inline" && c.textOverflow !== "ellipsis" && (c.overflowX === "hidden" || e.matches("button, select, .btn")) && !e.matches(".gd-chip")) out.잘림.push(name(e) + ` ${e.scrollWidth}>${e.clientWidth}`);
    if (!e.matches("button, select, input, textarea, summary, a[href], .hist-item")) continue;
    const box = e.matches("input[type=checkbox]") && e.closest("label") ? e.closest("label").getBoundingClientRect() : r;
    if (Math.min(box.height, e.matches("button") ? box.width : 99) < 43.5 && !e.matches("input[type=range]")) out.작음.push(name(e) + ` ${Math.round(box.width)}x${Math.round(box.height)}`);
    const x = r.left + r.width / 2, y = r.top + r.height / 2;
    let clip = false;
    for (let p = e.parentElement; p; p = p.parentElement) { const q = p.getBoundingClientRect(); if (/auto|scroll|hidden/.test(getComputedStyle(p).overflowY) && (y < q.top || y > q.bottom || x < q.left || x > q.right)) clip = true; }
    if (clip || e.disabled) continue;
    if (y > H || y < 0) { out.가림.push(name(e) + " 화면 밖 " + Math.round(y)); continue; }
    const hit = document.elementFromPoint(x, y);
    if (hit && hit !== e && !e.contains(hit) && !hit.contains(e) && !hit.closest(".sum-bar, .chips, .toast, .player")) out.가림.push(name(e) + " ← " + name(hit));
  }
  for (const k in out) out[k] = [...new Set(out[k])];
  return out;
}"""
FAIL, SMALL = [], {}


def ok(name, cond, extra=""):
    if not cond:
        FAIL.append(name)
    print("통과" if cond else "실패", name, "" if cond else extra)


def look(page, tag, name):
    page.wait_for_timeout(350)
    page.screenshot(path=str(OUT / f"{tag}_{name}.png"))
    a = page.evaluate(AUDIT, [page.viewport_size["width"], page.viewport_size["height"]])
    for s in a.pop("작음"):
        SMALL.setdefault(s, set()).add(f"{tag} {name}")
    ok(f"{tag} {name}", not any(a.values()), {k: v[:6] for k, v in a.items() if v})


def run(browser, w, h):
    ctx = browser.new_context(viewport={"width": w, "height": h}, device_scale_factor=2, is_mobile=True, has_touch=True, user_agent=UA, permissions=["microphone"])
    page = ctx.new_page()
    page.set_default_timeout(8000)
    errors, tag, js = [], str(w), page.evaluate
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    vis = lambda q: page.locator(q).first.is_visible()
    see = functools.partial(look, page, tag)
    ham = lambda: page.locator(".ham").tap()
    where = lambda: js("(r => [r.x, r.y, r.width, r.height].map(Math.round).join())(document.querySelector('.ham').getBoundingClientRect())")
    page.goto(URL)
    page.wait_for_selector(".hist-item", state="attached")
    spots = {where()}
    see("01_녹음시작")
    page.locator(".mode-tabs [data-mode=translate]").tap()
    spots.add(where())
    see("02_번역시작")
    page.locator(".tr-set summary").tap()
    see("03_번역설정")
    # 메뉴: 일부만 덮고, 바깥을 누르면 닫히고, 뒤의 단추는 눌리지 않는다
    ham()
    see("04_메뉴")
    d = page.locator(".sidebar").bounding_box()
    ok(f"{tag} 메뉴가 화면 일부만 덮음", d["width"] <= min(300, w * 0.8) + 1, d)
    b = page.locator(".mode-tabs [data-mode=notes]").bounding_box()
    before = js("page")
    page.touchscreen.tap(max(d["width"] + 12, min(w - 6, b["x"] + b["width"] / 2 if b["x"] > d["width"] else w - 14)), b["y"] + b["height"] / 2)
    page.wait_for_timeout(400)
    ok(f"{tag} 바깥을 누르면 닫히고 뒤는 눌리지 않음", not vis(".sidebar") and js("page") == before, js("page"))
    ok(f"{tag} 닫힌 메뉴에는 초점이 안 감", js("(() => { document.querySelector('.sidebar .new-btn').focus(); return !document.activeElement.closest('.sidebar'); })()"))
    ham()
    page.keyboard.press("Escape")
    ok(f"{tag} Esc로 닫힘", not vis(".sidebar"))
    ham()
    page.locator(".side-seg [data-v=cal]").tap()
    see("05_달력")
    page.locator(".side-seg [data-v=list]").tap()
    page.locator(".trash-btn").tap()
    see("06_휴지통")
    page.locator(".trash-btn").tap()
    # 지난 회의
    page.wait_for_timeout(300)
    page.locator(".hist-list .hist-item", has_text="아주 긴 제목").locator(".hi-main").tap()
    page.wait_for_selector(".transcript-line, .sum-sec", timeout=8000)
    spots.add(where())
    for v, n in (("transcript", "07_회의대화"), ("summary", "08_회의요약")):
        page.locator(f".rv-btn[data-view={v}]").tap()
        see(n)
    room = js("(() => { const c = document.querySelector('.cols').getBoundingClientRect(); document.querySelector('[data-panel=notes]').scrollTop = 9999; const d = document.querySelector('.cols').getBoundingClientRect(); return Math.round(Math.min(d.bottom, innerHeight) - Math.max(d.top, 0)); })()")
    ok(f"{tag} 회의 글이 보이는 높이", room >= 180, room)
    print("  글 높이", room)
    page.screenshot(path=str(OUT / f"{tag}_08b_회의아래로.png"))
    ham()
    page.locator("[data-tab=glossary]").tap()
    spots.add(where())
    see("09_용어집")
    for i, (s, n) in enumerate((("base", "기본"), ("phone", "휴대폰"), ("ai", "AI"), ("models", "모델"))):
        ham()
        if not vis(f".set-nav [data-s={s}]"):
            page.locator(".set-btn").tap()
        page.locator(f".set-nav [data-s={s}]").tap()
        see(f"1{i}_설정_{n}")
    spots.add(where())
    # 녹음 중
    ham()
    page.locator(".new-btn").tap()
    if js("page") != "translate":
        page.locator(".mode-tabs [data-mode=translate]").tap()
    page.locator(".tr-rec-btn").tap()
    page.wait_for_selector("body.recording")
    page.wait_for_selector(".tr-line .tr-dst:not(.pending)", timeout=15000)
    see("20_번역중")
    strip = lambda: js("(e => e.hidden ? '' : e.dataset.mode + ' ' + e.textContent.trim())(document.querySelector('.rec-strip'))")
    ok(f"{tag} 띠: 번역 중", strip().startswith("translate 번역 중 0:"), strip())
    page.locator(".tr-full-btn").tap()
    see("21_번역전체화면")
    ok(f"{tag} 전체 화면의 작은 상태", vis(".tr-mini"))
    page.locator(".tr-full-btn").tap()
    page.locator(".mode-tabs [data-mode=notes]").tap()
    page.wait_for_timeout(1500)
    see("22_녹음중")
    ok(f"{tag} 띠: 녹음 중", strip().startswith("notes 녹음 중 0:"), strip())
    ham()
    see("23_녹음중메뉴")
    page.locator("[data-tab=glossary]").tap()
    see("24_녹음중용어집")
    ok(f"{tag} 다른 화면에서도 띠가 보임", vis(".rec-strip"))
    page.locator(".rec-strip").tap()
    ok(f"{tag} 띠를 누르면 진행 중인 화면", js("page") == "notes" and js("!!rec && !rec.stopping"))
    js("rec.ws.close()")
    s1, t = strip(), time.time()
    while "다시 연결" not in s1 and time.time() - t < 3:
        page.wait_for_timeout(50)
        s1 = strip()
    page.wait_for_timeout(2500)
    ok(f"{tag} 끊기면 녹음 중이라고 하지 않음", "다시 연결" in s1 and "녹음 중" in strip(), (s1, strip()))
    page.locator(".live-bar .rec-btn").tap()
    page.wait_for_selector("body:not(.recording)", timeout=20000)
    see("25_중지뒤")
    ok(f"{tag} 메뉴 단추가 늘 같은 자리", len(spots) == 1, spots)
    ok(f"{tag} 콘솔 오류 없음", not errors, errors[:4])
    ctx.close()


with sync_playwright() as p:
    browser = p.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
    for w, h in SIZES:
        if PART in ("", str(w)):
            t = time.time()
            try:
                run(browser, w, h)
            except Exception as e:  # 한 크기에서 막혀도 나머지는 본다
                ok(f"{w} 끝까지", False, str(e)[:600])
            print(f"  {time.time() - t:.0f}초")
    browser.close()
print("44px보다 작은 것:")
for s, at in sorted(SMALL.items()):
    print("  ", s, "|", len(at), sorted(at)[0])
print("모두 통과" if not FAIL else f"실패 {len(FAIL)}")
os._exit(bool(FAIL))
