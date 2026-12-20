"""녹음 파일 올리기를 Playwright로 확인한다 (화면의 "파일 올리기"로 올리고 처리 결과까지 본다).

1. 형식별: 폴더 안 파일마다 올려서 상태(done/error), 길이, 오류 문구, 받아쓴 글 앞부분, 요약 여부를 본다
2. 끊김: 조각 2개를 일부러 실패시켜도 다시 시도해 끝까지 올라가는지
3. 다시 불러오기: 큰 파일을 올리다 페이지를 다시 열고 같은 파일을 고르면 이어서 올리는지
4. 끌어다 놓기(PC)
5. (선택) 큰 파일을 터널 주소로: --tunnel URL --big 파일
사용법: PLAYWRIGHT_BROWSERS_PATH=bench/.pw/browsers bench/.pw/venv/bin/python bench/scripts/upload_check.py <파일 폴더> [--big 큰파일] [--tunnel URL]
마지막 줄에 만든 녹음 id를 출력한다 (시험 뒤 지우기용).
"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
import base64
import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

LOCAL = "http://localhost:8095"
args = sys.argv[1:]
folder = Path(args[0])
big = Path(args[args.index("--big") + 1]) if "--big" in args else None
tunnel = args[args.index("--tunnel") + 1] if "--tunnel" in args else None
MOBILE = dict(viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True, has_touch=True)
made, res = [], {}


def wait_rec(page, base, rid, sec=600):
    r = {}
    for _ in range(sec * 2):
        r = page.request.get(f"{base}/api/recordings/{rid}").json()
        if r["status"] == "recorded":  # 녹음은 저장만 된다: "텍스트로 만들기"
            page.request.post(f"{base}/api/recordings/{rid}/transcribe")
        if r["status"] in ("done", "error"):
            break
        time.sleep(0.5)
    return r


def upload_via_ui(page, base, path, sec=900):
    """파일 올리기 → 올리기 상자가 사라질 때까지 → 결과 녹음 id"""
    page.locator(".upload-input").set_input_files(str(path))
    box = page.locator(".record-card-mobile .upload-box")
    t0 = time.time()
    texts = []
    while time.time() - t0 < sec:
        if box.is_hidden():
            break
        texts.append(box.locator(".upload-text").inner_text())
        time.sleep(0.5)
    up_sec = round(time.time() - t0, 1)
    rid = page.evaluate("activeViewId")
    if rid:
        made.append(rid)
    return rid, up_sec, texts


with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_context(**MOBILE).new_page()
    page.goto(LOCAL)
    page.wait_for_timeout(1000)

    # 1) 형식별
    for f in sorted(folder.iterdir()):
        if f.name in ("base.wav",) or (big and f.resolve() == big.resolve()):
            continue
        rid, up_sec, _ = upload_via_ui(page, LOCAL, f)
        if not rid:
            res[f.name] = {"올리기": "실패", "상태줄": page.locator(".record-card-mobile .status-el").inner_text()}
            continue
        t0 = time.time()
        r = wait_rec(page, LOCAL, rid)
        page.wait_for_timeout(1500)
        res[f.name] = {"크기": f.stat().st_size, "상태": r["status"], "처리초": round(time.time() - t0, 1),
                       "길이": r.get("duration"), "오류": r.get("error"), "요약": bool(r.get("summary")),
                       "목록 표시": page.locator(f".hist-list-mobile [data-id='{rid}']").inner_text().replace("\n", " "),
                       "글": (r.get("transcript") or "")[:40]}
        print(f.name, json.dumps(res[f.name], ensure_ascii=False), flush=True)
    page.screenshot(path=str(folder.parent / "1_list.png"), full_page=True)

    if big:
        # 2) 끊김: PUT 조각 2번을 실패시킨다
        fails = {"n": 0}

        def flaky(route):
            if route.request.method == "PUT" and fails["n"] < 2 and "offset=0" not in route.request.url:
                fails["n"] += 1
                route.abort()
            else:
                route.continue_()
        ctx = browser.new_context(**MOBILE)
        pg = ctx.new_page()
        pg.route("**/api/uploads/*", flaky)
        pg.goto(LOCAL)
        rid, up_sec, texts = upload_via_ui(pg, LOCAL, big)
        res["2_끊김"] = {"실패시킨 조각": fails["n"], "올리기 초": up_sec, "녹음 id": rid,
                       "다시 시도 문구": next((t for t in texts if "다시 시도" in t), None),
                       "진행 문구 예": next((t for t in texts if "%" in t), None)}
        if rid:
            r = wait_rec(pg, LOCAL, rid)
            res["2_끊김"].update(상태=r["status"], 길이=r.get("duration"), 오류=r.get("error"))
        print("2_끊김", json.dumps(res["2_끊김"], ensure_ascii=False), flush=True)
        ctx.close()

        # 3) 다시 불러오기 → 같은 파일 다시 고르기
        ctx = browser.new_context(**MOBILE)
        pg = ctx.new_page()
        pg.goto(LOCAL)
        pg.locator(".upload-input").set_input_files(str(big))
        box = pg.locator(".record-card-mobile .upload-box")
        while "%" not in box.locator(".upload-text").inner_text() or \
                int(box.locator(".upload-text").inner_text().split("%")[0].split()[-1]) < 30:
            time.sleep(0.2)
        before = box.locator(".upload-text").inner_text()
        pg.reload()
        pg.wait_for_timeout(1500)
        pg.locator(".upload-input").set_input_files(str(big))
        pg.wait_for_timeout(1200)
        first = box.locator(".upload-text").inner_text()
        rid, up_sec, texts = upload_via_ui(pg, LOCAL, big) if False else (None, None, None)
        t0 = time.time()
        while box.is_visible() and time.time() - t0 < 300:
            time.sleep(0.5)
        rid = pg.evaluate("activeViewId")
        if rid:
            made.append(rid)
        res["3_다시불러오기"] = {"끊기 전": before, "다시 고른 직후": first, "녹음 id": rid}
        if rid:
            r = wait_rec(pg, LOCAL, rid)
            res["3_다시불러오기"].update(상태=r["status"], 길이=r.get("duration"))
        print("3_다시불러오기", json.dumps(res["3_다시불러오기"], ensure_ascii=False), flush=True)
        ctx.close()

    # 4) 끌어다 놓기 (PC)
    pc = browser.new_context(viewport={"width": 1280, "height": 900}).new_page()
    pc.goto(LOCAL)
    f = folder / "galaxy.m4a"
    b64 = base64.b64encode(f.read_bytes()).decode()
    pc.evaluate("""([b64, name]) => {
      const bin = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
      const dt = new DataTransfer();
      dt.items.add(new File([bin], name, { type: "audio/mp4" }));
      window.dispatchEvent(new DragEvent("dragenter", { dataTransfer: dt }));
      window.__dt = dt;
    }""", [b64, "끌어다놓기.m4a"])
    overlay = pc.locator(".drop-overlay").is_visible()
    pc.screenshot(path=str(folder.parent / "4_drop_overlay.png"))
    pc.evaluate("window.dispatchEvent(new DragEvent('drop', { dataTransfer: window.__dt, cancelable: true }))")
    t0 = time.time()
    while pc.locator(".sidebar .upload-box").is_visible() or time.time() - t0 < 1:
        time.sleep(0.3)
    rid = pc.evaluate("activeViewId")
    if rid:
        made.append(rid)
        r = wait_rec(pc, LOCAL, rid)
        pc.wait_for_timeout(1500)
        pc.screenshot(path=str(folder.parent / "4_drop_result.png"))
        res["4_끌어다놓기"] = {"덮개 보임": overlay, "상태": r["status"], "파일 이름": r.get("filename")}
    else:
        res["4_끌어다놓기"] = {"덮개 보임": overlay, "상태줄": pc.locator(".sidebar .status-el").inner_text()}
    print("4_끌어다놓기", json.dumps(res["4_끌어다놓기"], ensure_ascii=False), flush=True)

    # 5) 큰 파일을 터널로
    if big and tunnel:
        tp = browser.new_context(**MOBILE).new_page()
        tp.goto(tunnel)
        tp.wait_for_timeout(2000)
        rid, up_sec, texts = upload_via_ui(tp, tunnel, big, sec=1800)
        res["5_터널"] = {"크기MB": round(big.stat().st_size / 1e6, 1), "올리기 초": up_sec, "녹음 id": rid,
                       "마지막 진행 문구": next((t for t in reversed(texts) if "%" in t), None)}
        if rid:
            t0 = time.time()
            r = wait_rec(tp, tunnel, rid)
            res["5_터널"].update(상태=r["status"], 처리초=round(time.time() - t0, 1), 길이=r.get("duration"), 오류=r.get("error"))
        print("5_터널", json.dumps(res["5_터널"], ensure_ascii=False), flush=True)
    browser.close()

print(" ".join(sorted(set(made))))
