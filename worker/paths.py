"""C++로 된 라이브러리(sherpa-onnx, ctranslate2)에 넘길 파일 경로."""
import os
import sys


def native(path) -> str:
    """Windows에서는 이런 라이브러리가 한글이 든 경로를 열지 못할 수 있다. 워커는 voice-notes 폴더에서 돌므로 거기서부터의 경로(영문뿐)로 준다"""
    if sys.platform == "win32":
        try:
            return os.path.relpath(path)
        except ValueError:  # 다른 드라이브
            pass
    return str(path)
