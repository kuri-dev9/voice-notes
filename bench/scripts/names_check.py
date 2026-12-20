"""화자 이름·줄 화자 바꾸기·내보내기·화자 수 맞추기/다시 처리 때 이름 옮기기를 시험 녹음으로 확인한다.
사용법: PLAYWRIGHT_BROWSERS_PATH=bench/.pw/browsers bench/.pw/venv/bin/python bench/scripts/names_check.py <wav> <결과 폴더>
마지막 줄에 만든 녹음 id를 출력한다 (시험 뒤 지우기용).
"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

B = "http://localhost:8095"
wav, out = Path(sys.argv[1]), Path(sys.argv[2])
out.mkdir(parents=True, exist_ok=True)
res = {}


def wait(pg, rid, sec=600):
    for _ in range(sec):
        d = pg.request.get(f"{B}/api/recordings/{rid}").json()
        if d["status"] == "recorded":  # 녹음은 저장만 된다: "텍스트로 만들기"
            pg.request.post(f"{B}/api/recordings/{rid}/transcribe")
        if d["status"] in ("done", "error"):
            return d
        time.sleep(1)
    return d


def who(d):
    names = d.get("speaker_names") or {}
    return [names.get(str(l["speaker"]), f"화자 {l['speaker']}") for l in d["lines"]]


with sync_playwright() as p:
    b = p.chromium.launch()
    pg = b.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True, accept_downloads=True).new_page()
    pg.goto(B)
    pg.wait_for_timeout(800)
    pg.locator(".upload-input").set_input_files(str(wav))
    while pg.locator(".record-card-mobile .upload-box").is_visible():
        time.sleep(0.5)
    rid = pg.evaluate("activeViewId")
    d = wait(pg, rid)
    res["처리"] = {"상태": d["status"], "화자": d.get("speakers"), "목소리": d.get("voices"), "줄": len(d["lines"])}
    pg.wait_for_timeout(1500)
    pg.locator(".rv-btn[data-view='transcript']").click()

    # 이름 붙이기 (prompt 창에 입력)
    for spk, name in (("1", "김팀장"), ("2", "이대리")):
        pg.once("dialog", lambda dlg, name=name: dlg.accept(name))
        pg.locator(f".name-btn[data-spk='{spk}']").first.click()
        pg.wait_for_timeout(800)
    d = pg.request.get(f"{B}/api/recordings/{rid}").json()
    res["이름"] = {"meta": d.get("speaker_names"), "전사 첫 줄": d["transcript"].splitlines()[0][:40],
                 "화면 이름": pg.locator(".name-btn").first.inner_text()}
    pg.screenshot(path=str(out / "1_names.png"))

    # 줄 하나 화자 바꾸기 → 새 화자
    before = d["lines"][1]["speaker"]
    pg.once("dialog", lambda dlg: dlg.accept(""))  # 새 화자의 이름은 비워 둔다
    pg.locator(".line-spk[data-i='1']").focus()    # 화자 목록은 누를 때 채워진다
    pg.locator(".line-spk[data-i='1']").select_option("0")
    pg.wait_for_timeout(1000)
    d = pg.request.get(f"{B}/api/recordings/{rid}").json()
    res["줄 바꾸기"] = {"전": before, "후": d["lines"][1]["speaker"], "edited": d["lines"][1].get("edited"), "화자 수": d["speakers"],
                     "화면 표시": pg.locator(".transcript-line[data-i='1'] .line-time").inner_text()}
    # 다시 원래 화자로
    pg.locator(".line-spk[data-i='1']").focus()
    pg.locator(".line-spk[data-i='1']").select_option(str(before))
    pg.wait_for_timeout(1000)
    d = pg.request.get(f"{B}/api/recordings/{rid}").json()
    res["줄 되돌리기"] = {"후": d["lines"][1]["speaker"], "화자 수": d["speakers"]}

    # 내보내기 (화면의 링크로 내려받기)
    pg.locator(".rv-btn[data-view='summary']").click()
    for fmt, sel in (("md", "a[href*='fmt=md']"), ("txt", "a[href*='fmt=txt']")):
        with pg.expect_download() as dl:
            pg.locator(sel).click()
        f = out / f"export.{fmt}"
        dl.value.save_as(str(f))
        res[f"내보내기 {fmt}"] = {"파일 이름": dl.value.suggested_filename, "앞부분": f.read_text(encoding="utf-8")[:160]}

    # 요약 다시 만들기 → 이름이 요약에 들어가는지
    pg.request.post(f"{B}/api/recordings/{rid}/summary")
    d = wait(pg, rid)
    res["요약에 이름"] = {"김팀장": "김팀장" in (d.get("summary") or ""), "이대리": "이대리" in (d.get("summary") or ""),
                     "요약 앞": (d.get("summary") or "")[:120]}

    # 화자 수 맞추기 → 이름 옮기기
    old = who(d)
    for n in (2, 0):
        d = pg.request.post(f"{B}/api/recordings/{rid}/speakers", multipart={"num_speakers": str(n)}).json()
        d = wait(pg, rid)
        new = who(d)
        same = sum(1 for a, c in zip(old, new) if a == c) if len(old) == len(new) else None
        res[f"화자 수 {n or '자동'}"] = {"이름": d.get("speaker_names"), "버린 이름": d.get("names_dropped"),
                                       "화자 수": d.get("speakers"), "줄 수": len(d["lines"]), "이름이 같은 줄 비율": f"{same}/{len(old)}" if same is not None else "줄 수 바뀜"}

    # 다시 처리 → 이름 옮기기
    pg.request.post(f"{B}/api/recordings/{rid}/reprocess")
    time.sleep(2)
    d = wait(pg, rid)
    res["다시 처리"] = {"이름": d.get("speaker_names"), "버린 이름": d.get("names_dropped"), "화자 수": d.get("speakers")}
    pg.goto(B)
    pg.wait_for_timeout(1000)
    pg.locator(f".hist-list-mobile [data-id='{rid}']").click()
    pg.wait_for_timeout(1200)
    pg.locator(".rv-btn[data-view='transcript']").click()
    pg.screenshot(path=str(out / "2_after_reprocess.png"))
    b.close()

print(json.dumps(res, ensure_ascii=False, indent=1))
print(rid)
