"""끝난 녹음 화면이 요약 먼저 → "대화 내용"으로 들어가 대화 줄과 화자 수 맞추기를 보는지 PC·모바일 폭에서 확인한다.
데이터는 바꾸지 않는다(화자 수 선택은 누르지 않고 보이는지만 본다).
사용법: PLAYWRIGHT_BROWSERS_PATH=bench/.pw/browsers bench/.pw/venv/bin/python bench/scripts/result_view_check.py <녹음 id> <스크린샷 폴더>
"""
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

URL = "http://localhost:8095"
rid, out = sys.argv[1], Path(sys.argv[2])
out.mkdir(parents=True, exist_ok=True)
SIZES = {"pc": dict(viewport={"width": 1280, "height": 900}),
         "mobile": dict(viewport={"width": 390, "height": 844}, device_scale_factor=3, is_mobile=True, has_touch=True)}
vis = lambda page, sel: page.locator(sel).first.is_visible()

with sync_playwright() as p:
    browser = p.chromium.launch()
    for name, opts in SIZES.items():
        page = browser.new_context(**opts).new_page()
        page.goto(URL)
        lst = ".hist-list" if name == "pc" else ".hist-list-mobile"
        page.locator(f"{lst} [data-id='{rid}']").click()
        page.wait_for_selector(".result-views:not([hidden])")
        page.wait_for_timeout(1200)  # 목록을 누르면 맨 위로 부드럽게 올라간다
        print(f"[{name}] 처음: 요약 보임={vis(page, '.card-summary')} 대화 보임={vis(page, '.card-transcript')} "
              f"대화 보기 버튼={vis(page, '.open-transcript')} 요약 글={page.locator('.result-summary').inner_text()[:40]!r}")
        page.screenshot(path=str(out / f"{name}_1_summary.png"))
        page.locator(".open-transcript").click()
        page.wait_for_timeout(500)
        lines = page.locator(".result-transcript").inner_text()
        print(f"[{name}] 대화 내용: 요약 보임={vis(page, '.card-summary')} 대화 보임={vis(page, '.card-transcript')} "
              f"화자 수 맞추기 보임={vis(page, '.result-spk')} ({page.locator('.result-spk-hint').inner_text()}) 글자 수={len(lines)}")
        page.screenshot(path=str(out / f"{name}_2_transcript.png"))
        page.locator(".rv-btn[data-view='summary']").click()
        page.wait_for_timeout(300)
        print(f"[{name}] 요약 탭 다시: 요약 보임={vis(page, '.card-summary')} 대화 보임={vis(page, '.card-transcript')}")
    browser.close()
