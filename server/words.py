"""맥에서 쓰려고 적은 화면 글을 Windows에 맞춘다. 맥(컨테이너)에서는 아무것도 바꾸지 않는다. VN_OS는 windows/run.py가 정한다."""
import os
import re

WINDOWS = os.environ.get("VN_OS") == "windows"
# "맥"·"노트북"은 받침이 있고 "PC"(피시)는 없어 뒤의 조사도 바꾼다. "문맥", "맥락" 같은 낱말은 그대로 둔다
_JOSA = {"이에요": "예요", "이라": "라", "이": "가", "은": "는", "을": "를", "과": "와", "으로": "로"}
_HERE = re.compile(r"(?:(?<![가-힣])(?:맥(?![락주북])|노트북)|(?<=이 )Mac\b)(이에요|이라|이|은|을|과|으로)?")


def windows(text: str) -> str:
    return _HERE.sub(lambda m: "PC" + _JOSA.get(m[1] or "", ""), text)


def here(text: str) -> str:
    return windows(text) if WINDOWS else text
