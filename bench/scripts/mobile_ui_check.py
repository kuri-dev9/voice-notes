"""모바일 화면(갤럭시 S23 크기, 안드로이드 Chrome 흉내)에서 녹음 시작·중지와 화자 수 맞추기를 확인한다 (Playwright).

가짜 마이크(wav 파일)를 쓴다. 실제 휴대폰의 첫 권한 창은 흉내 낼 수 없어서, 소리 장치가 멈추는 경우는
AudioContext.resume()이 끝나지 않게 바꿔 흉내 낸다.
설치: python3 -m venv bench/.pw/venv && bench/.pw/venv/bin/pip install playwright
      PLAYWRIGHT_BROWSERS_PATH=bench/.pw/browsers bench/.pw/venv/bin/playwright install chromium
사용법: PLAYWRIGHT_BROWSERS_PATH=bench/.pw/browsers bench/.pw/venv/bin/python bench/scripts/mobile_ui_check.py <가짜 마이크 wav> <스크린샷 폴더>
만든 녹음 id를 마지막 줄에 출력한다 (시험 뒤 지우기용).
"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

URL = "http://localhost:8095"
wav, out = Path(sys.argv[1]).resolve(), Path(sys.argv[2])
out.mkdir(parents=True, exist_ok=True)
DEVICE = dict(viewport={"width": 412, "height": 915}, device_scale_factor=3.5, is_mobile=True, has_touch=True,
              user_agent="Mozilla/5.0 (Linux; Android 14; SM-S918N) AppleWebKit/537.36 (KHTML, like Gecko) "
                         "Chrome/131.0.0.0 Mobile Safari/537.36 EdgA/131.0.0.0")
STUCK_RESUME = """
AudioContext.prototype.resume = function () { return new Promise(() => {}); };
Object.defineProperty(AudioContext.prototype, 'state', { get() { return 'suspended'; } });
"""
made, results = [], {}


def status(page) -> str:
    return page.locator(".record-card-mobile .status-el").inner_text()


def btn(page):
    return page.locator(".record-card-mobile .rec-btn")


def wait_done(page, rid, sec=180):
    for _ in range(sec):
        r = page.request.get(f"{URL}/api/recordings/{rid}").json()
        if r["status"] == "recorded":  # 녹음은 저장만 된다: "텍스트로 만들기"
            page.request.post(f"{URL}/api/recordings/{rid}/transcribe")
        if r["status"] in ("done", "error"):
            return r
        time.sleep(1)
    return r


with sync_playwright() as p:
    browser = p.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
                                      f"--use-file-for-fake-audio-capture={wav}", "--autoplay-policy=user-gesture-required"])

    # 1) 정상 흐름: 누르자마자 "마이크 준비 중", 실시간 녹음, 중지, 결과 카드의 화자 수 맞추기
    ctx = browser.new_context(**DEVICE, permissions=["microphone"])
    page = ctx.new_page()
    page.goto(URL)
    btn(page).tap()
    first = status(page)
    page.wait_for_function("document.querySelector('.record-card-mobile .rec-btn').textContent.includes('중지')", timeout=15000)
    results["정상: 누른 직후 상태"] = first
    results["정상: 녹음 중 상태"] = status(page)
    page.wait_for_timeout(12000)
    page.screenshot(path=str(out / "1_recording.png"))
    results["정상: 실시간 줄 수"] = page.locator(".result-transcript .line, .result-transcript .utt, .result-transcript > div").count()
    btn(page).tap()
    page.wait_for_function("document.querySelector('.record-card-mobile .rec-btn').textContent.includes('시작')", timeout=90000)
    rid = page.evaluate("activeViewId")
    made.append(rid)
    r = wait_done(page, rid)
    page.wait_for_selector(".result-views:not([hidden])", timeout=30000)
    results["정상: 끝난 뒤 처음 보이는 것"] = "요약" if page.locator(".card-summary").is_visible() and not page.locator(".card-transcript").is_visible() else "다름"
    page.locator(".rv-btn[data-view='transcript']").tap()
    page.wait_for_selector(".result-spk", state="visible", timeout=30000)
    spk = page.locator(".result-spk")
    box = spk.bounding_box()
    results["정상: 처리 결과"] = f"{r['status']}, 화자 {r.get('speakers')}명, 목소리 {r.get('voices')}개"
    results["결과 카드 화자 수 맞추기 위치·크기"] = {k: round(v) for k, v in box.items()}
    spk.scroll_into_view_if_needed()
    page.screenshot(path=str(out / "2_result.png"))
    # 위쪽(다음 녹음용) 칸을 바꾸면 안내가 뜬다
    page.locator(".record-card-mobile .spk-select").select_option("3")
    results["위쪽 칸 바꿈 안내"] = status(page)
    page.locator(".record-card-mobile .spk-select").select_option("0")
    # 결과 카드 칸으로 1명으로 맞추기 (목소리가 1개뿐일 수 있어서 마지막 선택지)
    opts = page.locator(".result-spk-select option").all_inner_texts()
    with page.expect_response(lambda resp: "/speakers" in resp.url, timeout=15000) as resp:
        page.locator(".result-spk-select").select_option(index=len(opts) - 1)
    results["결과 카드 칸으로 바꾸기"] = f"{opts[-1]} 선택 → /speakers {resp.value.status}, {resp.value.json().get('speakers')}명"
    page.screenshot(path=str(out / "3_after_regroup.png"))
    ctx.close()

    # 2) 소리 장치가 멈춤: 시간 제한 뒤 이유를 보여 주고 녹음 후 변환 방식으로 녹음
    ctx = browser.new_context(**DEVICE, permissions=["microphone"])
    ctx.add_init_script(STUCK_RESUME)
    page = ctx.new_page()
    page.goto(URL)
    t0 = time.time()
    btn(page).tap()
    page.wait_for_function("document.querySelector('.record-card-mobile .rec-btn').textContent.includes('중지')", timeout=20000)
    results["멈춤: 전환까지 초"] = round(time.time() - t0, 1)
    results["멈춤: 상태"] = status(page)
    results["멈춤: 안내"] = page.locator(".result-transcript").inner_text()
    page.screenshot(path=str(out / "4_stuck_fallback.png"))
    page.wait_for_timeout(5000)
    btn(page).tap()
    page.wait_for_function("activeViewId", timeout=30000)
    rid = page.evaluate("activeViewId")
    made.append(rid)
    r = wait_done(page, rid)
    results["멈춤: 업로드 처리 결과"] = r["status"]
    ctx.close()

    # 3) 마이크 권한 거부: 이유를 보여 주고 버튼이 다시 눌린다
    ctx = browser.new_context(**DEVICE)
    ctx.add_init_script("navigator.mediaDevices.getUserMedia = () => Promise.reject(new DOMException('Permission denied', 'NotAllowedError'));")
    page = ctx.new_page()
    page.goto(URL)
    btn(page).tap()
    page.wait_for_timeout(1000)
    results["거부: 상태"] = status(page)
    results["거부: 버튼 눌림 가능"] = btn(page).is_enabled()
    ctx.close()
    browser.close()

for k, v in results.items():
    print(f"{k}: {v}")
print("MADE " + json.dumps(made))
