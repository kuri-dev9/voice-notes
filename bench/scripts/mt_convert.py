"""CPU 번역 후보 모델을 받아 CTranslate2(int8)로 바꿔 data/worker/models/mt/<이름>에 둔다.
내려받은 원본은 data/worker/models/hf_cache에 두고, 바꾼 뒤 지워도 된다 (토크나이저 파일은 바꾼 폴더에 같이 복사한다).
사용법: python mt_convert.py [이름...]   (없으면 전부, 이미 바꾼 것은 건너뜀)
"""
import model_guard  # noqa: F401  실제 모델은 BENCH_ALLOW_MODELS=1일 때만 (사용자 허락 뒤)
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "data" / "worker" / "models"
os.environ.setdefault("HF_HOME", str(ROOT / "hf_cache"))  # 전역 캐시(~/.cache)에 받지 않는다

import ctranslate2  # noqa: E402
from huggingface_hub import snapshot_download  # noqa: E402

MODELS = {
    "nllb-600m": "facebook/nllb-200-distilled-600M",
    "nllb-1.3b": "facebook/nllb-200-distilled-1.3B",
    "opus-ko-en": "Helsinki-NLP/opus-mt-ko-en",
    "opus-en-ko": "Helsinki-NLP/opus-mt-tc-big-en-ko",
    "m2m-418m": "facebook/m2m100_418M",
    "m2m-1.2b": "facebook/m2m100_1.2B",
}

for name in sys.argv[1:] or MODELS:
    out = ROOT / "mt" / name
    if (out / "model.bin").exists():
        print(name, "있음", flush=True)
        continue
    repo = MODELS[name]
    src = snapshot_download(repo, allow_patterns=["*.json", "*.model", "*.txt", "*.spm", "*.bin", "*.safetensors", "*.vocab"])
    ctranslate2.converters.TransformersConverter(src).convert(str(out), quantization="int8", force=True)
    for f in Path(src).iterdir():  # 토크나이저를 바꾼 폴더에서 바로 읽게
        if f.suffix in (".json", ".model", ".spm", ".txt", ".vocab") and not (out / f.name).exists():
            shutil.copy(f, out / f.name)
    print(name, "완료", sum(p.stat().st_size for p in out.iterdir()) // 2**20, "MB", flush=True)
print("DONE", flush=True)
