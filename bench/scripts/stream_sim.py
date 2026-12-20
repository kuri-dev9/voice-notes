"""브라우저 대신 wav를 실시간 속도로 WebSocket(/ws/stream)에 흘려보내 스트리밍 품질을 잰다.

측정:
- 확정 지연: 줄에 들어간 텍스트의 끝 시각(오디오 기준)이 실제로 흘러간 뒤 몇 초 만에 화면에 확정됐나
- 임시 텍스트 지연: 말한 뒤 몇 초 만에 회색 임시 텍스트로라도 처음 보였나 (정답 차례 끝 기준)
- 말 시작 → 화면 변화: 정답 차례가 시작된 뒤 화면 글자(확정+임시)가 처음 늘어나기까지. 글자 내용과 상관없어서
  받아쓰기가 많이 틀리는 잡음 조건에서도 "말했는데 화면이 가만히 있는 시간"을 잴 수 있다
- 종료 → 실시간 최종(final) / 종료 → 정밀 처리 완료(done) 시간
- 실시간 결과와 정밀 결과 각각의 CER, 화자 정확도, 화자 수

- --translate ko,en: 실시간 번역 녹음으로 보낸다. 말 끝 → 번역 표시 지연, 줄 언어 정확도, 언어별 오류율도 잰다
  (정답 json 차례에 lang이 있어야 한다. bench/scripts/make_mixed.py)

- 말 끝 → 확정: 정답 차례마다, 그 차례의 마지막 6글자가 확정된 줄(임시 글자 말고)에 처음 나타나기까지

사용법: python stream_sim.py <wav> <정답 json> [속도배수=1.0] [--disconnect 초] [--speakers 녹음전인원] [--translate ko,en]
                             [--engine apple|whisper] [--no-post] [--out 결과.json]
- --no-post: 멈춘 뒤 "텍스트로 만들기"를 하지 않는다. 실시간 결과만 재고 정밀 결과는 비운다
- --light: 번역 녹음 '가볍게(번역 속도 우선)'를 켜고 시작한다 (서버 light=1)
"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
import asyncio
import json
import re
import sys
import time
import urllib.request
from pathlib import Path

import jiwer
import numpy as np
import soundfile as sf
import websockets
from scipy.optimize import linear_sum_assignment

WEB = "127.0.0.1:8095"
DATA = Path(__file__).resolve().parents[2] / "data"
argv = sys.argv[1:]


def opt(name, default=None, cast=str):
    if name in argv:
        i = argv.index(name)
        v = argv[i + 1]
        del argv[i:i + 2]
        return cast(v)
    return default


disconnect_at = opt("--disconnect", None, float)
out_path = opt("--out", None)
spk_sim = opt("--spk-sim", None, float)
speakers = opt("--speakers", 0, int)  # 녹음 전에 고른 화자 수 (0이면 자동)
translate = opt("--translate", None)  # 실시간 번역 녹음 언어 쌍 (예: ko,en)
engine = opt("--engine", None)        # 받아쓰기 엔진 (apple|whisper, 없으면 서버가 고름)
no_post = "--no-post" in argv
light = "--light" in argv
if light:
    argv.remove("--light")
if no_post:
    argv.remove("--no-post")
wav, ref_path = Path(argv[0]), Path(argv[1])
speed = float(argv[2]) if len(argv) > 2 else 1.0
turns = json.loads(ref_path.read_text(encoding="utf-8"))
audio, sr = sf.read(str(wav), dtype="float32")
pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes()
FRAME = 1600 * 2  # 100ms


def norm(s):
    return re.sub(r"[^\w]|_", "", s)


def speaker_acc(lines):
    if not lines:
        return 0.0
    hyp = sorted({l["speaker"] for l in lines}); ref = sorted({t["speaker"] for t in turns})
    m = np.zeros((len(hyp), len(ref)))
    for l in lines:
        for t in turns:
            ov = min(l["end"], t["end"]) - max(l["start"], t["start"])
            if ov > 0:
                m[hyp.index(l["speaker"]), ref.index(t["speaker"])] += ov
    r, c = linear_sum_assignment(-m)
    return float(m[r, c].sum() / m.sum())


def cer(text):
    return jiwer.cer("".join(norm(t["text"]) for t in turns), norm(text) or "-")


def cut_report(utts):
    """번역 단위(발화)가 정답 차례와 얼마나 맞나. 잘림: 한 차례가 발화 여러 개로 나뉨(문장 중간에서 확정·번역),
    붙음: 발화 하나가 차례 여러 개에 걸침(두 사람 말이 한 번역에 섞임). 0.3초 넘게 겹치면 걸친 것으로 본다"""
    ov = lambda a, b: min(a["end"], b["end"]) - max(a["start"], b["start"]) > 0.3
    cut = sum(1 for t in turns if sum(1 for u in utts if ov(u, t)) > 1)
    merged = sum(1 for u in utts if sum(1 for t in turns if ov(u, t)) > 1)
    return {"잘린_차례": f"{cut}/{len(turns)}", "붙은_발화": f"{merged}/{len(utts)}"}


def lang_report(lines):
    """줄 언어 정확도(정답 차례와 겹치는 시간 기준)와 언어별 오류율 (한국어·일본어 CER, 영어 WER)"""
    ok = tot = 0.0
    for l in lines:
        for t in turns:
            ov = min(l["end"], t["end"]) - max(l["start"], t["start"])
            if ov > 0:
                tot += ov
                ok += ov if l.get("lang") == t.get("lang") else 0
    out = {"lang_acc": round(ok / tot, 4) if tot else None}
    ref_ko = "".join(norm(t["text"]) for t in turns if t.get("lang") == "ko")
    hyp_ko = "".join(norm(l["text"]) for l in lines if l.get("lang") == "ko")
    words = lambda s: " ".join(re.sub(r"[^\w\s]", " ", s.lower()).split())
    ref_en = words(" ".join(t["text"] for t in turns if t.get("lang") == "en"))
    hyp_en = words(" ".join(l["text"] for l in lines if l.get("lang") == "en"))
    if ref_ko:
        out["ko_cer"] = round(jiwer.cer(ref_ko, hyp_ko or "-"), 4)
    if ref_en:
        out["en_wer"] = round(jiwer.wer(ref_en, hyp_en or "-"), 4)
    # 일본어는 띄어쓰기가 없어 한국어처럼 글자 단위(CER). 숫자 표기(二十 / 20)·한자/가나 차이도 오류로 센다
    ref_ja = "".join(norm(t["text"]) for t in turns if t.get("lang") == "ja")
    hyp_ja = "".join(norm(l["text"]) for l in lines if l.get("lang") == "ja")
    if ref_ja:
        out["ja_cer"] = round(jiwer.cer(ref_ja, hyp_ja or "-"), 4)
    return out


async def main():
    lines: list[dict] = []
    commit_lag, first_seen = [], {}
    growth: list[float] = []  # 화면 글자 수가 늘어난 시각들 (오디오 기준)
    timeline: list[tuple] = []  # (오디오 시각, 확정 지연). 긴 녹음에서 시간이 갈수록 늘어나는지 본다
    t0 = None
    sent = 0          # 보낸 바이트
    acked = 0         # 서버가 받았다고 한 샘플 수
    state = {"id": None, "final": None, "warnings": 0}
    seen_text = ""
    tr_seen: dict[float, int] = {}  # 줄 시작 시각 → 지금까지 본 번역 글자 수
    tr_lag: list[float] = []        # 번역이 새로 붙거나 늘어날 때마다 (지금 - 그 줄의 끝) = 말 끝 → 번역 표시
    any_seen: dict[float, int] = {}  # 줄 시작 → 초벌이든 확정이든 보인 번역 글자 수
    any_lag: list[float] = []        # 말 끝 → 번역(초벌 포함)이 처음 보이거나 늘어날 때
    draft_live: list[float] = []     # 정답 차례 시작 → 말하는 중 초벌 번역이 처음 보이기까지
    committed_seen: dict[int, float] = {}  # 정답 차례 → 마지막 6글자가 확정 줄에 처음 보인 때 - 차례 끝

    def audio_clock():  # 지금까지 흘러간 오디오 시각(초)
        return (time.perf_counter() - t0) * speed

    async def receiver(ws):
        nonlocal lines, acked, seen_text
        async for raw in ws:
            m = json.loads(raw)
            if m["type"] == "session":
                state["id"] = m["id"]; acked = m["received"]
            elif m["type"] == "ack":
                acked = m["received"]
            elif m["type"] == "warning":
                state["warnings"] += 1
            elif m["type"] == "update":
                now = audio_clock()
                lines[m["from"]:] = m["lines"]
                for l in m["lines"]:
                    n = len(l.get("tr") or "")
                    if n > tr_seen.get(l["start"], 0):
                        tr_lag.append(now - l["end"])
                        tr_seen[l["start"]] = n
                    k = max(n, len(l.get("tr_draft") or ""))
                    if k > any_seen.get(l["start"], 0):
                        any_lag.append(now - l["end"])
                        any_seen[l["start"]] = k
                if m.get("draft") and m["draft"] != state.get("last_draft"):
                    # 말하는 중 초벌 번역이 바뀔 때마다 원문과 같이 남긴다 (잘못 들은 조각이 번역돼 뜨는지 보려고)
                    state["last_draft"] = m["draft"]
                    state.setdefault("drafts", []).append({"t": round(now, 1), "lang": m.get("lang"), "draft": m["draft"],
                                                           "src": (m["open"]["text"] + " " + m["tentative"]).strip()})
                if m.get("draft"):
                    cur = next((t for t in reversed(turns) if t["start"] <= now), None)
                    if cur is not None and id(cur) not in state.setdefault("draft_turns", set()):
                        state["draft_turns"].add(id(cur))
                        draft_live.append(now - cur["start"])
                if m["committed_end"] > state.get("committed_end", 0):
                    state["committed_end"] = m["committed_end"]
                    commit_lag.append(now - m["committed_end"])
                    timeline.append((round(now, 2), round(now - m["committed_end"], 2)))
                visible = norm(" ".join(l["text"] for l in lines) + m["open"]["text"] + m["tentative"])
                if len(visible) > state.get("visible_len", 0):
                    growth.append(now)
                state["visible_len"] = max(state.get("visible_len", 0), len(visible))
                done_text = norm(" ".join(l["text"] for l in lines))
                for i, t in enumerate(turns):
                    if i not in committed_seen and t["end"] <= now + 1 and norm(t["text"])[-6:] in done_text:
                        committed_seen[i] = now - t["end"]
                # 정답 차례마다, 그 차례의 마지막 6글자가 화면(확정+임시)에 처음 나타난 시각
                for i, t in enumerate(turns):
                    if i not in first_seen and t["end"] <= now and norm(t["text"])[-6:] in visible:
                        first_seen[i] = now - t["end"]
            elif m["type"] == "final":
                state["final"] = m
                return

    # --- 1차 연결: 전송
    url = f"ws://{WEB}/ws/stream"
    q = "&".join(x for x in (f"spk_sim={spk_sim}" if spk_sim else "", f"num_speakers={speakers}" if speakers else "",
                             f"mode=translate&langs={translate}" if translate else "",
                             f"engine={engine}" if engine else "", "light=1" if light else "") if x)
    ws = await websockets.connect(url + (f"?{q}" if q else ""), max_size=None)
    rx = asyncio.create_task(receiver(ws))
    t0 = time.perf_counter()
    dropped = False
    while sent < len(pcm):
        target = int(audio_clock() * sr) * 2
        if disconnect_at and not dropped and audio_clock() >= disconnect_at:
            # 네트워크 끊김 흉내: 3초 동안 연결 없이 오디오만 쌓았다가 재연결해서 이어 보낸다
            dropped = True
            await ws.close(); rx.cancel()
            await asyncio.sleep(3 / speed)
            ws = await websockets.connect(f"{url}?resume={state['id']}", max_size=None)
            rx = asyncio.create_task(receiver(ws))
            while state["id"] is None or acked == 0:
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.2)
            sent = acked * 2  # 서버가 받은 지점부터 다시 보낸다
            continue
        while sent + FRAME <= min(target, len(pcm)) or (target >= len(pcm) and sent < len(pcm)):
            await ws.send(pcm[sent:sent + FRAME]); sent += FRAME
        await asyncio.sleep(0.1 / speed)

    stop_at = time.perf_counter()
    await ws.send(json.dumps({"type": "stop"}))
    await rx
    final_sec = time.perf_counter() - stop_at
    rec_id = state["id"]

    while True:
        meta = json.loads(urllib.request.urlopen(f"http://{WEB}/api/recordings/{rec_id}").read())
        if meta["status"] == "recorded" and not no_post:  # 녹음은 저장만 된다: "텍스트로 만들기"
            urllib.request.urlopen(urllib.request.Request(f"http://{WEB}/api/recordings/{rec_id}/transcribe", method="POST"))
        if meta["status"] in ("done", "error") or (no_post and meta["status"] == "recorded"):
            break
        await asyncio.sleep(0.3)
    done_sec = time.perf_counter() - stop_at

    live = state["final"]
    refined_path = DATA / "transcripts" / f"{rec_id}.json"
    refined = json.loads(refined_path.read_text(encoding="utf-8")) if refined_path.exists() else None
    q = lambda xs, p: round(float(np.percentile(xs, p)), 2) if xs else None
    # 정답 차례 시작마다 그 뒤 처음으로 화면 글자가 늘어난 시각까지 (차례가 1초보다 짧으면 뺀다)
    respond = [next((g for g in growth if g >= t["start"]), None) for t in turns if t["end"] - t["start"] >= 1.0]
    respond = [g - t["start"] for g, t in zip(respond, [t for t in turns if t["end"] - t["start"] >= 1.0]) if g is not None]
    report = {
        "file": wav.name, "speed": speed, "id": rec_id, "audio_sec": round(len(audio) / sr, 1),
        "disconnect_test": disconnect_at,
        "saved_audio_sec": round(sf.info(str(DATA / "recordings" / f"{rec_id}.wav")).duration, 2),
        "latency": {
            "확정_지연_중앙값": q(commit_lag, 50), "확정_지연_p90": q(commit_lag, 90),
            "처음_보이기까지_중앙값": q(list(first_seen.values()), 50),
            "처음_보이기까지_p90": q(list(first_seen.values()), 90),
            "보인_차례수": f"{len(first_seen)}/{len(turns)}",
            "말시작_화면변화_중앙값": q(respond, 50), "말시작_화면변화_p90": q(respond, 90),
            "말끝_확정_중앙값": q(list(committed_seen.values()), 50), "말끝_확정_p90": q(list(committed_seen.values()), 90),
            "확정_보인_차례수": f"{len(committed_seen)}/{len(turns)}",
        },
        "종료후_실시간결과_sec": round(final_sec, 2), "종료후_정밀결과_sec": round(done_sec, 2),
        "live": {"cer": round(cer(" ".join(l["text"] for l in live["lines"])), 4),
                 "speaker_acc": round(speaker_acc(live["lines"]), 4),
                 "speakers": len({l["speaker"] for l in live["lines"]})},
        "refined": {"status": meta["status"], "cer": round(cer(refined["text"]), 4),
                    "speaker_acc": round(speaker_acc(refined["lines"]), 4), "speakers": refined["speakers"]}
        if refined else {"status": meta["status"], "skipped": True},
        "stt_engine": meta.get("stt_engine"),
        "live_stats": meta.get("live_stats"), "warnings": state["warnings"], "commit_timeline": timeline,
    }
    if translate:
        tr_file = DATA / "translations" / f"{rec_id}.json"
        report["translate"] = {
            "말끝_번역표시_중앙값": q(tr_lag, 50), "말끝_번역표시_p90": q(tr_lag, 90), "번역_표시_횟수": len(tr_lag),
            "말끝_초벌포함_중앙값": q(any_lag, 50), "말끝_초벌포함_p90": q(any_lag, 90),
            "말시작_초벌_중앙값": q(draft_live, 50), "말시작_초벌_p90": q(draft_live, 90), "초벌_보인_차례": len(draft_live),
            "초벌_목록": state.get("drafts", []),
            "번역빠진_줄": sum(1 for l in live["lines"] if l["text"].strip() and not (l.get("tr") or "").strip()),
            **lang_report(live["lines"]),
            "server": meta.get("translation"),
            "lines": [{k: l.get(k) for k in ("speaker", "start", "lang", "text", "tr")} for l in live["lines"]],
        }
        if tr_file.exists():
            utts = json.loads(tr_file.read_text(encoding="utf-8")).get("utterances") or []
            report["translate"]["utterances"] = utts
            report["translate"].update(cut_report(utts))
            dl = [u["draft_lag"] for u in utts if u.get("draft_lag") is not None]
            # 말 끝 → 확정된 발화의 초벌 번역(CPU)이 붙기까지 (서버 기준, 오디오 초)
            report["translate"]["말끝_초벌_중앙값"], report["translate"]["말끝_초벌_p90"] = q(dl, 50), q(dl, 90)
            # 발화별 (서버 기준, 오디오 초): 첫 번역(gemma·클라우드, Apple 글로 먼저 한 것 포함) / 확정 번역(다시 번역했으면 그것) /
            # 첫 표시(초벌 포함, 둘 중 빠른 것)
            tu = [u for u in utts if u.get("tr_lag") is not None and (u.get("text") or "").strip()]
            fl = [u.get("tr_first_lag", u["tr_lag"]) for u in tu]
            sl = [min(x for x in (u.get("draft_lag"), u.get("tr_first_lag", u["tr_lag"])) if x is not None) for u in tu]
            report["translate"].update({
                "발화_말끝_첫번역_중앙값": q(fl, 50), "발화_말끝_첫번역_p90": q(fl, 90),
                "발화_말끝_확정번역_중앙값": q([u["tr_lag"] for u in tu], 50), "발화_말끝_확정번역_p90": q([u["tr_lag"] for u in tu], 90),
                "발화_말끝_첫표시_중앙값": q(sl, 50), "발화_말끝_첫표시_p90": q(sl, 90),
                "발화_수": len(tu), "먼저번역": sum(1 for u in tu if u.get("early_src")), "다시번역": sum(1 for u in tu if u.get("retr")),
            })
    print(json.dumps(report, ensure_ascii=False, indent=1))
    if out_path:
        Path(out_path).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")


asyncio.run(main())
