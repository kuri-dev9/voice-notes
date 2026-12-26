"""휴지통 [모두 지우기]를 가짜 서버와 지어낸 회의로 확인한다 (1280·390, 15초쯤). 실제 서버와 data 폴더는 쓰지 않는다.
사용법: PLAYWRIGHT_BROWSERS_PATH=bench/.pw/browsers python bench/scripts/trash_all_check.py <스크린샷 폴더>
"""
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from fake_server import A, URL
from playwright.sync_api import sync_playwright

OUT = Path(sys.argv[1])
OUT.mkdir(parents=True, exist_ok=True)
DIRS = ((A.RECORDINGS_DIR, "wav"), (A.TRANSCRIPTS_DIR, "txt"), (A.SUMMARIES_DIR, "txt"))
now = datetime.now(timezone.utc).isoformat()
bad = 0


def ok(name, cond, extra=""):
    global bad
    bad += not cond
    print("통과" if cond else f"실패 {extra}", name, flush=True)


def put(rid, gone, status="done"):
    for d, ext in DIRS:
        (d / f"{rid}.{ext}").write_text("x")
    A.upsert_meta({"id": rid, "title": rid, "created_at": now, "status": status, "duration": 5, **({"deleted_at": now} if gone else {})})


def ids():
    return {i["id"] for i in A.read_meta()}


def files(rid):
    return sum(len(list(d.glob(f"{rid}.*"))) for d, _ in DIRS)


with sync_playwright() as p:
    b = p.chromium.launch()
    for w, h in ((1280, 800), (390, 844)):
        A.write_meta([])
        put("keep1", False)
        for r in ("gone1", "gone2", "back1", "none1"):
            put(r, True)
        put("busy1", True, "transcribing")
        page = b.new_page(viewport={"width": w, "height": h}, has_touch=w < 700)
        errs, asked, sent, hook = [], [], [], [None]
        page.on("pageerror", lambda e: errs.append(str(e)))
        # 일부러 낸 404·409는 브라우저가 콘솔에 적는다
        page.on("console", lambda m: m.type == "error" and "status of 40" not in m.text and errs.append(m.text))

        def dialog(d):
            asked.append(d.message)
            if hook[0]:
                hook[0]()
                d.accept()
            else:
                d.dismiss()

        def slow(route):  # 지우는 동안의 화면을 볼 수 있게 조금 늦춘다
            if route.request.method == "DELETE":
                sent.append(route.request.url.rsplit("/", 1)[1])
                time.sleep(0.25)
            route.continue_()

        page.on("dialog", dialog)
        page.route("**/api/recordings/*", slow)
        page.goto(URL)
        if w < 700:
            page.locator(".ham").click()
        head, btn, toast = page.locator(".trash-btn"), page.locator(".trash-all"), lambda: page.evaluate("document.body.innerText")
        head.click()
        btn.wait_for()
        page.wait_for_timeout(300)
        page.screenshot(path=str(OUT / f"trash-{w}.png"))
        r, t = btn.bounding_box(), head.bounding_box()
        ok(f"{w} 단추가 화면 안, 접기와 떨어짐", r["x"] >= 0 and r["x"] + r["width"] <= w and r["y"] - t["y"] - t["height"] >= 8 and (w > 700 or r["height"] >= 44), (r, t))
        btn.click()
        page.wait_for_timeout(300)
        ok(f"{w} 개수를 묻고, 취소하면 그대로", "녹음 5개를" in asked[0] and len(ids()) == 6 and not sent, asked)

        def meanwhile():  # 확인 창이 떠 있는 사이 다른 기기에서: 하나는 되살리고, 하나는 이미 지웠고, 하나는 새로 버렸다
            A.patch_meta("back1", deleted_at=None)
            A.delete_recording("none1")
            put("late1", True)

        hook[0] = meanwhile
        page.evaluate("() => { const b = document.querySelector('.trash-all'); b.click(); b.click(); }")  # 두 번 누름
        page.wait_for_timeout(350)
        ok(f"{w} 지우는 동안 단추가 막히고 몇 번째인지 나옴", btn.is_disabled() and "/5 지우는 중" in btn.inner_text(), btn.inner_text())
        page.wait_for_function("document.querySelector('.trash-name').textContent === '휴지통 (2)'")
        ok(f"{w} 두 번 눌러도 한 번만, 하나씩", len(asked) == 2 and sorted(sent) == ["back1", "busy1", "gone1", "gone2", "none1"], (asked, sent))
        ok(f"{w} 되살린 것·처리 중·새로 버린 것·목록은 그대로", ids() == {"keep1", "back1", "busy1", "late1"} and all(files(x) == 3 for x in ids()) and not files("gone1") + files("gone2"), ids())
        ok(f"{w} 결과 알림", "3개를 지웠고 2개는 못 지웠어요" in page.evaluate("[...document.querySelectorAll('body *')].map(e => e.childElementCount ? '' : e.textContent).join('|')"))
        A.patch_meta("busy1", status="done")
        page.reload()
        if w < 700:
            page.locator(".ham").click()
        head.click()
        hook[0] = lambda: None
        btn.click()
        page.wait_for_function("document.querySelector('.trash-name').textContent === '휴지통'")
        ok(f"{w} 모두 지우면 단추가 사라짐", ids() == {"keep1", "back1"} and not btn.is_visible() and "비어 있어요" in page.locator(".trash-list").inner_text())
        ok(f"{w} 콘솔 오류 없음", not errs, errs)
        page.close()
    b.close()
sys.exit(bool(bad))
