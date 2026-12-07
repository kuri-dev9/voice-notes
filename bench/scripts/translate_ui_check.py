"""실시간 번역 탭 화면 확인 (Playwright, 가짜 마이크로 wav를 흘려 넣는다).

데스크톱에서 번역 녹음을 RECORD_SEC초 하면서 화면을 1초마다 기록하고 몇 장 찍는다:
- 엔진 표시, 언어팩 버튼(설치된 언어면 숨김), 용어집 체크박스
- 초벌 번역(흐림) → 확정 번역으로 바뀌는지, 원문 줄이 바뀌는지(Apple 글 → Whisper 글), "고친 곳" 표시
- 전체 화면, 폰 너비(412px), 기존 녹음 화면
설치·실행은 mobile_ui_check.py와 같다:
  PLAYWRIGHT_BROWSERS_PATH=bench/.pw/browsers bench/.pw/venv/bin/python bench/scripts/translate_ui_check.py <wav> <스크린샷 폴더>
만든 녹음 id를 마지막 줄에 출력한다 (시험 뒤 지우기용).
"""
import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

URL = "http://localhost:8095"
RECORD_SEC = 70
wav, out = Path(sys.argv[1]).resolve(), Path(sys.argv[2])
out.mkdir(parents=True, exist_ok=True)
ARGS = ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", f"--use-file-for-fake-audio-capture={wav}"]
SNAP = """() => [...document.querySelectorAll('.tr-view .tr-line')].map(l => ({
  live: l.classList.contains('live'),
  src: l.querySelector('.tr-src')?.innerText || '',
  dst: [...l.querySelectorAll('.tr-dst')].map(d => ({cls: d.className, text: d.innerText})),
  fix: l.querySelector('.tr-fix')?.innerText || null}))"""
report = {}

with sync_playwright() as p:
    browser = p.chromium.launch(args=ARGS)
    # ---- 데스크톱
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    page.goto(URL)
    page.screenshot(path=out / "1_record_tab_desktop.png")
    page.click('.tab[data-tab="translate"]')
    page.wait_for_timeout(1500)
    report["engine_text"] = page.locator(".tr-engine").inner_text()
    report["install_hidden"] = page.locator(".tr-install").is_hidden()
    report["glossary_checkbox"] = page.locator(".tr-gl-chk").is_visible()
    page.screenshot(path=out / "2_translate_idle_desktop.png")
    page.click(".tr-rec-btn")
    rid, history, t0 = None, [], time.time()
    shots = {12: "3_translate_live_12s", 30: "4_translate_live_30s"}
    while time.time() - t0 < RECORD_SEC:
        page.wait_for_timeout(1000)
        sec = int(time.time() - t0)
        if rid is None:
            act = page.evaluate("localStorage.getItem('vn.active')")
            rid = json.loads(act)["id"] if act else None
        history.append({"t": sec, "lines": page.evaluate(SNAP), "engine": page.locator(".tr-engine").inner_text()})
        if sec in shots:
            page.screenshot(path=out / f"{shots.pop(sec)}.png")
        if sec >= 45 and "fs" not in report:
            page.click(".tr-full-btn")
            page.wait_for_timeout(1500)
            page.screenshot(path=out / "5_translate_fullscreen.png")
            report["fs"] = True
            page.click(".tr-full-btn")
    # "고친 곳" 그리기 확인: 지금 화면의 첫 줄에 고친 곳을 넣고 다시 그린다 (혼합 방식에서는 드물게만 생긴다)
    report["fix_render"] = page.evaluate("""() => { if (!rec || !rec.lines.length) return null;
        rec.lines[0].fix = [['퍼웨어', '펌웨어']]; renderTranslate();
        return document.querySelector('.tr-view .tr-fix')?.innerText || null; }""")
    page.screenshot(path=out / "6_fix_render.png")
    page.click(".tr-rec-btn")
    page.wait_for_timeout(8000)
    page.screenshot(path=out / "7_after_stop.png")
    # ---- 폰 너비
    m = browser.new_page(viewport={"width": 412, "height": 915}, device_scale_factor=2, is_mobile=True, has_touch=True)
    m.goto(URL)
    m.screenshot(path=out / "8_record_tab_mobile.png")
    m.click('.tab[data-tab="translate"]')
    m.wait_for_timeout(1500)
    m.screenshot(path=out / "9_translate_mobile.png")
    report["mobile_overflow"] = m.evaluate("document.documentElement.scrollWidth > window.innerWidth")
    browser.close()

# 기록 분석: 초벌 → 확정, 원문 줄 바뀜
draft_then_final, src_changed, seen_draft = 0, 0, set()
first_src: dict[int, str] = {}
for h in history:
    for i, l in enumerate(h["lines"]):
        if l["live"]:
            continue
        if any("draft" in d["cls"] for d in l["dst"]):
            seen_draft.add(i)
        elif i in seen_draft and any(d["cls"] == "tr-dst" for d in l["dst"]):
            seen_draft.discard(i); draft_then_final += 1
        if i not in first_src:
            first_src[i] = l["src"]
        elif first_src[i] != l["src"] and first_src[i] is not None:
            src_changed += 1; first_src[i] = None
report.update(lines=len(history[-1]["lines"]) if history else 0, draft_then_final=draft_then_final,
              src_line_changed=src_changed, live_draft_seen=any(l["live"] and any("draft" in d["cls"] for d in l["dst"])
                                                                for h in history for l in h["lines"]),
              engine_during=sorted({h["engine"] for h in history}))
(out / "history.json").write_text(json.dumps(history, ensure_ascii=False, indent=1), encoding="utf-8")
print(json.dumps(report, ensure_ascii=False, indent=1))
print(rid)
