"""요약을 밖으로 보낸다. 사용자가 화면에서 글을 보고 [보내기]를 눌렀을 때만 부른다.

받는 곳은 서버의 .env에서만 정한다 (화면이나 요청으로 바꿀 수 없다):
  PUBLISH_URL    JSON을 POST로 받을 주소. 비우면 게시하지 않는다
  PUBLISH_TOKEN  있으면 "Authorization: Bearer …"로 보낸다
  PUBLISH_NAME   화면에 보일 받는 곳 이름. 비우면 주소의 호스트 이름
오류에는 주소·인증 값·상대가 보낸 글을 넣지 않는다 (requests의 예외 글에는 주소와 헤더 값이 들어 있다).
캘린더나 Slack처럼 모양이 다른 곳은 send()와 같은 모양의 함수를 더해 TARGET으로 고르게 하면 된다.
"""
import os
from urllib.parse import urlsplit

import requests
from urllib3.exceptions import NewConnectionError

URL = os.environ.get("PUBLISH_URL", "").strip()
TOKEN = os.environ.get("PUBLISH_TOKEN", "").strip()
NAME = os.environ.get("PUBLISH_NAME", "").strip()
TIMEOUT = float(os.environ.get("PUBLISH_TIMEOUT_SEC") or 15)


class PublishError(RuntimeError):
    """unknown: 보냈는데 답을 못 받아, 상대가 받았는지 알 수 없다"""
    def __init__(self, msg: str, unknown: bool = False):
        super().__init__(msg)
        self.unknown = unknown


def target() -> str | None:
    """받는 곳 이름. 정하지 않았거나 주소가 잘못됐으면 None"""
    try:
        u = urlsplit(URL)
        return (NAME or u.hostname) if u.scheme in ("http", "https") and u.hostname else None
    except ValueError:
        return None


def send(payload: dict) -> None:
    """JSON 하나를 한 번만 POST한다. 다시 보내지 않고, 다른 주소로 넘기는 답(3xx)도 따라가지 않는다"""
    unknown = PublishError("보냈지만 답을 받지 못했어요. 보내졌는지 받는 곳에서 확인해 주세요.", unknown=True)
    try:
        with requests.Session() as s:
            s.trust_env = False  # 프록시·netrc 설정이 끼어들지 않게
            with s.post(URL, json=payload, headers={"Authorization": f"Bearer {TOKEN}"} if TOKEN else {}, timeout=(5, TIMEOUT),
                        allow_redirects=False, stream=True) as r:  # 답의 글은 읽지 않는다
                code = r.status_code
    except requests.exceptions.SSLError:
        raise PublishError("받는 곳의 인증서를 확인하지 못해 보내지 않았어요.") from None
    except requests.ConnectTimeout:
        raise PublishError("받는 곳에 연결하지 못했어요 (시간 초과). 보내지 않았어요.") from None
    except requests.Timeout:
        raise unknown from None
    except requests.ConnectionError as e:
        if isinstance(getattr(e.args[0] if e.args else None, "reason", None), NewConnectionError):
            raise PublishError("받는 곳에 연결하지 못했어요. 보내지 않았어요.") from None
        raise unknown from None  # 보내는 도중이나 보낸 뒤에 끊겼다
    except (requests.RequestException, ValueError):
        raise PublishError("게시 설정(.env의 PUBLISH_URL, PUBLISH_TOKEN)이 잘못돼 보내지 못했어요.") from None
    if code in (502, 504):  # 중간 서버가 답을 못 받았다
        raise unknown
    if not 200 <= code < 300:
        why = {401: "인증 값을 확인해 주세요", 403: "권한이 없어요", 404: "주소를 확인해 주세요", 413: "글이 너무 길어요"}.get(code)
        raise PublishError(f"받는 곳이 받지 않았어요 (응답 {code}{', ' + why if why else ''}).")
