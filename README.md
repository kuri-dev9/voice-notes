# voice-notes

대화를 녹음하면 텍스트로 변환하고(화자 구분 포함), 요약까지 자동으로 해주는 개인용 웹 앱.
PC와 폰 브라우저 양쪽에서 쓸 수 있도록 반응형으로 만들어졌고, Docker Compose로 관리합니다.

## 기능

- 브라우저 마이크로 녹음 → 멈추면 자동으로 텍스트 변환 → 요약
- **실시간 미리보기**: 녹음 중에도 4초마다 빠른 모델(small)로 대략적인 텍스트를 화면에 보여줍니다
  (참고용, 화자 구분 없음). 녹음을 멈추면 전체를 정확한 모델(medium)로 한 번에 다시 처리한
  최종본(화자 분리 포함)으로 완전히 교체됩니다 — **실제 저장/요약에 쓰이는 결과는 항상 이 최종본**입니다.
- **화자 분리**: 최종본에는 "화자 1 / 화자 2"처럼 누가 말했는지 구분해서 표시합니다
  (Hugging Face 토큰 설정 시에만 동작, 없으면 화자 구분 없이 전사만 됩니다).
- **요약**: Anthropic API 키가 설정되어 있으면 핵심 요약/결정 사항/액션 아이템 형태로 자동 요약합니다.
- **반응형 UI**: 좁은 화면(폰)은 카드형 레이아웃, 넓은 화면(PC)은 사이드바 + 2단 레이아웃.
- **재시도**: 처리 중 실패하거나(컨테이너 재시작 등) 끊긴 작업은 자동으로 몇 번 재시도하고,
  그래도 실패하면 "다시 시도" 버튼으로 수동 재처리할 수 있습니다.
- `vn.sh` 스크립트로 Docker Compose 기동 + Cloudflare 임시 터널(HTTPS, 폰 접속용)까지 한 번에 관리.

## 아키텍처

```
브라우저 (녹음, MediaRecorder API)
   │  오디오 업로드
   ▼
FastAPI 서버 (server/app.py)
   ├─ faster-whisper (medium)   ── 최종 전사
   ├─ faster-whisper (small)    ── 실시간 미리보기
   ├─ pyannote.audio            ── 화자 분리 (선택)
   └─ Anthropic API             ── 요약 (선택)
   │
   ▼
./data (볼륨) - 녹음 파일 / 전사 / 요약 / meta.json
```

전부 CPU로 동작합니다 (mlx 등 GPU 전용 라이브러리 사용 안 함 — Docker 컨테이너에서
Apple Silicon GPU에 접근할 수 없기 때문). 최종 전사는 오디오 길이와 거의 1:1 속도,
미리보기는 그보다 훨씬 빠릅니다.

## 요구 사항

- Docker Desktop (또는 Docker Engine + Compose)
- `cloudflared` (폰 접속용 HTTPS 터널에 필요. `brew install cloudflared`)
- (선택) Hugging Face 계정 — 화자 분리를 쓰려면 필요
- (선택) Anthropic API 키 — 요약을 쓰려면 필요

## 설치 / 시작하기

```bash
git clone https://github.com/kuri-dev9/voice-notes.git
cd voice-notes
cp .env.example .env
```

`.env`를 열어서 필요한 값을 채웁니다 (자세한 설명은 아래 "환경 변수" 참고).
요약/화자 분리 없이 전사만 쓰고 싶다면 `ANTHROPIC_API_KEY`, `HF_TOKEN`은 비워둬도 됩니다.

```bash
./vn.sh up
```

- 이미지를 빌드하고 컨테이너를 띄운 뒤, cloudflared로 HTTPS 임시 주소를 만들어 출력합니다.
- 최초 실행 시 Whisper 모델(medium + small)을 Hugging Face Hub에서 내려받습니다
  (medium 기준 약 1.5GB). 이후엔 `./data/hf-cache`에 캐시되어 재기동해도 다시 받지 않습니다.
- 출력된 `https://xxxx.trycloudflare.com` 주소를 폰/PC 브라우저로 열면 됩니다.
  (로컬 PC에서만 쓴다면 `http://localhost:8095`도 가능하지만, **폰에서는 반드시 HTTPS 주소로
  접속해야 마이크 권한이 동작합니다** — 브라우저가 비보안 origin에서 마이크 접근을 막기 때문.)

## 화자 분리 설정 (선택)

1. Hugging Face 계정으로 로그인한 상태에서 아래 두 페이지에서 "Agree and access repository" 클릭
   - https://huggingface.co/pyannote/speaker-diarization-3.1
   - https://huggingface.co/pyannote/segmentation-3.0
2. https://huggingface.co/settings/tokens 에서 Read 권한 토큰 발급
3. `.env`의 `HF_TOKEN`에 붙여넣고 `./vn.sh restart`

토큰이 없으면 화자 분리 없이 전사만 됩니다 (에러 없이 자동으로 건너뜀).

## 환경 변수 (`.env`)

| 변수 | 설명 | 기본값 |
|---|---|---|
| `VOICE_NOTES_PORT` | 호스트에서 쓸 포트 | `8095` |
| `FASTER_WHISPER_MODEL` | 최종 전사용 모델 (tiny/base/small/medium/large-v3) | `medium` |
| `FASTER_WHISPER_PREVIEW_MODEL` | 실시간 미리보기용 모델 | `small` |
| `ANTHROPIC_API_KEY` | 요약에 쓸 Anthropic API 키 (비우면 요약 생략) | (없음) |
| `ANTHROPIC_MODEL` | 요약에 쓸 모델명 | `claude-sonnet-5` |
| `HF_TOKEN` | 화자 분리용 Hugging Face 토큰 (비우면 화자 분리 생략) | (없음) |

## `vn.sh` 명령어

```
./vn.sh up        이미지 빌드 → 컨테이너 기동 → cloudflared 터널 시작 (전체 스택)
./vn.sh down      터널 종료 + 컨테이너 정지 (데이터 볼륨은 유지)
./vn.sh restart   .env 등 설정 변경 반영 후 재기동
./vn.sh rebuild   소스(server/, Dockerfile, requirements.txt) 변경 반영 후 재빌드 + 재기동
./vn.sh status    컨테이너 + 터널 상태
./vn.sh logs      로그 팔로우
./vn.sh health    /health 확인 (로컬)
./vn.sh url       현재 터널 HTTPS 주소 출력
```

`public/` 폴더(프론트엔드 HTML/JS)는 볼륨 마운트되어 있어서, 수정 후 `restart`/`rebuild` 없이
새로고침만 해도 바로 반영됩니다. `server/`나 `requirements.txt`를 바꾼 경우에는 `./vn.sh rebuild`가 필요합니다.

## 알아두면 좋은 것들

- **마이크 에코 캔슬링**: 스피커로 재생 중인 소리(라디오 등)까지 녹음해야 하는 용도라서,
  브라우저의 에코 캔슬링/잡음 억제를 꺼둔 상태로 마이크를 엽니다 (`public/index.html`의
  `getUserMedia` 호출 참고). 기본값(켜짐)이었다면 "내 스피커에서 나는 소리"로 인식해 지워버립니다.
- **무료 Cloudflare 터널**: `vn.sh up`을 할 때마다 주소가 바뀝니다. 고정 주소가 필요하면
  Cloudflare 계정에 터널을 등록하는 방식으로 바꿔야 합니다 (현재는 미지원).
- **처리 중 컨테이너가 재시작되면**: 진행 중이던 작업은 끊기지만, 다음 기동 시 자동으로
  "실패" 상태로 전환되어 "다시 시도" 버튼이 뜹니다 (서버 쪽 원본 음성 파일은 보존됨).
- **모델 속도 (M-시리즈 CPU 기준 실측)**: medium은 오디오 길이와 거의 1:1 속도(실시간),
  small은 그보다 약 3~4배 빠릅니다. 둘 다 고정 오버헤드(ffmpeg 변환 등)가 있어서, 아주 짧은
  구간으로 쪼개도 비례해서 빨라지지는 않습니다.
- `record_and_transcribe.py` — Docker 이전에 만든 macOS 전용(MLX, Apple Silicon GPU) 터미널
  스크립트입니다. 웹 버전과 별개로 남겨둔 것으로, 쓰려면 `python3 -m venv venv && source
  venv/bin/activate && pip install -r`가 필요한데 이 파일을 위한 requirements는 따로 없으니
  `sounddevice numpy soundfile mlx-whisper`를 직접 설치해야 합니다.

## 프로젝트 구조

```
voice-notes/
├── vn.sh                     # 운영 스크립트 (docker compose + cloudflared)
├── docker-compose.yml
├── Dockerfile
├── .env.example
├── server/
│   ├── app.py                 # FastAPI 백엔드 (전사/화자분리/요약/재시도 API)
│   └── requirements.txt
├── public/
│   └── index.html             # 프론트엔드 (반응형, 바닐라 JS)
├── data/                       # 런타임 생성, git 추적 안 함
│   ├── recordings/ transcripts/ summaries/ meta.json
│   └── hf-cache/               # Whisper/pyannote 모델 캐시
└── record_and_transcribe.py   # (레거시) macOS 전용 터미널 CLI
```

## API (참고용)

| | |
|---|---|
| `GET /health` | 헬스 체크 |
| `GET /api/recordings` | 녹음 목록 |
| `GET /api/recordings/{id}` | 녹음 상세 (전사/요약 포함) |
| `POST /api/recordings` | 녹음 업로드 → 처리 시작 (즉시 응답, 백그라운드 처리) |
| `POST /api/recordings/partial` | 실시간 미리보기용 짧은 구간 전사 (`model`: `preview`/`final`, `tail_seconds`) |
| `POST /api/recordings/{id}/retry` | 실패한 녹음 재처리 |
