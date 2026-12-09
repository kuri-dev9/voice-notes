"""녹음 목록 편집·용어집 탭·요약 화면 확인 (Playwright).

시험용 녹음 두 개(이름·목록 / 휴지통·완전 삭제)로만 바꾸기를 하고, 사용자 녹음은 열어 보기·마우스 올리기만 한다.
  PLAYWRIGHT_BROWSERS_PATH=bench/.pw/browsers bench/.pw/venv/bin/python bench/scripts/notes_ui_check.py <시험녹음1> <시험녹음2> <보기만 할 녹음> <스크린샷 폴더>
시험 목록("시험목록")은 끝에 지운다.
"""
import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

URL = "http://localhost:8095"
t1, t2, view_id, out = sys.argv[1], sys.argv[2], sys.argv[3], Path(sys.argv[4])
out.mkdir(parents=True, exist_ok=True)
report: dict = {}
answers: list = []  # prompt/confirm에 차례로 줄 답 (None이면 취소)


def on_dialog(d):
    a = answers.pop(0) if answers else ""
    report.setdefault("dialogs", []).append(d.message[:40])
    d.dismiss() if a is None else d.accept(a if d.type == "prompt" else None)


def item(page, rid):
    return page.locator(f'.hist-list [data-id="{rid}"]')


def menu(page, rid, label):
    item(page, rid).hover()
    item(page, rid).locator(".hi-more").click()
    page.locator(".pop-menu button", has_text=label).first.click()
    page.wait_for_timeout(600)


def lists_text(page):
    return page.locator(".list-rows").inner_text().replace("\n", " ")


with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    page.on("dialog", on_dialog)
    page.goto(URL)
    page.evaluate("localStorage.removeItem('vn.list')")
    page.reload()
    page.wait_for_timeout(1200)
    page.screenshot(path=out / "1_desktop_list.png")
    # 용어집 탭 분리
    report["notes_has_glossary"] = page.locator('[data-panel="notes"] .gl-card').count()
    page.click('.tab[data-tab="glossary"]')
    page.wait_for_timeout(800)
    report["glossary_tab_visible"] = page.locator(".gl-card").is_visible()
    report["glossary_history"] = page.locator(".gl-history").inner_text()[:200]
    page.screenshot(path=out / "2_glossary_tab.png", full_page=True)
    page.click('.tab[data-tab="notes"]')
    # 목록 만들기
    answers.append("시험목록")
    page.click(".list-add")
    page.wait_for_timeout(800)
    report["after_create"] = lists_text(page)
    page.locator(".list-row", has_text="전체").click()
    # 이름 바꾸기
    answers.append("시험 녹음 이름")
    menu(page, t1, "이름 바꾸기")
    report["renamed"] = item(page, t1).locator(".hi-title").inner_text()
    # 끌어다 놓기로 목록에 넣기
    item(page, t1).drag_to(page.locator(".list-row", has_text="시험목록"))
    page.wait_for_timeout(800)
    report["after_drag"] = lists_text(page)
    # 메뉴로 옮기기: 시험녹음2를 시험목록에 넣었다가 목록 없음으로
    menu(page, t2, "목록으로 옮기기")
    page.locator(".pop-menu button", has_text="시험목록").click()
    page.wait_for_timeout(800)
    report["after_menu_move"] = lists_text(page)
    page.locator(".list-row", has_text="시험목록").click()
    page.wait_for_timeout(500)
    report["list_filter_items"] = page.locator(".hist-list .hist-item").count()
    page.screenshot(path=out / "3_list_filter.png")
    menu(page, t2, "목록으로 옮기기")
    page.locator(".pop-menu button", has_text="목록 없음").click()
    page.wait_for_timeout(800)
    report["after_move_out"] = lists_text(page)
    page.locator(".list-row", has_text="전체").click()
    # 짧은 요약 툴팁 (사용자 녹음: 마우스만 올린다)
    item(page, view_id).hover()
    page.wait_for_timeout(400)
    report["tooltip"] = page.locator(".brief-tip").inner_text() if page.locator(".brief-tip").is_visible() else None
    page.screenshot(path=out / "4_tooltip.png")
    # 요약 화면: 사용자 녹음(예전 형식)과 시험 녹음(새 형식)
    item(page, view_id).click()
    page.wait_for_timeout(1500)
    report["old_summary_sections"] = page.locator(".result-summary .sum-sec .sum-h").all_inner_texts()
    page.screenshot(path=out / "5_summary_old.png", full_page=True)
    item(page, t1).click()
    page.wait_for_timeout(1500)
    report["new_summary_title"] = page.locator(".sum-title").inner_text() if page.locator(".sum-title").count() else None
    report["new_summary_brief"] = page.locator(".sum-brief").inner_text() if page.locator(".sum-brief").count() else None
    report["new_summary_sections"] = page.locator(".result-summary .sum-sec .sum-h").all_inner_texts()
    page.screenshot(path=out / "6_summary_new.png", full_page=True)
    # 내보내기 파일 이름에 녹음 이름
    r = page.request.get(f"{URL}/api/recordings/{t1}/export?fmt=md&tz=-540")
    report["export_name"] = r.headers.get("content-disposition")
    report["export_head"] = r.text().splitlines()[0]
    # 휴지통 → 되살리기 → 다시 휴지통 → 완전 삭제
    menu(page, t2, "휴지통으로")
    report["after_trash"] = lists_text(page)
    page.locator(".list-row", has_text="휴지통").click()
    page.wait_for_timeout(500)
    page.screenshot(path=out / "7_trash.png")
    menu(page, t2, "되살리기")
    report["after_untrash"] = lists_text(page)
    page.locator(".list-row", has_text="전체").click()
    menu(page, t2, "휴지통으로")
    page.locator(".list-row", has_text="휴지통").click()
    page.wait_for_timeout(400)
    answers.append(True)
    menu(page, t2, "완전히 지우기")
    report["after_delete"] = lists_text(page)
    report["t2_meta_gone"] = page.request.get(f"{URL}/api/recordings/{t2}").status == 404
    page.locator(".list-row", has_text="전체").click()
    # ---- 폰 너비
    m = browser.new_page(viewport={"width": 412, "height": 915}, device_scale_factor=2, is_mobile=True, has_touch=True)
    m.on("dialog", on_dialog)
    m.goto(URL)
    m.wait_for_timeout(1200)
    report["mobile_overflow"] = m.evaluate("document.documentElement.scrollWidth > window.innerWidth")
    report["mobile_tabs"] = m.locator(".tab").all_inner_texts()
    report["mobile_options"] = m.locator(".list-select-mobile option").all_inner_texts()
    report["mobile_row_briefs"] = m.locator(".hist-list-mobile .row-brief").count()
    m.locator(".hist-card-mobile").scroll_into_view_if_needed()
    m.screenshot(path=out / "8_mobile_list.png", full_page=True)
    m.locator(f'.hist-list-mobile [data-id="{t1}"] .hi-more').click()
    m.wait_for_timeout(400)
    report["mobile_menu"] = m.locator(".pop-menu button").all_inner_texts()
    m.screenshot(path=out / "9_mobile_menu.png")
    m.locator(".pop-menu button", has_text="목록으로 옮기기").click()
    m.wait_for_timeout(300)
    report["mobile_submenu"] = m.locator(".pop-menu button").all_inner_texts()
    m.mouse.click(5, 5)
    m.click('.tab[data-tab="glossary"]')
    m.wait_for_timeout(600)
    m.screenshot(path=out / "10_mobile_glossary.png")
    # 시험 목록 지우기 (안의 녹음은 목록 없음으로). 목록 칸은 녹음·요약 탭에 있다
    m.click('.tab[data-tab="notes"]')
    m.select_option(".list-select-mobile", label=next(o for o in report["mobile_options"] if o.startswith("시험목록")))
    m.wait_for_timeout(400)
    answers.append(True)
    m.locator(".list-more-mobile").click()
    m.locator(".pop-menu button", has_text="이 목록 지우기").click()
    m.wait_for_timeout(800)
    report["after_list_delete"] = m.locator(".list-select-mobile option").all_inner_texts()
    report["t1_list_after"] = json.loads(m.request.get(f"{URL}/api/recordings/{t1}").text()).get("list_id")
    browser.close()

print(json.dumps(report, ensure_ascii=False, indent=1))
