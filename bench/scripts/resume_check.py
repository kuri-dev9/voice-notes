"""휴대폰 녹음 시작·끊김 대비를 Playwright로 확인한다 (실제 안드로이드 대신 흉내).

1. 권한 거부
3b. 응답이 끝나지 않음 + 권한 창이 닫혀 화면이 다시 보임 → 1.5초 뒤 다시 마이크를 열어 시작: getUserMedia가 NotAllowedError → 안내 문구
2. 권한 응답 지연: getUserMedia가 13초 뒤에 응답 → 10초에 "다시 눌러 주세요" 안내, 늦은 응답으로 저절로 시작
3. 권한 응답이 끝나지 않음 + 권한 상태가 granted로 바뀜 → 다시 마이크를 열어 저절로 시작
4. 화면 꺼짐 흉내: 소리를 정확히 0으로 6초 + visibilityState hidden → 다시 보이면 "녹음이 멈췄어요 (구간)" 안내, 결과에 구간 표시
5. 페이지 다시 불러오기: 녹음 중 reload → "이어서 녹음" → 같은 녹음에 이어 붙임, 결과에 끊긴 지점 표시
각 단계의 진단 기록(data/client_log.jsonl)도 함께 보여 준다.
사용법: PLAYWRIGHT_BROWSERS_PATH=bench/.pw/browsers bench/.pw/venv/bin/python bench/scripts/resume_check.py <wav> <스크린샷 폴더>
마지막 줄에 만든 녹음 id를 출력한다 (시험 뒤 지우기용).
"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

URL = "http://localhost:8095"
CLOG = Path("data/client_log.jsonl")
wav, out = Path(sys.argv[1]).resolve(), Path(sys.argv[2])
out.mkdir(parents=True, exist_ok=True)
MOBILE = dict(viewport={"width": 390, "height": 844}, device_scale_factor=3, is_mobile=True, has_touch=True)
made, res = [], {}

# 시험마다 브라우저 기능을 바꿔 끼운다. window.__gum: "deny" | 지연 ms | "hang_once"
HOOKS = """
(() => {
  const real = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
  let calls = 0;
  navigator.mediaDevices.getUserMedia = async (c) => {
    calls++;
    const mode = window.__gum;
    if (mode === "deny") throw new DOMException("Permission denied", "NotAllowedError");
    if (mode === "hang_once" && calls === 1) return new Promise(() => {});
    if (mode === "late_once" && calls === 1) await new Promise(r => setTimeout(r, 4000));  // 다시 요청보다 늦게 성공
    if (typeof mode === "number") await new Promise(r => setTimeout(r, mode));
    // 소리 크기를 바꿀 수 있게(0 = 화면 꺼짐 흉내) 가짜 마이크를 GainNode로 한 번 거친다
    const s = await real(c);
    const ctx = new AudioContext();
    const g = ctx.createGain();
    const dst = ctx.createMediaStreamDestination();
    ctx.createMediaStreamSource(s).connect(g).connect(dst);
    window.__gain = g;
    (window.__streams = window.__streams || []).push(dst.stream);
    return dst.stream;
  };
  // 권한 상태 흉내: 처음엔 prompt, 시험에서 granted로 바꾼다
  const perm = { state: "prompt", onchange: null };
  window.__perm = perm;
  navigator.permissions.query = async () => perm;
  // 화면 꺼짐 흉내
  Object.defineProperty(document, "visibilityState", { get: () => window.__vis || "visible", configurable: true });
})();
"""


def status(page):
    return page.locator(".record-card-mobile .status-el").inner_text()


def recording(page):
    return "중지" in page.locator(".record-card-mobile .rec-btn").inner_text()


def clog(page):
    pid = page.evaluate("PAGE_ID")
    if not CLOG.exists():
        return []
    return [e["ev"] for e in map(json.loads, CLOG.read_text(encoding="utf-8").splitlines()) if e.get("page") == pid]


def wait(cond, sec):
    for _ in range(int(sec * 4)):
        if cond():
            return True
        time.sleep(0.25)
    return False


def new_page(browser, gum=None):
    page = browser.new_context(**MOBILE, permissions=["microphone"]).new_page()
    page.add_init_script(HOOKS + (f"window.__gum = {json.dumps(gum)};" if gum is not None else ""))
    page.goto(URL)
    page.locator(".mode-select-mobile").select_option("live")
    return page


def stop(page):
    page.locator(".record-card-mobile .rec-btn").click()
    wait(lambda: not recording(page), 70)
    rid = page.evaluate("activeViewId")
    if rid:
        made.append(rid)
    return rid


def wait_done(page, rid, sec=200):
    r = {}
    for _ in range(sec * 2):
        r = page.request.get(f"{URL}/api/recordings/{rid}").json()
        if r["status"] == "recorded":  # 녹음은 저장만 된다: "텍스트로 만들기"
            page.request.post(f"{URL}/api/recordings/{rid}/transcribe")
        if r["status"] in ("done", "error"):
            break
        time.sleep(0.5)
    return r


with sync_playwright() as p:
    browser = p.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
                                      f"--use-file-for-fake-audio-capture={wav}"])
    btn = ".record-card-mobile .rec-btn"

    # 1) 권한 거부
    page = new_page(browser, "deny")
    page.locator(btn).click()
    page.wait_for_timeout(1500)
    page.wait_for_timeout(1200)  # 진단 기록은 1초마다 모아 보낸다
    res["1_거부"] = {"status": status(page), "버튼 다시 누를 수 있음": not page.locator(btn).is_disabled(), "기록": clog(page)}
    page.context.close()

    # 2) 권한 응답 13초 지연
    page = new_page(browser, 13000)
    page.locator(btn).click()
    page.wait_for_timeout(10800)
    s10 = status(page)
    enabled10 = not page.locator(btn).is_disabled()
    page.screenshot(path=str(out / "2_gum_timeout.png"))
    ok = wait(lambda: recording(page), 15)
    page.wait_for_timeout(4000)
    res["2_지연"] = {"10.8초 상태": s10, "10.8초 버튼 누를 수 있음": enabled10, "늦은 응답 뒤 녹음 시작": ok,
                    "상태": status(page)}
    rid = stop(page)
    page.wait_for_timeout(1200)
    res["2_지연"]["기록"] = clog(page)
    page.context.close()

    # 3) 응답이 끝나지 않음 → 권한 granted로 바뀜
    page = new_page(browser, "hang_once")
    page.locator(btn).click()
    page.wait_for_timeout(10800)
    s10 = status(page)
    page.evaluate("window.__perm.state = 'granted'; window.__perm.onchange && window.__perm.onchange()")
    ok = wait(lambda: recording(page), 10)
    page.wait_for_timeout(4000)
    res["3_멈춤_권한바뀜"] = {"10.8초 상태": s10, "권한 바뀐 뒤 녹음 시작": ok}
    stop(page)
    page.wait_for_timeout(1200)
    res["3_멈춤_권한바뀜"]["기록"] = clog(page)
    page.context.close()

    # 3b) 응답이 끝나지 않음 + 권한 창이 닫혀 화면이 다시 보임 (카카오톡 인앱 브라우저에서 본 경우)
    page = new_page(browser, "hang_once")
    page.locator(btn).click()
    page.wait_for_timeout(500)
    page.evaluate("window.__vis = 'hidden'; document.dispatchEvent(new Event('visibilitychange'));"
                  "window.__vis = 'visible'; document.dispatchEvent(new Event('visibilitychange'))")
    t0 = time.time()
    ok = wait(lambda: recording(page), 9)
    res["3b_멈춤_화면다시보임"] = {"녹음 시작": ok, "걸린 초": round(time.time() - t0, 1)}
    if ok:
        page.wait_for_timeout(3000)
        stop(page)
    page.wait_for_timeout(1200)
    res["3b_멈춤_화면다시보임"]["기록"] = clog(page)
    page.context.close()

    # 3c) 첫 요청이 4초 늦게 성공 + 화면 다시 보임 → 다시 요청이 먼저 시작, 늦은 쪽 마이크는 바로 꺼져 하나만 살아 있어야 함
    page = new_page(browser, "late_once")
    page.locator(btn).click()
    page.wait_for_timeout(300)
    page.evaluate("window.__vis = 'hidden'; document.dispatchEvent(new Event('visibilitychange'));"
                  "window.__vis = 'visible'; document.dispatchEvent(new Event('visibilitychange'))")
    s_conn = status(page)
    t0 = time.time()
    ok = wait(lambda: recording(page), 9)
    took = round(time.time() - t0, 1)
    page.wait_for_timeout(5000)  # 첫 요청이 늦게 도착할 때까지
    live = page.evaluate("window.__streams.flatMap(s => s.getTracks()).filter(t => t.readyState === 'live').length")
    res["3c_두요청모두성공"] = {"돌아온 직후 상태": s_conn, "녹음 시작": ok, "걸린 초": took,
                          "요청 수": page.evaluate("window.__streams.length"), "살아 있는 마이크 트랙": live}
    stop(page)
    page.wait_for_timeout(1200)
    res["3c_두요청모두성공"]["기록"] = clog(page)
    page.context.close()

    # 4) 화면 꺼짐 흉내: 6초 동안 소리 0 + hidden, 다시 visible
    page = new_page(browser)
    page.locator(btn).click()
    wait(lambda: recording(page), 15)
    page.wait_for_timeout(6000)
    page.evaluate("window.__vis = 'hidden'; document.dispatchEvent(new Event('visibilitychange')); window.__gain.gain.value = 0")
    page.wait_for_timeout(6000)
    page.evaluate("window.__gain.gain.value = 1; window.__vis = 'visible'; document.dispatchEvent(new Event('visibilitychange'))")
    page.wait_for_timeout(1500)
    s_back = status(page)
    page.screenshot(path=str(out / "4_muted_notice.png"))
    page.wait_for_timeout(4000)
    rid4 = stop(page)
    r = wait_done(page, rid4)
    page.wait_for_timeout(1500)
    page.screenshot(path=str(out / "4_result.png"))
    res["4_화면꺼짐"] = {"다시 보일 때 상태": s_back, "결과 muted": r.get("muted"), "결과 상태": r.get("status"),
                       "결과 안내": page.locator(".result-summary .muted-note").all_inner_texts(), "기록": clog(page)}
    page.context.close()

    # 5) 녹음 중 페이지 다시 불러오기 → 이어서 녹음
    page = new_page(browser)
    page.locator(btn).click()
    wait(lambda: recording(page), 15)
    page.wait_for_timeout(8000)
    rid5 = page.evaluate("rec.id")
    page.reload()
    page.wait_for_timeout(5000)  # 탭이 정리됐다 다시 열리는 사이
    box = page.locator(".record-card-mobile .resume-box")
    shown = wait(lambda: box.is_visible(), 10)
    box_text = box.inner_text() if shown else ""
    page.screenshot(path=str(out / "5_resume_box.png"))
    if shown:
        box.locator(".resume-btn").click()
        wait(lambda: recording(page), 15)
    page.wait_for_timeout(1000)
    s_resumed = status(page)
    same = page.evaluate("rec && rec.id")
    page.wait_for_timeout(6000)
    stop(page)
    r = wait_done(page, rid5)
    page.wait_for_timeout(1500)
    page.screenshot(path=str(out / "5_result.png"))
    res["5_다시불러오기"] = {"이어서 녹음 상자": shown, "상자 글": box_text, "이어 붙인 뒤 상태": s_resumed,
                         "같은 녹음 id": same == rid5, "결과 길이(초)": r.get("duration"), "결과 gaps": r.get("gaps"),
                         "결과 상태": r.get("status"), "결과 안내": page.locator(".result-summary .muted-note").all_inner_texts(),
                         "localStorage 지워짐": page.evaluate("localStorage.getItem('vn.active')") is None,
                         "기록": clog(page)}
    made.append(rid5)
    page.context.close()
    browser.close()

print(json.dumps(res, ensure_ascii=False, indent=1))
print(" ".join(sorted(set(made))))
