"""실제 모델을 부르는 시험을 막는다. 이 파일을 import한 시험은 BENCH_ALLOW_MODELS=1이 없으면 바로 끝난다.

Ollama(gemma4)·Whisper·화자 모델(CAM++)·Apple 받아쓰기를 부르거나 워커를 띄우는 시험은 노트북을 몇 분씩 뜨겁게 하므로,
사용자가 허락했을 때만 `BENCH_ALLOW_MODELS=1 python3 <시험>`처럼 돌린다. 가짜 모델로 하는 시험에는 넣지 않는다.
"""
import os
import sys

if os.environ.get("BENCH_ALLOW_MODELS") != "1":
    sys.exit(f"{os.path.basename(sys.argv[0] or 'bench')}: 실제 모델(Ollama·Whisper·CAM++·Apple 받아쓰기)을 부르는 시험이라 돌리지 않았어요. "
             "사용자가 허락했을 때만 BENCH_ALLOW_MODELS=1 을 붙여 실행하세요.")
