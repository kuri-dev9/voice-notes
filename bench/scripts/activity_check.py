"""녹음 중 활동 표시(음량 막대, 받아쓰는 중/조용함, 진행 막대)와 저전력 모드, 다시 처리·되돌리기를 Playwright로 확인한다.

가짜 마이크: 앞 15초 말소리 + 뒤 20초 작은 잡음(되풀이 재생).
사용법: PLAYWRIGHT_BROWSERS_PATH=bench/.pw/browsers bench/.pw/venv/bin/python bench/scripts/activity_check.py <wav> <스크린샷 폴더> [저전력 초=200]
마지막 줄에 만든 녹음 id를 출력한다 (시험 뒤 지우기용).
"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

URL = "http://localhost:8095"
WLOG = Path("data/worker/worker.log")
wav, out = Path(sys.argv[1]).resolve(), Path(sys.argv[2])
REC_SEC = int(sys.argv[3]) if len(sys.argv) > 3 else 200
out.mkdir(parents=True, exist_ok=True)
SIZES = {"pc": dict(viewport={"width": 1280, "height": 900}),
         "mobile": dict(viewport={"width": 390, "height": 844}, device_scale_factor=3, is_mobile=True, has_touch=True)}
made, res = [], {}


def card(page, name):
    return ".record-card-mobile" if name == "mobile" else ".sidebar"


def state(page, name):
    return page.locator(f"{card(page, name)} .live-state").inner_text()


def meter(page, name):
    return page.locator(f"{card(page, name)} .level-meter i").evaluate("e => e.style.width")


def worker_calls():
    t = WLOG.read_text(errors="ignore") if WLOG.exists() else ""
    return {k: t.count(f"POST /{k} ") for k in ("transcribe", "embed", "vad", "cluster")}


def wait_status(page, rid, ok=("done", "error"), sec=300):
    for _ in range(sec * 2):
        r = page.request.get(f"{URL}/api/recordings/{rid}").json()
        if r["status"] == "recorded" and "recorded" not in ok:  # 녹음은 저장만 된다: "텍스트로 만들기"
            page.request.post(f"{URL}/api/recordings/{rid}/transcribe")
        if r["status"] in ok:
            return r
        time.sleep(0.5)
    return r


with sync_playwright() as p:
    browser = p.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
                                      f"--use-file-for-fake-audio-capture={wav}"])
    # 1) 실시간: 음량 막대, 받아쓰는 중 → 조용해요, 정밀 처리 진행 막대 (PC, 모바일)
    for name, opts in SIZES.items():
        page = browser.new_context(**opts, permissions=["microphone"]).new_page()
        page.goto(URL)
        page.locator(".mode-select").first.select_option("live") if name == "pc" else page.locator(".mode-select-mobile").select_option("live")
        page.locator(f"{card(page, name)} .rec-btn").click()
        page.wait_for_function("document.querySelector('.rec-btn').textContent.includes('중지')", timeout=20000)
        page.wait_for_timeout(7000)
        res[f"{name} 말할 때"] = f"{state(page, name)} / 막대 {meter(page, name)}"
        page.screenshot(path=str(out / f"{name}_1_speaking.png"))
        for _ in range(60):  # 말소리가 끝나고 조용해질 때까지
            if "조용" in state(page, name):
                break
            page.wait_for_timeout(500)
        res[f"{name} 조용할 때"] = f"{state(page, name)} / 막대 {meter(page, name)}"
        page.screenshot(path=str(out / f"{name}_2_silence.png"))
        page.locator(f"{card(page, name)} .rec-btn").click()
        page.wait_for_function("document.querySelector('.rec-btn').textContent.includes('시작')", timeout=60000)
        rid = page.evaluate("activeViewId")
        made.append(rid)
        seen = None
        for _ in range(240):
            r = page.request.get(f"{URL}/api/recordings/{rid}").json()
            if r["status"] != "transcribing":
                break
            if page.locator(".card-summary .progress").count() and not seen:
                page.wait_for_timeout(300)
                seen = page.locator(".card-summary .progress-text").inner_text()
                page.screenshot(path=str(out / f"{name}_3_progress.png"))
            page.wait_for_timeout(250)
        res[f"{name} 다듬는 중 진행 표시"] = seen
        wait_status(page, rid)
        page.wait_for_timeout(2000)
        res[f"{name} 끝난 뒤 요약 먼저"] = page.locator(".card-summary").is_visible() and not page.locator(".card-transcript").is_visible()
        page.context.close()

    # 2) 저전력: PC·모바일 동시에 REC_SEC초. 모바일은 중간에 20초 동안 네트워크를 끊는다
    before = worker_calls()
    pages = {}
    for name, opts in SIZES.items():
        ctx = browser.new_context(**opts, permissions=["microphone"])
        page = ctx.new_page()
        page.goto(URL)
        sel = page.locator(".mode-select").first if name == "pc" else page.locator(".mode-select-mobile")
        sel.select_option("record")
        page.locator(f"{card(page, name)} .rec-btn").click()
        page.wait_for_function("document.querySelector('.rec-btn').textContent.includes('중지')", timeout=20000)
        pages[name] = (ctx, page, time.time())
    time.sleep(10)
    for name, (ctx, page, _) in pages.items():
        res[f"저전력 {name} 표시"] = state(page, name)
        page.screenshot(path=str(out / f"{name}_4_lowpower.png"))
    time.sleep(REC_SEC / 2 - 10)
    ctx, page, _ = pages["mobile"]
    ctx.set_offline(True)
    time.sleep(8)
    res["저전력 모바일 끊겼을 때"] = state(page, "mobile")
    page.screenshot(path=str(out / "mobile_5_offline.png"))
    time.sleep(12)
    ctx.set_offline(False)
    time.sleep(REC_SEC / 2 - 20)
    res["저전력 모바일 다시 붙은 뒤"] = state(page, "mobile")
    during = worker_calls()
    res["저전력 중 워커 호출 (transcribe, embed, vad, cluster)"] = {k: during[k] - before[k] for k in before}
    for name, (ctx, page, t0) in pages.items():
        elapsed = time.time() - t0
        page.locator(f"{card(page, name)} .rec-btn").click()
        page.wait_for_function("document.querySelector('.rec-btn').textContent.includes('시작')", timeout=60000)
        rid = page.evaluate("activeViewId")
        made.append(rid)
        r = wait_status(page, rid)
        res[f"저전력 {name} 결과"] = (f"{r['status']}, 녹음 {elapsed:.0f}초 → 저장 {r.get('duration')}초, "
                                    f"화자 {r.get('speakers')}명, 정밀 처리 {r.get('timing', {}).get('total')}초")
        pages[name] = (ctx, page, rid)

    # 3) 다시 처리 → 되돌리기 (모바일 저전력 녹음으로)
    ctx, page, rid = pages["mobile"]
    page.on("dialog", lambda d: d.accept())
    page.reload()
    page.locator(f".hist-list-mobile [data-id='{rid}']").click()
    page.wait_for_selector(".reproc-btn")
    old = page.request.get(f"{URL}/api/recordings/{rid}").json()
    page.locator(".reproc-btn").click()
    page.wait_for_timeout(500)
    res["다시 처리 누른 직후 상태"] = page.request.get(f"{URL}/api/recordings/{rid}").json()["status"]
    new = wait_status(page, rid)
    page.wait_for_selector(".restore-btn", timeout=30000)
    page.screenshot(path=str(out / "mobile_6_reprocessed.png"))
    res["다시 처리 결과"] = f"{new['status']}, 처리 시각 {old.get('processed_at')} → {new.get('processed_at')}, prev 보관={bool(new.get('prev'))}"
    page.locator(".restore-btn").click()
    page.wait_for_timeout(1500)
    back = page.request.get(f"{URL}/api/recordings/{rid}").json()
    res["되돌리기"] = (f"처리 시각 {back.get('processed_at')} (원래 {old.get('processed_at')}), 전사 같음={back.get('transcript') == old.get('transcript')}, "
                    f"prev 남음={bool(back.get('prev'))}, 되돌리기 버튼={page.locator('.restore-btn').count()}")
    browser.close()

for k, v in res.items():
    print(f"{k}: {v}")
print("MADE " + json.dumps(made))
