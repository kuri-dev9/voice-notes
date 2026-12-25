"""public/의 화면을 Windows에 맞춰 data/cache/public/에 만든다 (서버를 켤 때마다). 원본은 바꾸지 않는다.

"이 맥"은 "이 PC"로 바꾸고, 맥에만 있는 것(Apple 받아쓰기·번역, vn.sh)을 말하는 곳은 아래 표대로 바꾼다.
화면을 고쳐 표의 글이 없어지면 bench/scripts/win_check.py가 알려 준다.
"""
import shutil
from pathlib import Path

from server.words import windows

TRAY = "작업 표시줄 오른쪽 아래 Voice Notes 아이콘"
ONLY = "`${HERE} · Whisper만 써요. 안 돼도 애플로 넘어가지 않아요`"
CHANGES = {
    "settings.js": [
        ("터미널의 voice-notes 폴더에서 <code>./vn.sh start</code> 를 한 번 실행해 주세요.", f"{TRAY}에서 [끄기] 다음 [켜기]를 눌러 주세요."),
        ("켜려면 터미널의 voice-notes 폴더에서 <code>./vn.sh start</code>", f"켜려면 {TRAY}에서 [휴대폰에서 접속]을 눌러 주세요."),
        ("<code>./vn.sh restart --local</code> 로 다시 시작해요", f"{TRAY}에서 [끄기] 다음 [켜기]를 눌러 다시 시작해요"),
        # Apple이 없으니 고를 것도 없다
        (ONLY + ', `<button class="btn pk-stt" data-kind="${kind}" data-to="apple" aria-label="${t}: 애플을 1순위로">애플을 1순위로</button>`)', "HERE)"),
        ("Whisper만 쓰고, 안 돼도 애플로 넘어가지 않아요.", "받아쓰기는 Whisper로만 해요."),
        ("실시간 번역에서 말이 끝난 뒤 크게 보이는 번역이에요. 안 되면 애플 번역이 남아요.", "실시간 번역에서 말이 끝난 뒤 보이는 번역이에요."),
        ("`안 되면 애플 번역이 남아요. ${go}`", "go"),
        ("(!r.whisper || /whisper-large-v3-turbo$/.test(r.whisper) ? \"Whisper large-v3-turbo\" : r.whisper.split(\"/\").pop())", "(r.whisper ? `Whisper ${r.whisper}` : \"Whisper\")"),
        ('only ? "이 맥 (GPU)" : "이 맥"', '"이 맥"'),
        ('["정확하게 다시 만들기", wh, "이 맥 (GPU)"', '["정확하게 다시 만들기", wh, "이 맥"'),
        ("이 맥 (Ollama, GPU)", "이 맥 (Ollama)"),
        ('".env의 WORKER_DRAFT_MT로 정해요."', '"Windows에서는 쓰지 않아요."'),
        ('".env의 WORKER_DRAFT_MT로 정해요"]', '"Windows에서는 쓰지 않아요"]'),
    ],
    "app.js": [
        ("켜려면 터미널의 voice-notes 폴더에서 <code>./vn.sh start</code>", f"켜려면 {TRAY}에서 [끄기] 다음 [켜기]를 눌러 주세요."),
    ],
    "index.html": [
        ("Apple 받아쓰기만으로 바로 번역하고, Whisper 다시 받아쓰기와 말하는 중 흐린 초벌 번역을 꺼서", "Whisper 다시 받아쓰기를 꺼서"),
    ],
}


def convert(name: str, text: str) -> tuple[str, list[str]]:
    """(바꾼 글, 원본에 없어 바꾸지 못한 것)"""
    missing = []
    for old, new in CHANGES.get(name, []):
        if old not in text:
            missing.append(old)
        text = text.replace(old, new)
    return windows(text), missing


def build(src: Path, dst: Path) -> list[str]:
    dst.mkdir(parents=True, exist_ok=True)
    every, names = [], set()
    for f in src.iterdir():
        if not f.is_file():
            continue
        names.add(f.name)
        if f.suffix in (".js", ".html"):
            text, missing = convert(f.name, f.read_text(encoding="utf-8"))
            every += missing
            (dst / f.name).write_text(text, encoding="utf-8", newline="\n")
        else:
            shutil.copyfile(f, dst / f.name)
    for f in dst.iterdir():
        if f.is_file() and f.name not in names:
            f.unlink()
    return every
