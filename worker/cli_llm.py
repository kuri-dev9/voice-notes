"""이 맥에 깔린 claude·codex 명령으로 글만 받아 온다 (요약에 사용자가 직접 골랐을 때만).

- 로그인은 각 프로그램이 이미 가진 것을 쓴다. 키나 로그인 정보, 설정 파일은 읽지 않고, 상태는 공식 명령(auth status, login status)으로만 본다.
- 회의 글은 믿을 수 없는 입력이다. 셸을 거치지 않고 표준 입력으로 넘기고, 빈 임시 폴더에서, 도구·MCP·훅·프로젝트 설정을 끈 채 돌린다.
  claude: --tools "" 로 도구가 하나도 없다. codex: 켜져 있는 기능을 모두 끄고 읽기 전용으로 돌린다. 도구 이름(apply_patch 등)은 목록에
  남지만 부르면 모두 거절된다. 그래도 글이 아닌 것이 결과에 있으면 버린다.
- 대화 기록을 남기지 않는다 (--no-session-persistence, --ephemeral).
"""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

router = APIRouter()
NAMES = {"claude": "Claude", "codex": "Codex"}
LOGIN = {"claude": "claude auth login", "codex": "codex login"}
MAX_SEC = 600
WIN = sys.platform == "win32"
PATHS = ["/opt/homebrew/bin", "/usr/local/bin", str(Path.home() / ".local/bin"), "/usr/bin", "/bin"]
# 워커의 환경 변수 가운데 이것만 넘긴다 (.env의 키나 토큰이 섞여 들어가지 않게)
KEEP_ENV = ("HOME", "USER", "LOGNAME", "TMPDIR", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "SSL_CERT_FILE")
RUNNING: dict[str, subprocess.Popen] = {}
STOPPED: dict[str, float] = {}   # 중지한 작업. 시작하기 직전에 중지를 눌러도 돌지 않게 잠시 기억한다
if WIN:
    PATHS = [str(Path.home() / ".local/bin")]
    KEEP_ENV += ("USERPROFILE", "USERNAME", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "SYSTEMROOT", "SYSTEMDRIVE",
                 "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "CLAUDE_CODE_GIT_BASH_PATH")
_lock = threading.Lock()
_slots = threading.Semaphore(2)


def _path() -> str:
    return os.pathsep.join(dict.fromkeys([*PATHS, *os.environ.get("PATH", "").split(os.pathsep)]))


def _env() -> dict:
    return {**{k: os.environ[k] for k in KEEP_ENV if k in os.environ}, "PATH": _path(), "LANG": "ko_KR.UTF-8",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}


def _find(name: str) -> str | None:
    # Windows의 .cmd는 부르지 않는다: cmd.exe를 거치면 넘기는 글이 명령으로 읽힐 수 있다
    return shutil.which(name + ".exe" if WIN else name, path=_path())


def _ask_cli(args: list[str], timeout: float = 20) -> tuple[int, str]:
    """회의 글이 들어가지 않는 확인 명령 (버전, 로그인 여부, 모델 목록)"""
    with tempfile.TemporaryDirectory(prefix="vn-cli-") as d:
        try:
            r = subprocess.run(args, cwd=d, env=_env(), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
            return r.returncode, r.stdout + ("\n" + r.stderr if r.returncode or not r.stdout.strip() else "")
        except (OSError, subprocess.TimeoutExpired) as e:
            return -1, type(e).__name__


def _clean(text: str) -> str:
    """오류 글에 메일 주소나 키가 섞여 있으면 가린다"""
    text = re.sub(r"[\w.+-]+@[\w.-]+", "(메일)", text or "")
    text = re.sub(r"\b(sk|sess|key|org|user)[-_][\w-]{6,}|\beyJ[\w.-]+", "(가림)", text)
    return " ".join(text.split())[:300]


_cache: dict[str, tuple[float, object]] = {}


def _cached(key: str, sec: float, make):
    at, val = _cache.get(key, (0, None))
    if time.time() - at > sec:
        val = make()
        _cache[key] = (time.time(), val)
    return val


def status(name: str) -> dict:
    exe = _find(name)
    out = {"name": NAMES[name], "installed": bool(exe), "logged_in": False, "login_cmd": LOGIN[name]}
    if not exe:
        return out
    m = re.search(r"\d+\.\d+\.\d+", _ask_cli([exe, "--version"])[1])
    out["version"] = m[0] if m else ""
    if name == "claude":
        try:
            d = json.loads(_ask_cli([exe, "auth", "status"])[1])
            out["logged_in"], out["method"] = bool(d.get("loggedIn")), str(d.get("authMethod") or "")[:40]
        except ValueError:
            pass
    else:
        rc, text = _ask_cli([exe, "login", "status"])
        out["logged_in"] = rc == 0 and "logged in" in text.lower() and "not logged in" not in text.lower()
        out["method"] = "ChatGPT" if "ChatGPT" in text else "API key" if "API key" in text else ""
    return out


def models(name: str) -> list[str]:
    """공식 도움말·모델 목록에 나온 이름만. 빈 이름(각 프로그램의 기본 모델)은 화면이 따로 보여 준다"""
    exe = _find(name)
    if not exe:
        return []
    if name == "claude":
        m = re.search(r"--model <model>(.*?)\n\s+-\w?", _ask_cli([exe, "--help"])[1], re.S)
        return re.findall(r"'([a-z]+)'", m[1]) if m else []
    try:
        d = json.loads(_ask_cli([exe, "debug", "models"])[1])
        return [x["slug"] for x in d.get("models", []) if x.get("visibility") == "list"]
    except (ValueError, KeyError, TypeError, AttributeError):
        return []


def _codex_off(exe: str) -> list[str]:
    """켜져 있는 codex 기능을 모두 끈다. 이름을 적어 두지 않고 목록에서 읽어, 프로그램이 새로워져 기능이 늘어도 꺼진다"""
    rc, text = _ask_cli([exe, "features", "list"])
    on = [m[1] for ln in text.splitlines() if (m := re.match(r"(\w+)\s{2,}(.+?)\s+true\s*$", ln)) and not m[2].startswith("removed")]
    if rc or "shell_tool" not in on:
        raise RuntimeError("codex의 도구를 끌 수 있는지 확인하지 못해 보내지 않았어요")
    return [x for f in on for x in ("--disable", f)]


def _command(name: str, exe: str, model: str, system: str, top: Path) -> list[str]:
    if name == "claude":
        return [exe, "-p", "--output-format", "json", "--tools", "", "--safe-mode", "--restricted", "--setting-sources", "",
                "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--disable-slash-commands", "--no-chrome",
                "--no-session-persistence", "--permission-prompts", "none", "--system-prompt", system, *(["--model", model] if model else [])]
    (top / "system.md").write_text(system, encoding="utf-8")  # 회의 글이 아니라 우리가 쓴 안내문
    conf = ["web_search=disabled", "project_doc_max_bytes=0", "analytics.enabled=false", "check_for_update_on_startup=false",
            "skills.include_instructions=false", "include_environment_context=false", "include_permissions_instructions=false",
            f"model_instructions_file={json.dumps(str(top / 'system.md'))}"]
    return [exe, "exec", "--json", "--ephemeral", "--ignore-user-config", "--ignore-rules", "--strict-config", "--skip-git-repo-check",
            "-s", "read-only", "--color", "never", *_cached("codex_off", 600, lambda: _codex_off(exe)),
            *[x for c in conf for x in ("-c", c)], *(["-m", model] if model else []), "-"]


def _read(name: str, out: str, err: str, rc: int) -> dict:
    if name == "claude":
        try:
            d = json.loads(out)
        except ValueError:
            raise RuntimeError(_clean(err or out) or f"끝난 값 {rc}")
        if d.get("is_error") or d.get("subtype") != "success":
            raise RuntimeError(_clean(str(d.get("result") or d.get("errors") or d.get("subtype"))))
        if d.get("num_turns", 1) != 1 or d.get("permission_denials"):
            raise RuntimeError("글이 아닌 일을 하려고 해서 결과를 버렸어요")
        return {"text": d.get("result") or "", "model": next(iter(d.get("modelUsage") or {}), "")}
    text, fail = "", ""
    for ln in out.splitlines():
        try:
            e = json.loads(ln)
        except ValueError:
            continue
        item = e.get("item") or {}
        if e.get("type") in ("error", "turn.failed"):
            fail = str(e.get("message") or (e.get("error") or {}).get("message") or "")
        elif item.get("type") == "agent_message":
            text = item.get("text") or ""
        elif item and item.get("type") not in ("reasoning", "error"):  # error: "도구가 꺼져 있다" 같은 알림
            raise RuntimeError("글이 아닌 일을 하려고 해서 결과를 버렸어요")
    if rc or (fail and not text):
        raise RuntimeError(_clean(fail or err) or f"끝난 값 {rc}")
    return {"text": text, "model": ""}


def _kill(p: subprocess.Popen) -> None:
    if WIN:
        import psutil
        try:
            top = psutil.Process(p.pid)
            for x in [*top.children(recursive=True), top]:
                x.kill()
        except psutil.Error:
            pass
        p.wait(5)
        return
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(p.pid, sig)
            p.wait(3)
            return
        except subprocess.TimeoutExpired:
            continue
        except (ProcessLookupError, PermissionError):
            return


class RunRequest(BaseModel):
    provider: str
    prompt: str = Field(max_length=200_000)
    system: str = Field(max_length=4000)
    model: str = Field("", max_length=60)
    job: str = Field(max_length=80)
    timeout: int = Field(300, ge=5, le=MAX_SEC)


def _guard(request: Request) -> None:
    """이 맥의 웹 서버가 부를 때만. 브라우저로 연 다른 사이트가 이 맥의 로그인을 쓰지 못하게 주소와 머리글을 함께 본다"""
    host = re.sub(r":\d+$", "", request.headers.get("host", "")).lower()
    if request.headers.get("x-voice-notes") != "1" or host not in ("127.0.0.1", "localhost", "host.docker.internal"):
        raise HTTPException(403, "허용하지 않은 요청이에요")


def _fail(code: str, message: str) -> HTTPException:
    return HTTPException(502, {"code": code, "message": message})


@router.get("/cli/status")
def cli_status(request: Request, fresh: bool = False):
    _guard(request)
    if fresh:
        _cache.clear()
    return {n: {**_cached("st:" + n, 20, lambda: status(n)), "models": _cached("md:" + n, 600, lambda: models(n))} for n in NAMES}


@router.post("/cli/run")
def cli_run(req: RunRequest, request: Request):
    _guard(request)
    if req.provider not in NAMES:
        raise HTTPException(400, "모르는 프로그램이에요")
    if req.model and req.model not in _cached("md:" + req.provider, 600, lambda: models(req.provider)):
        raise HTTPException(400, "모르는 모델이에요")
    name, exe = NAMES[req.provider], _find(req.provider)
    if not exe:
        raise _fail("missing", f"이 맥에 {name} 프로그램이 없어요")
    t0 = time.perf_counter()
    with _slots, tempfile.TemporaryDirectory(prefix="vn-cli-") as d:
        (cwd := Path(d) / "empty").mkdir()
        p = None
        try:
            args = _command(req.provider, exe, req.model, req.system, Path(d))
            with _lock:
                if req.job in STOPPED:
                    raise _fail("stopped", "멈췄어요")
                p = RUNNING[req.job] = subprocess.Popen(args, cwd=cwd, env=_env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                                        stderr=subprocess.PIPE, text=True, encoding="utf-8", start_new_session=True)
            out, err = p.communicate(req.prompt, timeout=req.timeout)
            if req.job in STOPPED:
                raise _fail("stopped", "멈췄어요")
            got = _read(req.provider, out, err, p.returncode)
        except subprocess.TimeoutExpired:
            raise _fail("timeout", f"{name}가 {req.timeout // 60 or 1}분 안에 답하지 않아 멈췄어요")
        except (RuntimeError, OSError) as e:
            if req.job in STOPPED:
                raise _fail("stopped", "멈췄어요")
            if not _cached("st:" + req.provider, 0, lambda: status(req.provider))["logged_in"]:
                raise _fail("login", f"{name} 로그인이 풀렸어요. 터미널에서 {LOGIN[req.provider]} 를 실행해 주세요")
            raise _fail("failed", f"{name}가 답하지 못했어요: {e}")
        finally:
            if p:
                _kill(p)
                with _lock:
                    RUNNING.pop(req.job, None)
    if not got["text"].strip():
        raise _fail("empty", f"{name}가 빈 답을 줬어요")
    return {**got, "sec": round(time.perf_counter() - t0, 1)}


@router.post("/cli/stop/{job}")
def cli_stop(job: str, request: Request):
    _guard(request)
    now = time.time()
    with _lock:
        for k in [k for k, at in STOPPED.items() if now - at > 900]:
            STOPPED.pop(k)
        STOPPED[job] = now
        p = RUNNING.get(job)
    if p:
        _kill(p)
    return {"ok": True, "running": bool(p)}


@router.get("/host")
def host_info():
    """이 맥의 메모리 크기 (컨테이너에서는 알 수 없다). 새 Ollama 모델이 무거운지 알려 주는 데 쓴다"""
    if WIN:
        import psutil
        return {"mem": psutil.virtual_memory().total}
    return {"mem": os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")}


def stop_all() -> None:
    for p in list(RUNNING.values()):
        _kill(p)
