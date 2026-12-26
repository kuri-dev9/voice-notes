"""시작 화면(녹음·번역)과 사용법 카드를 가짜 받아쓰기 워커와 가짜 마이크로 확인한다 (Playwright, 1분 안팎).
실제 모델·워커·data 폴더·네트워크를 쓰지 않는다. 서버는 이 스크립트가 빈 포트에 잠깐 띄운다.
설치: server/requirements.txt와 playwright (브라우저는 mobile_ui_check.py와 같은 곳)
사용법: PLAYWRIGHT_BROWSERS_PATH=bench/.pw/browsers python bench/scripts/start_screen_check.py <스크린샷 폴더> [wide | phone]
"""
import functools
import os
import sys
import time
from pathlib import Path

from fake_server import READY, STT, URL
from playwright.sync_api import sync_playwright

print = functools.partial(print, flush=True)
OUT, PART = Path(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else ""
OUT.mkdir(parents=True, exist_ok=True)
ANIM = "document.getAnimations().filter(a => a.effect.target.closest('.guide') && a.playState === 'running').length"
FAIL = []


def ok(name, cond, extra=""):
    print("통과" if cond else "실패", name, extra)
    if not cond:
        FAIL.append(name)


def check(browser, tag, **dev):
    ctx = browser.new_context(permissions=["microphone"], **dev)
    page = ctx.new_page()
    page.set_default_timeout(8000)
    errors = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("response", lambda r: errors.append(f"{r.status} {r.url}") if r.status >= 400 else None)
    js, vis = page.evaluate, lambda q: page.locator(q).first.is_visible()
    shot = lambda name: page.screenshot(path=str(OUT / f"{tag}_{name}.png"))
    N, T = "[data-panel=new] ", "[data-panel=translate] "
    box = lambda q: page.locator(q).first.bounding_box()
    W, H = dev["viewport"]["width"], dev["viewport"]["height"]
    wide = W > 860

    def tabs_mid():
        """탭 가운데와, 폰에서는 메뉴 단추를 뺀 자리를 다 채우는지"""
        t, b = box(".mode-tabs"), box(".mode-bar")
        return abs(t["x"] + t["width"] / 2 - b["x"] - b["width"] / 2) if wide else abs(b["x"] + b["width"] - 12 - t["x"] - t["width"])

    def ys(panel, btn, row):
        qs = {"제목 글": "h2", "제목 칸": ".nf-title", "메모 칸": ".nf-note", "시작 단추": btn, "그 아래 줄": row, "설정": "details summary", "사용법": ".gd-fold", "사용법 장면": ".gd-stage"}
        return {k: box(panel + q)["y"] for k, q in qs.items() if vis(panel + q)}

    # 두 시작 화면
    page.goto(URL)
    page.wait_for_timeout(600)
    ok("사용법이 움직임 (녹음)", js(ANIM) > 0 or not wide, js(ANIM))
    shot("1_녹음시작")
    ok("녹음 탭 가운데", tabs_mid() < 1)
    b = box(N + ".rec-big")
    ok("녹음 시작 단추가 화면 안", b["y"] + b["height"] < H, b)
    y1 = ys(N, ".rec-big", ".start-row")
    page.fill(N + ".nf-title", "주간 회의")
    page.fill(N + ".nf-note", "메모 한 줄")
    page.click(".mode-tabs [data-mode=translate]")
    page.wait_for_timeout(500)
    ok("탭을 바꾸면 앞 카드는 멈춤", js("document.querySelector('.guide[data-guide=notes]').classList.contains('play')") is False)
    ok("번역 탭 가운데", tabs_mid() < 1)
    ok("제목과 메모가 남음", page.input_value(T + ".nf-title") == "주간 회의" and page.input_value(T + ".nf-note") == "메모 한 줄")
    y2 = ys(T, ".tr-rec-btn", ".start-row")
    for k in y1:
        print(f"  y {k}: 녹음 {y1[k]:.1f} / 번역 {y2[k]:.1f}")
    ok("두 탭의 높이가 같음 (1px 이내)", y1.keys() == y2.keys() and all(abs(y1[k] - y2[k]) <= 1 for k in y1))
    ok("아래 줄의 키가 같음", abs(js("document.querySelector('[data-panel=translate] .start-row').offsetHeight") - 44) <= 1)
    for panel, btn, was in ((T, ".tr-rec-btn", y2),):
        page.click(panel + "details summary")
        now = ys(panel, btn, ".start-row")
        page.click(panel + "details summary")
        page.click(panel + ".gd-fold")
        now2 = ys(panel, btn, ".start-row")
        page.click(panel + ".gd-fold")
        ok("설정·사용법을 펴고 접어도 위는 그대로", all(abs(now[k] - was[k]) <= 1 for k in list(was)[:6]) and all(abs(now2[k] - was[k]) <= 1 for k in list(was)[:7]), (now, now2))
    ok("왼쪽 위 단추: 새 번역", js("[document.querySelector('.new-btn').dataset.state, document.querySelector('.new-btn').innerText.trim()].join()") == "idle,새 번역")
    b2 = box(T + ".tr-rec-btn")
    ok("번역 시작 단추 크기와 자리가 녹음과 같음", abs(b2["width"] - b["width"]) < 1 and abs(b2["height"] - b["height"]) < 2 and abs(b2["x"] - b["x"]) < 1 and b2["y"] + b2["height"] < H, (b, b2))
    ok("시작 전에는 줄 보기·전체 화면·긴 설명이 없음", not vis(T + ".tr-view") and not vis(T + ".tr-full-btn") and "같은 자리에" not in page.inner_text(T.strip()))
    shot("2_번역시작")
    ok("옆으로 넘치지 않음", js("[...document.querySelectorAll('.page:not([hidden]) .new-in, .page:not([hidden]) .gd-chips')].every(e => e.scrollWidth <= e.clientWidth + 1)"))
    ok("사용법 장면 수", js("[...document.querySelectorAll('.guide')].map(g => g.querySelectorAll('.gd-chip').length).join()") == ("4,4" if wide else "3,3"))

    # 설정과 설치 안내
    page.click(T + ".tr-set summary")
    page.check(T + ".tr-gl-chk")
    ok("번역 설정 줄에 지금 값", "용어집 참고" in page.inner_text(T + ".tr-set-now") and "안 함" not in page.inner_text(T + ".tr-set-now"))
    ok("엔진 정보는 설정 안에", js("!!document.querySelector('.tr-set .tr-engine')") and not vis(T + ".tr-need"))
    if wide:
        page.check(T + ".tr-tab-chk")
        ok("화상 회의 안내", vis(T + ".tr-tab-note") and "화상 회의" in page.inner_text(T + ".tr-set-now"))
        shot("3_번역설정")
        page.uncheck(T + ".tr-tab-chk")
    page.click(T + ".tr-set summary")
    STT.update(engine="whisper", reason="언어팩이 없어요: 일본어", installable=["ja"])
    page.select_option(T + ".tr-langs", "ko,ja")
    page.wait_for_timeout(300)
    ok("받을 언어팩은 접힌 설정 밖에", vis(T + ".tr-need .tr-install"))
    shot("4_언어팩")
    STT.update(engine="apple", reason=None, installable=[])
    page.select_option(T + ".tr-langs", "ko,en")
    page.wait_for_timeout(300)
    ok("다 받으면 설정 안으로", not vis(T + ".tr-need"))

    READY[0] = False
    js("checkWorker()")
    page.wait_for_timeout(500)
    ok("받아쓰기 프로그램이 꺼졌으면 알림", vis(T + ".worker-off"))
    READY[0] = True
    js("checkWorker()")
    page.wait_for_timeout(500)
    ok("켜지면 알림이 사라짐", not vis(T + ".worker-off"))

    # 번역 중 → 녹음으로 → 번역으로 → 중지
    x0 = box(".mode-tabs")["x"]
    page.click(T + ".tr-rec-btn")
    page.wait_for_selector("body.recording")
    ok("녹음이 시작되면 사용법이 멈춤", js(ANIM) == 0 and not vis(T + ".guide"))
    page.wait_for_selector(T + ".tr-line .tr-dst:not(.pending)", timeout=15000)
    page.wait_for_timeout(1500)
    shot("5_번역중")
    ok("번역 중 탭이 옆으로 밀리지 않음", abs(box(".mode-tabs")["x"] - x0) < 1)
    st = lambda: js("(b => [b.dataset.state, b.dataset.mode, b.textContent.trim()])(document.querySelector('.new-btn'))")
    ok("상태 단추: 번역 중", st()[:2] == ["on", "translate"] and st()[2].startswith("번역 중 0:"), st())
    ok("폰의 맨 위 띠", vis(".rec-strip") != wide)
    ok("줄 보기가 넓음", box(T + ".tr-view")["width"] > (900 if wide else 340), box(T + ".tr-view"))
    page.click(T + ".tr-full-btn")
    page.wait_for_timeout(300)
    ok("전체 화면", box(T + ".tr-card")["width"] == W or js("!!document.fullscreenElement"))
    shot("6_전체화면")
    page.click(T + ".tr-full-btn")
    page.wait_for_timeout(300)
    page.click(".mode-tabs [data-mode=notes]")
    page.wait_for_timeout(1500)
    ok("녹음 중 탭 가운데", tabs_mid() < 1 or not wide)
    js("showTab('glossary')")
    js("newBtn.click()")
    ok("진행 중에 누르면 멈추지 않고 그 화면으로", js("page") == "notes" and js("!!rec && !rec.stopping"))
    ok("시작할 때 적은 제목이 붙음", page.input_value("[data-panel=notes] .live-only .nf-title") == "주간 회의")
    ok("상태 단추: 녹음 중", st()[:2] == ["on", "notes"] and st()[2].startswith("녹음 중 0:"), st())
    shot("7_녹음중")
    page.click(".mode-tabs [data-mode=translate]")
    page.wait_for_timeout(1500)
    # 새로고침 뒤 이어서 녹음
    page.reload()
    page.wait_for_selector(".resume-box:visible", timeout=8000)
    page.click(".mode-tabs [data-mode=translate]")
    ok("이어서 녹음 상자", vis(T + ".resume-box"))
    shot("8_이어서")
    ok("끊긴 녹음은 녹음 중으로 보이지 않음", js("newBtn.dataset.state") == "warn" and "중 " not in js("newBtn.textContent"), js("newBtn.textContent"))
    page.click(T + ".resume-btn")
    page.wait_for_selector("body.recording")
    if not vis(T + ".tr-view"):
        page.click(".mode-tabs [data-mode=translate]")
    page.wait_for_selector(T + ".tr-line", timeout=15000)
    page.click(T + ".tr-rec-btn")
    page.wait_for_selector("body:not(.recording)", timeout=20000)
    page.wait_for_timeout(500)
    ok("끝나면 쉬는 상태", js("newBtn.dataset.state") == "idle" and not vis(".rec-strip"), js("newBtn.textContent"))
    ok("콘솔 오류 없음 (녹음 흐름)", not errors, errors[:5])


def check_stop(browser, tag, **dev):
    """번역만 하고 중지: 줄이 남고, 새로 시작으로만 시작 화면이 돌아온다. 카드의 한 바퀴·접기"""
    ctx = browser.new_context(permissions=["microphone"], **dev)
    page = ctx.new_page()
    page.set_default_timeout(8000)
    errors = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    js, vis = page.evaluate, lambda q: page.locator(q).first.is_visible()
    T, N = "[data-panel=translate] ", "[data-panel=new] "
    page.goto(URL)
    page.click(".mode-tabs [data-mode=translate]")
    page.click(T + ".tr-rec-btn")
    page.wait_for_selector(T + ".tr-line .tr-dst:not(.pending)", timeout=15000)
    page.click(T + ".tr-rec-btn")
    page.wait_for_selector(T + ".tr-open", timeout=20000)
    page.wait_for_timeout(300)
    ok("중지 뒤 줄이 남고 시작 화면이 덮지 않음", vis(T + ".tr-line") and vis(T + ".tr-open") and not vis(T + "h2"))
    page.screenshot(path=str(OUT / f"{tag}_9_중지뒤.png"))
    page.click(".mode-tabs [data-mode=notes]")
    page.click(".mode-tabs [data-mode=translate]")
    ok("탭을 오가도 줄이 남음", vis(T + ".tr-line"))
    page.click(T + ".tr-new")
    ok("새로 시작을 누르면 시작 화면", vis(T + "h2") and not vis(T + ".tr-view"))
    # 한 바퀴 돌고 멈춤
    page.reload()
    page.locator(N + ".gd-stage").scroll_into_view_if_needed()
    page.wait_for_timeout(700)
    ok("한 바퀴를 시작함", js(ANIM) > 0)
    seen, t0 = set(), time.time()
    while time.time() - t0 < 20 and js("document.querySelector('.guide[data-guide=notes]').classList.contains('play')"):
        seen.add(js("document.querySelector('[data-panel=new] .gd-chip.on').textContent"))
        page.wait_for_timeout(300)
    page.wait_for_timeout(1500)
    k = page.locator(N + ".gd-chip").count()
    ok("한 바퀴 뒤 멈춤", len(seen) == k and js(ANIM) == 0, f"{len(seen)}/{k}장면 {time.time() - t0:.1f}초")
    for guide in ("notes", "translate"):
        if guide == "translate":
            page.click(".mode-tabs [data-mode=translate]")
        P = f".guide[data-guide={guide}] "
        page.locator(P + ".gd-stage").scroll_into_view_if_needed()
        for i in range(k):
            page.locator(P + ".gd-chip").nth(i).click()
            page.wait_for_timeout(200)
            ok(f"장면 다시 재생 {guide} {i + 1}", js(ANIM) > 0) if i == 0 else None
            js("document.querySelectorAll('.guide').forEach(g => g.classList.remove('play'))")
            page.locator(P + ".gd-body").screenshot(path=str(OUT / f"{tag}_장면_{guide}_{i + 1}.png"))
            over = js("p => { const s = document.querySelector(p + '.gd-stage').getBoundingClientRect(); return [...document.querySelectorAll(p + '.gd-scene:not([hidden]) *')].filter(e => { const r = e.getBoundingClientRect(); return r.width && (r.left < s.left - 1 || r.right > s.right + 1 || r.top < s.top - 1 || r.bottom > s.bottom + 1); }).length; }", P)
            gone = js("p => [...document.querySelectorAll(p + '.gd-scene:not([hidden]) *')].filter(e => getComputedStyle(e).display === 'none').length", P)
            ok(f"장면에 빠진 것이 없음 {guide} {i + 1}", gone == 0, gone)
            ok(f"장면이 무대 안 {guide} {i + 1}", over == 0, over)
    # 탭이 숨으면 멈춤
    page.locator(".guide[data-guide=translate] .gd-chip").first.click()
    js("Object.defineProperty(document, 'hidden', { get: () => true, configurable: true }); document.dispatchEvent(new Event('visibilitychange'))")
    ok("탭이 숨으면 바로 멈춤", js(ANIM) == 0)
    # 접기 기억
    page.reload()
    page.locator(N + ".gd-fold").click()
    page.reload()
    page.wait_for_timeout(400)
    ok("접은 것을 기억함", not vis(N + ".gd-stage") and js(ANIM) == 0)
    page.locator(N + ".gd-fold").click()
    page.locator(N + ".gd-stage").scroll_into_view_if_needed()
    page.wait_for_timeout(500)
    ok("펴면 다시 보임", vis(N + ".gd-stage") and js(ANIM) > 0)
    page.emulate_media(reduced_motion="reduce")
    page.reload()
    page.wait_for_timeout(500)
    page.locator(N + ".gd-chip").nth(1).click()
    ok("동작 줄이기면 정지 그림", js(ANIM) == 0 and vis(N + ".gd-stage"))
    ok("콘솔 오류 없음", not errors, errors[:5])


PC = dict(viewport={"width": 1280, "height": 800})
PHONE = dict(viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True, has_touch=True,
             user_agent="Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36")
with sync_playwright() as p:
    browser = p.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
    for part, tag, dev in (("wide", "1280", PC), ("phone", "390", PHONE)):
        if PART in ("", part):
            print("==", tag)
            t = time.time()
            check(browser, tag, **dev)
            check_stop(browser, tag, **dev)
            print(f"  {time.time() - t:.0f}초")
    browser.close()
print("모두 통과" if not FAIL else f"실패 {len(FAIL)}: {FAIL}")
os._exit(bool(FAIL))
