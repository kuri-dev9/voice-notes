# voice-notes

대화를 녹음해 두고, 버튼으로 텍스트(화자 구분 포함)와 요약을 만드는 개인용 웹 앱.
PC와 폰 브라우저 양쪽에서 쓸 수 있도록 반응형으로 만들어졌습니다. 웹 서버는 Docker Compose로,
모델 추론은 Apple Silicon GPU를 쓰기 위해 macOS에서 직접 도는 워커로 나눠 `vn.sh` 하나로 관리합니다.

## 기능

- 브라우저 마이크로 녹음(말하는 동안 실시간으로 텍스트·화자 표시) → 저장 → **[텍스트로 만들기]** → 화자·글 정리 → **[요약 만들기]**
- **단계마다 버튼으로**: 녹음 종료, 파일 올리기, 끊긴 녹음 마무리는 저장만 하고 멈춥니다(상태 `recorded`, 목록에 "녹음됨").
  올린 파일은 형식 변환까지만 합니다. "텍스트로 만들기"는 정밀 처리(받아쓰기·화자 분리·외국어 줄 번역)만 하고 멈추며("텍스트 완료"),
  회의 언어와 화자 수를 여기서 바꿀 수 있습니다. 요약과 용어집 갱신은 "요약 만들기"를 누를 때 합니다.
  실시간 번역 녹음은 글이 이미 최종본이라 바로 "텍스트 완료"가 되고 요약만 버튼으로 만듭니다.
  - 요약을 만든 뒤 글·화자·이름이 바뀌거나 다시 처리하면 요약은 그대로 두고 "대화가 바뀌었어요. 요약을 다시 만들까요?"라고 알립니다
    (요약마다 남긴 `sig`: 요약에 들어간 글의 지문. 되돌려서 같은 글이 되면 알림도 사라짐).
- **제목과 내용**: 회의 주제와 참석자·안건·나올 용어를 녹음 전·중·후 언제든 적습니다. 왼쪽(폰은 녹음 카드) 칸은 다음에 녹음할·지금 녹음 중인
  회의, 결과 위 칸은 보고 있는 녹음의 것입니다. 적는 대로 저장합니다(브라우저에 먼저 남기고 서버로 보내서 새로고침해도 남음). 제목은 녹음 이름과 같습니다.
  - 받아쓰기: 한국어 조각에만 용어집 힌트와 함께 줍니다. Whisper가 보는 힌트 한도(223토큰) 안에서 제목·내용은 앞에서부터 100토큰까지, 나머지는
    용어집이 씁니다. 힌트 글이 결과에 새어 나오거나 같은 문장이 되풀이되는 조각은 힌트 없이 다시 받아쓴 것과 견주어 바꿉니다(결과 json의 `hint`, `hint_leaks`).
  - 요약: 배경 정보로만 줍니다. 대화에 나오지 않은 내용은 쓰지 말라고 하고, 적은 제목은 모델이 바꾸지 않습니다.
- **실시간 변환**: 말한 내용이 약 2초 안에 회색 '임시' 텍스트로 나타나고, 몇 초 안에 확정되어
  [화자 N] 라벨과 함께 굳습니다. 녹음을 멈추면 실시간 결과가 "임시 글"로 남고, "텍스트로 만들기"를
  누르면 전체를 다시 들으며 정밀 처리한 최종본으로 바뀝니다 — **요약에 쓰이는 결과는 이 최종본**입니다
  (실시간 결과도 `transcripts/<id>.live.txt`로 따로 남습니다).
- **실시간 받아쓰기 엔진**: macOS 26 이상 Mac에 Apple 받아쓰기 도우미와 한국어(ko-KR) 언어팩이 있으면 녹음·요약 탭도
  Apple 받아쓰기(이 Mac 안, GPU를 거의 안 씀)로 실시간 글자를 보여 줍니다. 새 녹음의 "녹음 설정"과 녹음 중 화면에
  "받아쓰기: Apple (이 Mac 안에서)"로 표시되고, 녹음 중 Apple이 실패하면 Whisper(rolling)로 바꿔 이어 받아쓰며 까닭을
  보여 줍니다. 녹음 뒤 정밀 처리(whisper)·화자 분리·요약은 엔진과 상관없이 같습니다. `NOTES_STT_ENGINE=whisper`로 되돌릴 수 있습니다.
- **끊김에 강함**: 오디오는 받는 즉시 서버 디스크에 저장됩니다. 네트워크가 끊기면 브라우저가 못 보낸
  오디오를 들고 있다가 다시 연결되면 이어서 보냅니다(최대 약 2분). 서버가 재시작돼도 받아둔 데까지는 남습니다.
- **화자 분리**: 최종본에는 "화자 1 / 화자 2"처럼 누가 말했는지 구분해서 표시합니다. 단어 단위로
  화자를 붙여서 한 문장 안에서 화자가 바뀌어도 나눠 표시합니다. 별도 토큰/약관 동의가 필요 없습니다.
- **녹음 후 화자 수 고르기**: 정밀 처리가 찾아낸 목소리 묶음(예: 6개)을 남겨 두고, ⋯ 메뉴의 "화자 수 다시 맞추기"에서
  실제 인원(예: 3명)을 고르면 비슷한 목소리끼리 합쳐 바로 다시 그립니다. 다시 받아쓰지 않아서 1초 안에 바뀌고,
  "자동"으로 언제든 되돌릴 수 있습니다. 녹음 전에 화자 수를 고르는 방식도 그대로 쓸 수 있습니다.
- **용어집** (왼쪽 아래 "용어집"): 영어 약어·업무 용어(VoLTE, eNB 등)를 받아쓰기 힌트로 줍니다. 화면에서 직접 추가·삭제하고,
  "요약 만들기"를 누를 때 이 Mac의 Ollama(설정에서 요약에 고른 Ollama 모델, 처음에는 `gemma4:12b`)가 전사본에서 용어를 골라 갱신합니다(`SUMMARY_BACKEND=off`면 끔).
  모델이 고른 용어는 로마자가 들어 있고 전사본에 실제로 나온 것만, 잘못 받아쓴 표기는 전사본에 있고 용어의 자동 한글 발음과 소리가 닮은 것만
  받습니다(맞는 한국어 "지연"이 latency의 표기로 들어가 바뀌는 일을 막으려고). 한 녹음에 새 용어는 10개까지입니다.
  힌트가 대화 주제와 맞지 않아 엉뚱한 말이 나오는 조각은 힌트 없이 다시 받아씁니다.
- **용어 고치기 (기본 켬, `GLOSSARY_FIX`)**: 힌트를 줘도 "틸트", "볼트"처럼 한글로 적힌 영어 용어를 용어집 표기로
  바꿉니다. 바꾼 기록은 결과 json(`glossary_fix`, `text_original`)에 남고, 결과 화면에 "이번 녹음에서 고친 용어 N곳"
  (펼치면 원래 표기 → 바꾼 표기)과 글 안의 노란 표시로 보여 줍니다. 용어집 칩을 누르면 그 용어로 바꾸는 표기가 보입니다:
  자동 표기(약어 알파벳 이름, 발음 표)와 저장된 표기(`misheard_as`, 직접 추가·지우기). 이미 끝난 녹음은 ⋯ 메뉴의 "용어집으로 고치기"나 "텍스트 다시 만들기"로 적용됩니다.
  저절로 들어온 용어(`source=ai`)가 우리말처럼 쓰는 외래어(데모·미팅·링크 등, `LOAN_KO`)나 보통 영어 낱말이면 바꾸지 않고 제안만 하며
  받아쓰기 힌트에서도 뺍니다. 직접 추가한 용어는 그대로 바꿉니다.
- **끝난 녹음 고치기**: 다시 받아쓰지 않고 고칩니다. 바꾼 글은 `.json`·`.txt`·내보내기에 같이 반영되고, 요약은 "요약 다시 만들기"를 눌러야 바뀝니다.
  - "용어집으로 고치기": 지금 용어집으로 글자만 훑어 바꿀 곳을 앞뒤 글과 함께 보여 주고 고른 것만 바꿉니다. 흔한 말과 "비슷한 말"
    (S-PROOVE → S-Probe처럼 용어와 글자가 닮은 말)은 꺼진 채로 보여 줍니다. 바꾼 뒤에도 노란 표시를 눌러 하나씩 되돌립니다.
  - 줄 고치기: 대화의 글을 누르면 그 자리에서 고칩니다(Cmd/Ctrl+Enter 저장, Esc 취소). 처음 글은 줄의 `before_edit`에 남아
    "직접 고침"을 눌러 되돌립니다. "앞으로도 이렇게 고치기"(기본 꺼짐)를 켜면 바뀐 낱말을 용어집에 기억하고(`user_forms`),
    낱말 단위로만 바꿉니다("프로그" → "프로브"가 "프로그램"은 건드리지 않음).
  - 요약 고치기: [수정]을 누르면 보고 있는 요약(간략 또는 상세) 전체가 한 장의 글처럼 열리고 [저장] 한 번에 저장합니다(`public/sumedit.js`).
    Enter로 줄을 넣고, 오려 붙이거나 Alt+↑↓로 옮깁니다. 줄 모양(묶음 제목·항목·하위 항목·문단)과 할 일의 담당·기한은 위의 도구에서 바꿉니다.
    저장하지 않고 나가면 묻고, 다른 창에서 먼저 바뀌었으면 덮어쓰지 않고 알립니다. "요약 되돌리기"(최근 20번)와 "처음 만든 요약으로"가 있고,
    다시 만들면 직접 고친 요약을 하나 보관해 맞바꿀 수 있습니다. 상세를 고치면 간략은 그대로 두고 다시 만들지 묻습니다.
- **음성 파일만 삭제**: ⋯ 메뉴에서 소리만 지워 용량을 줄입니다(`recordings/`와 올린 원본 `originals/`). 되살릴 수 없고 다시 듣기와 텍스트 다시 만들기를
  못 하게 됩니다. 텍스트·요약·이름은 남고 계속 고칠 수 있습니다. 텍스트를 만든 녹음만, 이 노트북의 localhost에서만 됩니다(meta `audio_deleted`).
- **무음에서 지어낸 문장 거르기**: 조용할 때 Whisper가 지어내는 "다음 영상에서 만나요", "감사합니다" 같은 줄을
  Silero VAD(CPU)로 말소리가 있는지 확인해 버립니다(실시간·최종본 모두). 유튜브 끝인사는 늘 버리고, 흔한 인사말과
  확신 없는 글자는 그 구간에 말소리가 없을 때만 버립니다. "한글자막 by …" 같은 자막 제작자 문구도 버립니다.
  버린 조각은 결과 json의 `hallucinations`에 남습니다.
- **말 없는 구간 건너뛰기**: 실시간은 2초마다 받아쓰기 전에 말소리가 있는지 먼저 보고, 없으면 GPU 받아쓰기를 건너뜁니다
  (조용한 사무실 9분 녹음에서 GPU 사용 62% → 29%). 같은 문장이 1분 안에 3번째 나오면 지어낸 것으로 보고 버립니다.
  정밀 처리도 말소리가 있는 구간(앞뒤 1초 여유)만 받아씁니다.
- **받아쓰는 중 표시**: 녹음 중 마이크 음량 막대와 "받아쓰는 중 / 조용해요 · 듣는 중" 상태, 확정 전 글자 끝의 커서,
  녹음 뒤 다듬는 동안 진행 막대(말소리 기준 받아쓴 초)를 보여 줍니다.
- **저전력 모드(녹음만)**: 녹음 방식에서 "저전력"을 고르면 녹음하는 동안 받아쓰기·화자 판별을 전혀 하지 않고 오디오만
  서버에 저장합니다. 화면에는 녹음 중 표시, 경과 시간, 음량 막대, 서버에 저장된 위치만 보이고, 글은 멈춘 뒤 "텍스트로 만들기"로 만듭니다.
  밖에서 오래 녹음할 때 씁니다(끊겨도 실시간 모드처럼 이어 보냄). 폰은 화면을 켜 둬야 합니다.
- **화자 정리**: 텍스트로 만들면 대화 위에 화자 단추가 나오고, 누르면 이름을 넣는 작은 창이 열립니다. 화자마다 말한 시간과 대표 발언
  (길고 또렷하고 다른 사람 말과 떨어진 곳) 2~3개를 들어 보고 이름을 적습니다. 이름은 대화·내보내기·요약 복사에 모두 반영되고,
  내용 칸의 "참석자: …"와 다른 녹음에 쓴 이름을 추천만 합니다(저절로 붙이지 않음). 같은 이름을 적으면 합칠지 묻습니다.
  - 줄의 이름을 누르면 그 줄의 화자를, "여기부터 여러 줄 바꾸기"(또는 ⋯ 메뉴의 "여러 줄 골라 화자 바꾸기")로 여러 줄을 한 번에 바꿉니다(새 화자도 가능).
    같은 메뉴에서 두 사람 말이 섞인 줄을 낱말 자리에서 둘로 나누거나 아랫줄과 합칩니다. 고친 글이라 낱말과 맞지 않으면 시각을 어림합니다.
  - 바꾼 것은 "되돌리기"로 바로 전 상태부터 최근 10번까지 되돌립니다(`{id}.undo.json`. 글·용어 고치기, 화자 수 바꾸기 포함).
  - 직접 정한 줄의 화자와 이름이 늘 우선입니다. 화자 수를 바꾸거나 다시 처리해도 시각을 맞춰 새 줄에 다시 입히고(낱말 자리에서
    줄을 나눔), 못 붙인 곳은 몇 곳인지 알려 줍니다. 화자 수를 바꿀 때는 이어지지 않는 것이 있으면 먼저 묻습니다.
  - 요약 글의 "화자 N"은 요약을 만들 때의 번호라, 그 뒤 번호가 바뀌어도 시각으로 찾아 지금 이름으로 보여 줍니다.
- **소리 듣기**: 대표 발언과 줄마다 ▶로 그 구간만 받아 듣습니다(전체 파일을 읽지 않음). 이 앱에는 로그인이 없어서 **이 노트북에서
  `localhost`로 열었을 때만** 들리고, 터널이나 다른 기기에서는 서버가 거절합니다. 녹음 중에도 막습니다(마이크로 다시 들어감).
- **내보내기**: 붙인 이름은 전사 글(`[김팀장] …`)에 들어가서 "요약 다시 만들기" 때 요약에도 쓰입니다.
  "내보내기 .md"(제목·간략 요약·상세 요약·대화와 시각)와 ".txt"(대화만)는 첨부 파일로 내려받아 휴대폰에서도 저장됩니다.
- **목록 편집**: 지난 기록의 ⋯ 메뉴(폰도 같음)로 이름 바꾸기(내보내기 제목·파일 이름에도 씀), 목록으로 옮기기, 휴지통으로
  보내기를 합니다. 사용자 목록(회의·강의 등)은 만들고 이름 바꾸고 지울 수 있고(지우면 안의 녹음은 "목록 없음"), 녹음 하나는
  목록 하나에만 들어갑니다. PC는 녹음을 왼쪽 목록이나 휴지통에 끌어다 놓아도 됩니다. 휴지통에서는 되살리거나 완전히 지우고,
  완전히 지울 때만 녹음·받아쓴 글·요약·번역 파일을 지웁니다. 녹음·처리 중인 녹음은 지울 수 없습니다.
  목록은 `data/lists.json`, 녹음의 이름·목록·휴지통은 meta의 `title`·`list_id`·`deleted_at`에 둡니다.
- **녹음 파일 올리기**: "파일 올리기"(PC는 창에 끌어다 놓기도 됨)로 휴대폰 녹음(갤럭시·아이폰 음성 메모 m4a, 3gp·amr),
  음원(mp3·wav·flac·aac·ogg·opus), 동영상(mp4·mov·mkv·webm, 소리만 씀)을 올리면 녹음처럼 저장하고, 글과 요약은 버튼으로 만듭니다.
  임시 터널은 요청 하나가 100MB를 넘으면 막아서 8MB 조각으로 나눠 올리고, 끊기면 서버가 받은 데부터 이어 올립니다
  (페이지를 다시 열었으면 같은 파일을 다시 고르면 이어짐). 원본은 `data/originals/`에 두고, 워커가 ffmpeg로 소리만 뽑아
  `data/recordings/{id}.wav`로 바꿉니다(컨테이너에는 ffmpeg가 없음). 소리 트랙이 없거나 열 수 없는 파일은 이유와 함께 실패로 표시합니다.
- **끊김 대비**: 안드로이드 브라우저는 화면이 꺼지면 마이크 소리를 0으로 막고, 오래 꺼 두면 탭을 정리합니다(웹으로는 피할 수 없음).
  소리가 정확히 0으로 들어온 구간은 화면이 다시 켜질 때 알려 주고 결과에도 표시합니다. 페이지가 처음부터 다시 열리면
  서버가 기다리는 동안(실시간 2분, 저전력 10분) "이어서 녹음"으로 같은 녹음에 이어 붙이거나 "여기서 마무리"할 수 있습니다.
  마이크 권한 응답이 10초 넘게 없으면 다시 누를 수 있게 안내하고, 늦게라도 허락되면 저절로 시작합니다.
- **휴대폰 진단 기록**: 녹음 시작 단계·화면 꺼짐·마이크 상태를 `data/client_log.jsonl`에 남깁니다(UA 외 개인정보 없음).
  `tail -f data/client_log.jsonl`로 휴대폰에서 어디서 멈추는지 볼 수 있습니다.
- **다시 처리**: 끝난 녹음을 지금 용어집·설정으로 처음부터 다시 받아씁니다. 직전 결과 1개를 보관해 되돌릴 수 있고,
  실시간 받아쓰기 중인 녹음이 있으면 끝날 때까지 기다렸다가 시작합니다.
  - 말한 언어를 고를 수 있습니다: 한국어(기본) / 한국어+일본어 / 한국어+일본어+영어. 한국어만 고르면 예전과 똑같이 처리합니다.
    여러 언어를 고르면 말소리를 0.35초 이상 쉬는 곳에서 나눠 조각마다 언어를 감지하고(한국어가 아닌 언어는 확률 0.9, 영어는 0.95 이상일 때만. 2초 미만인 짧은 조각은 0.95 이상이면서 가까이에 확실한 외국어가 있거나 0.99 이상일 때만),
    그 언어로 받아쓴 뒤 외국어 줄에 한국어 번역을 붙입니다(화면·내보내기·요약은 번역 녹음과 같은 방식). 화자 분리는 그대로입니다.
    조각마다 감지하느라 한국어만 고를 때보다 오래 걸립니다. 한국어만 쓴 회의에는 쓸 필요가 없습니다.
  - 녹음 시작 전과 파일 올리기에서도 "회의 언어"로 고를 수 있습니다(`stt_langs`). 그러면 첫 정밀 처리부터 그 언어들로 받아씁니다. 녹음 중
    화면에는 한국어만 나옵니다. 여러 언어는 느려서 지난번 선택을 기억하지 않고, 새 녹음은 늘 한국어에서 시작합니다.
  - 한국어로만 받아쓴 녹음은 글을 보여 준 뒤 외국어가 이어서 들리는지 확인하고(워커 `/langcheck`, 81분 녹음에 약 70초),
    들리면 "언어를 바꿔 다시 처리할까요?"를 띄웁니다. 자동으로 다시 처리하지 않습니다. 2초 이상인 말소리 조각 80개를 고르게 뽑아 보므로
    긴 회의에서 짧게 오간 외국어는 놓칠 수 있습니다. 실시간 녹음 중에는 쉽니다.
  - 고른 언어는 녹음에 남아 재시도 때도 유지됩니다. 직접 고친 줄이 있으면 사라진다고 먼저 알립니다.
- **이상한 부분 표시**: 대화에서 잘못 받아썼을 수 있는 곳에 빨간 물결 밑줄을 긋고, ⋯ 메뉴의 "이상한 부분 보기"에 심한 순으로 이유와 함께 모아 둡니다.
  되풀이·뜻 없는 숫자·다른 나라 글자, 용어집 용어와 비슷한 다른 말, 말소리는 있는데 글자가 없는 구간, 확신도가 낮은 말을 봅니다.
  누르면 그 자리를 고른 채 고치기 칸이 열리고, 고치거나 "괜찮음"을 누르면 표시가 사라집니다. 체크를 끄면 모두 숨깁니다.
  - 확신도는 새 녹음부터 낱말마다 저장합니다. 그 전 녹음은 구간 값으로 보므로 표시가 더 넓습니다(다시 처리하면 낱말 단위가 됩니다).
  - 예전 녹음은 처음 열 때 말소리 구간을 한 번 재느라(워커 `/speech`) 표시가 10초쯤 늦게 나옵니다. 잰 값은 `data/transcripts/{id}.speech.json`에 둡니다.
  - 확신도가 높은데 틀린 말은 찾지 못합니다. 표시가 없다고 모두 맞다는 뜻은 아닙니다.
- **화면 나눔**: 왼쪽 아래 "실시간 번역"에서 시작한 녹음(`mode=translate`)에만
  아래 기능이 붙습니다.
- **실시간 번역** (1차, 한국어↔영어, 모두 이 Mac 안에서): 같은 자리의 사람들이 한 화면을 보며 서로의 말을 번역으로 읽는 용도.
  - 언어 감지: 발화가 시작될 때 Whisper로 두 언어 중 하나를 고르고(후보 밖 언어로 튀지 않게), 2초 이상 들은 뒤에는 그 발화가
    끝날 때까지 고정합니다. 감지할 소리가 1초 미만이거나 확률이 0.75 미만이면 직전 언어를 이어받습니다.
  - 번역: 발화가 확정되면 직전 3문장·용어집과 함께 Ollama(`gemma4:12b`, think 끔)로 반대 언어로 옮깁니다. Ollama도 같은 GPU를
    쓰므로 워커 `/llm`을 거쳐 GPU 큐에서 실시간 받아쓰기 다음 차례로 돌립니다(받아쓰기가 먼저). 백엔드는
    `server/translate.py`에서 바꿔 끼울 수 있게 해 두었습니다(지금은 `ollama`만, 외부 API 없음).
  - 화면: 번역은 크게, 원문은 작게(화자 색·언어 표시), 말하는 중인 문장은 회색. 전체 화면 버튼(지원 안 하는 iPhone은 화면 채우기).
  - 녹음이 끝나면 실시간 결과(원문·번역)를 그대로 최종 결과로 두고, 요약은 버튼으로 만듭니다. 정밀 처리(한국어)는 영어 줄을 망가뜨려서
    번역 녹음은 "텍스트 다시 만들기"를 막아 두었습니다. 회의 화면에서는 원문 아래 번역을 같이 보여 주고 내보내기에도 넣습니다.
- **요약**: "요약 만들기"를 누르면 이 Mac의 Ollama(`gemma4:12b`)로 상세 요약(주제별 배경·내용·결론·남은 문제, 결정 사항, 할 일)을 만들고,
  간략 요약(핵심 3~5줄, 결정 사항, 할 일)은 그 상세에서만 뽑습니다(`server/summary.py`). 결정과 할 일은 상세의 것을 그대로 옮기고
  상세에 없는 숫자가 든 줄은 버려서 둘이 어긋나지 않게 합니다. 화면에서는 탭으로 오갑니다.
  - 긴 글은 8,000자 안팎으로 고르게 나눠(`SUMMARY_CHUNK_CHARS`) 조각마다 정리한 것을 그대로 잇습니다. 다시 줄이지 않아 앞뒤가 빠지지 않습니다.
    81분 회의(28,000자)에 M 시리즈 노트북으로 6분 30초쯤 걸립니다.
  - 녹음한 날짜를 함께 주어 "내년", "19일까지"에 연도를 붙이고, 결정·할 일은 근거로 든 말이 대화에 없으면 버립니다.
  - 저장은 `summaries/{id}.json`(형식은 `server/sumdoc.py`)이고 `.txt`는 간략 요약 글입니다. 예전 녹음은 `.txt`를 글자 그대로 간략 요약에
    보여 주고 "상세 요약 만들기"를 누를 때만 상세를 만듭니다.
  - 같이 만든 짧은 글은 meta `brief`로 두어 지난 기록의 툴팁(폰은 목록 아래 한 줄)으로 보여 줍니다
    (예전 녹음은 `docker compose exec voice-notes python -m server.backfill_brief`로 채움).
  - 같은 GPU를 써서 실시간 녹음 중이면 끝날 때까지 미룹니다. Ollama가 꺼져 있으면 이유를 보여 주고 받아쓴 글은 그대로 남습니다.
    `SUMMARY_BACKEND=auto`로 두고 `ANTHROPIC_API_KEY`를 넣으면 Claude API로 요약합니다.
  - 무엇으로 만드는지는 버튼 옆에 보입니다. 시작할 때 고른 모델로 끝까지 하고, 설정이 그 사이 바뀌었으면 보내지 않고 다시 묻습니다.
- **설정** (왼쪽 아래, 누르면 바로 아래에 항목이 펼쳐짐): 기본(서버 상태와 켜고 끄기, 글자 크기) · 휴대폰 · AI 연결 · 모델. 고른 값은 `data/settings.json`에 저장하고 `.env`보다 먼저 씁니다. 다시 시작하지 않아도
  다음 작업부터 적용되고, [처음 설정으로]는 이 파일을 지웁니다. 글자 크기 말고는 이 노트북의 localhost에서만 보고 바꿀 수 있습니다(`server/settings.py`, `server/settings_api.py`, `public/settings.js`).
  - **켜고 끄기**: [설정] → [기본]에서 받아쓰기 프로그램(워커)과 외부 주소(터널)를 켜고 끕니다. 컨테이너는 Mac의 프로그램을 켤 수 없어서 `manager.py`가 Mac에서 따로 돌며
    `vn.sh worker|tunnel start|stop` 네 가지만 대신 실행합니다. `127.0.0.1:8094`(`MANAGER_PORT`)에만 열고 `data/manager.key`(권한 600)를 아는 웹 서버만 부를 수 있습니다.
    `vn.sh start`·`restart`·`rebuild`가 함께 켜고 `stop`이 끕니다. Mac을 다시 켰으면 `./vn.sh start`를 한 번 실행해야 합니다. 녹음하거나 텍스트·요약을 만드는 중에는 끌 수 없습니다.
  - **Claude·Codex**: 이 Mac에 깔린 `claude`·`codex` 명령을 워커가 실행합니다(`worker/cli_llm.py`). 각 프로그램에 이미 된 로그인을 쓰고, 키·로그인 정보·설정 파일은
    읽지 않습니다. 로그인은 터미널에서 `claude auth login` / `codex login`. 연결할 때 "회의 글, 제목, 메모, 용어가 전송된다"고 한 번 묻고, '모델'에서 요약에 골라야 씁니다.
    요약에만 쓰고 소리는 보내지 않습니다. 실패하면 다른 곳으로 바꿔 보내지 않고, 이 Mac의 모델로 만들지 묻습니다. [중지]와 시간 제한(한 번 답하는 데 5분)이 있습니다.
  - 회의 글은 믿을 수 없는 입력으로 다룹니다: 표준 입력으로만 넘기고 빈 임시 폴더에서 돌리며 대화 기록을 남기지 않습니다. `claude`는 `--tools ""`로 도구가 없고
    `--safe-mode`·`--strict-mcp-config` 등으로 훅·MCP·프로젝트 설정을 끕니다. `codex`는 켜진 기능을 모두 끄고(`codex features list`에서 읽어 `--disable`) 읽기 전용으로 돌립니다.
    도구 이름 몇 개는 목록에 남지만 불러도 모두 거절됩니다.
  - **Ollama**: 주소, 깔린 모델과 크기, 새 모델 받기(크기·남은 용량·메모리를 본 뒤 [받기], 진행률과 취소). 주소를 이 Mac 밖으로 바꾸면 회의 글이 그 컴퓨터로 간다고 묻습니다.
    모델 지우기는 없습니다(터미널에서 `ollama rm`).
  - **모델**: 하는 일마다 쓰는 모델과 바꾸는 방법. 바꿀 수 있는 것은 요약과 번역 다듬기입니다. 클라우드 번역은 `.env`로만 켭니다.
- **중지**: 텍스트를 만들거나 요약하는 동안 [중지]로 멈춥니다(차례를 기다리는 것도). 녹음과 앞서 만든 글·요약은 그대로 남고, 새 결과는 다 만들어졌을 때만 바꿔 넣습니다.
  이어서 하기는 없고 다시 만들면 처음부터 합니다. 받아쓰기는 지금 조각까지 하고 빠져나오고(`worker/cancel.py`), Ollama는 이 앱이 보낸 요청의 연결을 끊어 멈춥니다.
- **공유**: 회의 화면 위의 [공유]를 누르면 [요약 복사](간략)와 [상세 복사]가 나오고, 누르면 바로 복사됩니다(`public/share.js`). 제목·날짜·요약만 담고 대화·메모·음성은 넣지 않습니다.
  - 캘린더처럼 서식 없는 칸에는 `■ 묶음`, ` · 항목`, ` □ 할 일 (담당 / 기한)` 모양의 글로, 서식을 받는 곳에는 제목·목록 모양 그대로 들어갑니다.
  - 요약을 고치는 중이면 마지막으로 저장한 글이 복사됩니다.
- **게시**: `.env`에 `PUBLISH_URL`이 있을 때만 [공유] 메뉴에 항목이 하나 더 보입니다. 실제로 나갈 글을 확인한 뒤 [보내기]로 한 번 보냅니다(`server/publish.py`).
  `.env`의 `PUBLISH_URL`로 JSON을 POST합니다: `title`, `date`(ISO), `kind`(`brief`/`detail`), `kind_name`, `text`(서식 없는 글), `markdown`,
  `decisions`(글 목록), `todos`(`text`·`who`·`due`), `recording_id`. 음성과 대화 전문은 보내지 않습니다.
  - 받는 곳은 2xx로 답해야 합니다. 넘기기(3xx)는 따라가지 않고, 실패해도 저절로 다시 보내지 않습니다. 15초 안에 답이 없으면
    "보내졌는지 확인해 주세요"라고 알립니다. 보낸 시각과 받는 곳은 meta `published`에 남고, 그 뒤 글이 바뀌면 "게시한 뒤 바뀜"이 보입니다.
  - 이 노트북에서 localhost로 연 화면에서만 됩니다(소리 듣기와 같은 기준).
- **화면**: 왼쪽에 [새 녹음]과 회의 목록([달력]으로 바꾸면 녹음한 날에 점이나 개수, 날짜를 누르면 그날의 시간과 제목. 한국 시간, `public/calendar.js`), 아래에 실시간 번역·용어집·설정, 맨 아래 휴지통은 누르면 위로 펼쳐집니다. 회의 화면은 위에 제목(눌러서 고치기)·메모(접어 둠)·공유·⋯,
  그 아래 "지금 할 일" 하나, 왼쪽 요약과 오른쪽 대화, 맨 아래 재생 막대(이 노트북의 localhost에서만). 자주 안 쓰는 것은 ⋯ 메뉴에 있습니다.
  요약은 [대화만]·[나란히]·[요약만]으로 접거나 펼쳐 대화를 덮을 수 있고, 경계를 끌어(키보드는 ←→) 너비를 바꿉니다. 글자 크기·너비는 그 브라우저에 기억합니다.
  좌우를 바꾸려면 `public/app.js`의 `SUMMARY_SIDE`를 `"right"`로 바꿉니다.
  폭 860px 이하(폰)에서는 목록이 ☰ 서랍으로, 대화와 요약이 탭으로 바뀝니다. 배치의 기준은 `bench/ui_mock/index.html`이고, 색과 부품은 미리보드의 "voice-note" 디자인을 참고했습니다(흰색·연회색 바탕, 누르는 것은 파랑 하나, 화자 색은 이름 앞 동그라미에만).
- **재시도**: 처리 중 실패하거나(컨테이너 재시작 등) 끊긴 작업은 자동으로 몇 번 재시도하고,
  그래도 실패하면 "다시 시도" 버튼으로 수동 재처리할 수 있습니다.
- `vn.sh` 스크립트로 Docker Compose 기동 + Cloudflare 임시 터널(HTTPS, 폰 접속용)까지 한 번에 관리.

## 아키텍처

```
브라우저 (AudioWorklet → 16kHz PCM)
   │  WebSocket /ws/stream (100ms 단위)       ※ 미지원 브라우저는 녹음 후 업로드
   ▼
[Docker] 웹 서버 (server/app.py, server/stream.py)
   ├─ 스트리밍 세션 (STREAM_MODE)
   │    rolling(기본): 2초마다 미확정 구간 재전사 → 두 번 연속 같은 앞부분만 확정(LocalAgreement)
   │    utterance/hybrid(시제품): 쉼이 오면 그 구간만 한 번 받아써 확정 (hybrid는 말하는 도중 Zipformer 임시 글자)
   │    발화가 끝나면 화자 임베딩 → 온라인 군집화로 [화자 N], 5초마다 전체 발화를 다시 묶어 번호 보정
   └─ 녹음 종료 후: 저장. 버튼을 누르면 정밀 처리(재시도 포함), 요약(로컬 Ollama)
   │  HTTP (host.docker.internal:8096)
   ▼
[macOS 직접 실행] 추론 워커 (worker/)    ── 상태 없음: 오디오를 받아 결과만 돌려줌
   ├─ mlx-whisper large-v3-turbo  ── 전사 (Apple GPU / Metal)
   ├─ claude / codex 명령          ── 설정에서 고른 요약만 (글만, 인터넷)
   ├─ CAM++(sherpa-onnx) + 군집화 ── 화자 분리 (CPU), 목소리 묶음 다시 묶기(/regroup, CPU)
   └─ Zipformer (sherpa-onnx)      ── hybrid 방식의 임시 글자 (CPU, 세션별 상태가 있는 유일한 부분)
   │
   ▼
./data - 녹음 파일 / 전사(.txt, .json) / 요약 / meta.json
```

Docker 컨테이너는 Mac GPU에 접근할 수 없어서 추론만 워커로 분리했습니다. 워커는 `127.0.0.1`에만
열려 외부에서 접근할 수 없고, 컨테이너는 `host.docker.internal`로 접근합니다.
워커가 꺼져 있으면 녹음은 저장되고 "실패"로 표시되며, 워커를 켠 뒤 "다시 시도"하면 됩니다.

**측정치 (M5, 24GB)** — 공개 한국어 음성(Zeroth Korean)으로 만든 6인 5분 가상 대화, 배경 소음 포함:
5분 녹음 처리 약 17초 (실시간의 약 18배), 글자 오류율(CER) 약 7~9%, 화자 구분 정확도 95~99%.
처리 중 GPU 사용률 약 90%, 워커 메모리 약 2.4GB. 측정 스크립트는 `bench/scripts/` 참고.

## 요구 사항

- **Apple Silicon Mac** (추론 워커가 Metal/MPS를 사용)
- Docker Desktop
- Python 3.11 이상 (`python3`), `ffmpeg` (`brew install ffmpeg`) — 워커가 사용
- `cloudflared` (폰 접속용 HTTPS 터널에 필요. `brew install cloudflared`)
- Ollama와 `gemma4:12b` 모델 — 요약에 씀 (`ollama pull gemma4:12b`, 없으면 요약만 빠짐)

## 설치 / 시작하기

```bash
git clone https://github.com/kuri-dev9/voice-notes.git
cd voice-notes
cp .env.example .env
```

`.env`를 열어서 필요한 값을 채웁니다 (자세한 설명은 아래 "환경 변수" 참고).
요약 없이 전사만 쓰고 싶다면 `SUMMARY_BACKEND=off`로 둡니다.

```bash
./vn.sh start
```

- 워커용 가상환경(`worker/.venv`)을 만들어 패키지를 설치하고 워커를 띄운 뒤, 이미지를 빌드해
  컨테이너를 띄우고, cloudflared로 HTTPS 임시 주소를 만들어 출력합니다.
- 최초 실행 시 Whisper 모델(약 1.6GB)과 화자 임베딩 모델(약 80MB)을 내려받습니다. Whisper는
  Hugging Face 기본 캐시(`~/.cache/huggingface`, `.env`의 `WORKER_HF_HOME`으로 변경 가능),
  화자 모델은 `./data/worker/models`에 캐시됩니다.
- 이 PC에서만 쓴다면 `./vn.sh start --local` — 터널 없이 `http://localhost:8095`로만 띄웁니다.
- 이 노트북에서는 `http://localhost:8095`로 엽니다. 비밀번호를 묻지 않습니다.

### 휴대폰에서 열기

1. 이 노트북에서 [설정] → [휴대폰]을 열고 비밀번호(8자 이상)를 정합니다. 정하기 전에는 `vn.sh`가 터널을 켜지 않습니다.
2. [설정] → [휴대폰]이나 [기본]에서 외부 주소를 켭니다. 터미널에서는 `./vn.sh start`가 워커, 컨테이너, 터널을 한 번에 켭니다.
3. 같은 화면에 나온 QR을 휴대폰으로 찍고 비밀번호를 넣습니다. 한 번 넣으면 30일 동안 기억합니다.

- 포트는 `127.0.0.1`에만 열려 있어 같은 와이파이의 다른 기기가 노트북 IP로 열 수 없습니다. 와이파이 안이든 밖이든 외부 주소(`https://….trycloudflare.com`)로만 엽니다.
- 이 노트북에서 localhost로 직접 연 요청 말고는 화면·API·WebSocket·내려받기가 모두 로그인 뒤에만 됩니다(`server/auth.py`). 로그인 없이 되는 것은 로그인 화면과
  되는지만 답하는 `/health`뿐입니다. 5번 틀리면 1분부터 최대 15분까지 막고, 이 노트북과 이미 로그인한 기기는 막지 않습니다.
- 비밀번호는 `data/auth.json`에 소금 친 scrypt 해시로만 둡니다. 바꾸면 다른 기기는 모두 로그아웃됩니다. 잊었으면 이 노트북에서 새로 정하면 됩니다.
- 로그인하면 모든 회의를 보고 고치고 지울 수 있습니다(사람별 권한 없음). 소리 듣기, 음성만 삭제, 설정, 게시는 로그인해도 이 노트북에서만 됩니다.
- 녹음하는 중에 비밀번호를 바꿔도 그 녹음은 끊기지 않습니다. 로그인이 풀린 채 연결이 끊기면 소리는 휴대폰 화면에 쌓이고, 새 탭에서 다시 로그인하면 이어집니다
  (실시간 2분, 저전력 10분 안. 지나면 끊기기 전까지 저장됩니다).

## 화자 분리

별도 설정 없이 동작합니다. 화자 수를 자동으로 추정합니다.

- **화자가 실제보다 많이 나오면** ⋯ 메뉴의 "화자 수 다시 맞추기"에서 실제 인원을 고르세요. 한 사람이 여러 목소리
  묶음으로 갈라진 경우를 고쳐 줍니다. 반대로 묶음 하나에 여러 사람이 섞인 경우(실제보다 적게 나옴)는
  고치지 못합니다.
- 녹음 전에 화자 수를 고르면(업로드 시 `num_speakers`) 처음부터 그 수에 맞춰 합칩니다. 결과는 녹음 후에
  같은 수를 고른 것과 같습니다.
- 전반적으로 너무 잘게 나누면 `.env`의 `WORKER_SPK_THRESHOLD`를 올리고(예: 0.65), 다른 사람을 한 명으로
  합치면 내립니다(예: 0.45). 변경 후 `./vn.sh worker restart`.
- 스피커로 튼 소리를 마이크로 받으면(스피커폰 등) 잡음 때문에 화자가 많이 갈라지고 받아쓰기도 나빠집니다.
  `bench/results/acoustic/README.md`의 흉내 시험 참고.

## 환경 변수 (`.env`)

| 변수 | 설명 | 기본값 |
|---|---|---|
| `VOICE_NOTES_PORT` | 호스트에서 쓸 포트 (`127.0.0.1`에만 엶) | `8095` |
| `TRANSLATE_BACKEND` | 실시간 번역 방식: `ollama`(이 Mac의 gemma4) / `claude` / `openai` / `off`. `claude`·`openai`는 키가 있을 때만 쓰고(받아쓴 글·직전 몇 줄·용어만 보냄, 소리는 안 보냄) 흘려 받아 바로 보여 줌. 실패하거나 첫 글자가 1.5초 안에 안 오면 gemma로 | `ollama` |
| `TRANSLATE_CLAUDE_MODEL` / `TRANSLATE_OPENAI_MODEL` | 클라우드 번역 모델 (키는 `ANTHROPIC_API_KEY` / `OPENAI_API_KEY`) | `claude-haiku-5-5` / `gpt-5-mini` |
| `STREAM_FAST_DRAFT_SEC` | 한·일(+영어) 번역에서 말하는 중 초벌 번역을 새로 하는 최소 간격(초) | `0.7` |
| `SUMMARY_BACKEND` | 요약 방식 (설정 화면에서 고르면 그것이 먼저. `OLLAMA_URL`·`OLLAMA_MODEL`도 같음): `ollama` / `auto`(키 있으면 Claude, 없으면 Ollama) / `anthropic` / `off` | `ollama` |
| `OLLAMA_URL` | 요약에 쓸 Ollama 주소 (컨테이너에서 본 주소) | `http://host.docker.internal:11434` |
| `OLLAMA_MODEL` | 요약 모델 | `gemma4:12b` |
| `OLLAMA_KEEP_ALIVE` | 요약 뒤 모델을 메모리에 남겨 두는 시간 | `2m` |
| `ANTHROPIC_API_KEY` | `SUMMARY_BACKEND=auto/anthropic`일 때 쓸 Anthropic API 키 | (없음) |
| `ANTHROPIC_MODEL` | 요약에 쓸 모델명 | `claude-sonnet-5` |
| `PUBLISH_URL` | 요약 게시: JSON을 받을 주소. 비우면 보내지 않음. 이 노트북의 프로그램이면 `http://host.docker.internal:포트` | (없음) |
| `PUBLISH_TOKEN` | 있으면 `Authorization: Bearer`로 보냄 | (없음) |
| `PUBLISH_NAME` | 화면에 보일 받는 곳 이름 | 주소의 호스트 이름 |
| `WORKER_PORT` | 추론 워커 포트 (127.0.0.1 전용) | `8096` |
| `WORKER_WHISPER_MODEL` | 전사 모델 (mlx-community 변환본) | `mlx-community/whisper-large-v3-turbo` |
| `WORKER_SPK_MODEL` | 화자 임베딩 모델 `campp`(CAM++, 첫 실행 때 `data/worker/models/spk/`에 받음) / `ecapa` | `campp` |
| `WORKER_SPK_THRESHOLD` | 정밀 처리 화자 군집 기준값 (코사인 거리, 클수록 화자를 적게 봄) | `0.54` (ecapa는 `0.62`) |
| `STREAM_TICK_SEC` | 실시간(rolling) 받아쓰기 간격(초). 늘리면 GPU를 덜 쓰고 확정이 늦어짐 | `2.0` |
| `NOTES_STT_ENGINE` | 녹음·요약 탭의 실시간 받아쓰기 `auto`(Apple이 되면 Apple, 아니면 Whisper) / `apple` / `whisper` (번역 탭은 `STT_ENGINE`) | `auto` |
| `STREAM_MODE` | 실시간 받아쓰기 방식 `rolling` / `utterance` / `hybrid` (뒤의 둘은 시제품) | `rolling` |
| `STREAM_SEG_MAX_SEC` | utterance/hybrid에서 이보다 긴 발화는 짧은 쉼에서 먼저 잘라 확정(초) | `4.0` |
| `STREAM_VAD_RATIO` | utterance/hybrid에서 잡음 바닥의 몇 배부터 말소리로 볼지 | `1.6` |
| `STREAM_SPK_SIM` | 실시간 화자 판별 기준 (코사인 유사도) | `0.55` |
| `STREAM_SPK_THRESHOLD` | 실시간 화자 다시 묶기 기준 (코사인 거리) | `0.5` |
| `GLOSSARY_FIX` | 정밀 처리 뒤 한글로 적힌 영어 용어를 용어집 표기로 고치기 (`0`이면 끔) | `1` |
| `WORKER_ZIPFORMER_DIR` | hybrid 임시 글자용 Zipformer 모델 위치 | `bench/downloads/zipformer-kangkyu` |
| `WORKER_HALLUCINATION_FILTER` | 무음에서 지어낸 조각 거르기 (`0`이면 끔) | `1` |
| `WORKER_PRECISE_VAD` | 정밀 처리에서 말소리 구간만 받아쓰기 (`0`이면 전체) | `1` |
| `WORKER_PRECISE_VAD_THRESHOLD` | 정밀 처리 말소리 판정 기준 (Silero, 낮을수록 작은 말소리도 받아쓰지만 느려짐) | `0.3` |
| `WORKER_LIVE_NO_FALLBACK` | 실시간은 temperature fallback 없이 한 번만 받아쓰기 (`0`이면 fallback 켬) | `1` |
| `STREAM_VAD_SKIP` | 실시간 받아쓰기 전에 말소리를 확인해 없으면 건너뛰기 (`0`이면 끔, compose) | `1` |
| `UPLOAD_MAX_MB` | 파일 올리기 크기 상한(MB) | `2048` |
| `STREAM_RESUME_SEC` | 실시간 녹음이 끊긴 뒤 이어 붙이기를 기다리는 시간(초) | `120` |
| `STREAM_RECORD_RESUME_SEC` | 저전력 녹음이 끊긴 뒤 기다리는 시간(초) | `600` |
| `WORKER_VAD_NOISE` | 거르기용 VAD가 소리를 키울 때 잡음 바닥 상한 (작을수록 잡음을 말소리로 덜 봄) | `0.02` |
| `WORKER_HF_HOME` | 워커 모델 캐시 위치 (비우면 `~/.cache/huggingface`) | (없음) |

## `vn.sh` 명령어

```
./vn.sh start          워커 기동 → 이미지 빌드 → 컨테이너 기동 → cloudflared 터널 + 터널 감시 시작 (전체 스택. 비밀번호가 없으면 터널은 건너뜀)
./vn.sh start --local  위와 같지만 터널 없이 로컬에서만
./vn.sh stop           터널 감시·터널 종료 + 컨테이너 정지 + 워커 종료 (데이터는 유지)
./vn.sh restart        .env 등 설정 변경 반영 후 컨테이너 재기동 (+ 터널 확인·감시, --local이면 생략)
./vn.sh rebuild        소스(server/, Dockerfile, requirements.txt) 변경 반영 후 재빌드 + 재기동 (+ 터널 확인·감시)
./vn.sh status         워커 + 컨테이너 + 접속 주소(로컬·터널 URL) + 터널 감시 상태
./vn.sh logs           웹 서버 로그 팔로우
./vn.sh health         워커/웹 /health 확인 (로컬)
./vn.sh tunnel start|stop|restart|status|logs
                       터널만 관리. start는 죽어 있으면 새로 띄우고 감시를 켬, restart는 새 주소를 받음
./vn.sh url            현재 터널 HTTPS 주소만 출력
./vn.sh worker start|stop|restart|logs
./vn.sh manager start|stop|restart   설정 화면의 켜기·끄기를 맡는 관리 프로그램 (start·restart·rebuild가 함께 켬)
                       워커만 관리 (worker/ 코드 변경 시 restart)
```

`public/` 폴더(프론트엔드 HTML/JS)는 볼륨 마운트되어 있어서, 수정 후 `restart`/`rebuild` 없이
새로고침만 해도 바로 반영됩니다. `server/`나 `requirements.txt`를 바꾼 경우에는 `./vn.sh rebuild`가 필요합니다.

## 알아두면 좋은 것들

- **저장 용량**: 실시간 녹음은 무손실 wav(16kHz 모노)로 저장돼서 1시간에 약 115MB입니다.
- **폰에서 녹음할 때**: 녹음 중에는 화면이 꺼지지 않게 해둡니다(Wake Lock). 그래도 다른 앱으로
  전환하거나 화면을 직접 끄면 iOS/Android가 마이크를 멈출 수 있으니 화면을 켜둔 채로 쓰세요.

- **마이크 에코 캔슬링**: 스피커로 재생 중인 소리(라디오 등)까지 녹음해야 하는 용도라서,
  브라우저의 에코 캔슬링/잡음 억제를 꺼둔 상태로 마이크를 엽니다 (`public/index.html`의
  `getUserMedia` 호출 참고). 기본값(켜짐)이었다면 "내 스피커에서 나는 소리"로 인식해 지워버립니다.
- **무료 Cloudflare 터널**: 터널을 새로 띄울 때마다 주소가 바뀝니다. 고정 주소가 필요하면
  Cloudflare 계정에 터널을 등록하는 방식으로 바꿔야 합니다 (현재는 미지원).
- **터널 감시**: 터널을 켜면 감시도 같이 켜집니다. 30초마다 주소에 실제로 접속해 보고, 두 번 연속
  응답이 없으면(네트워크가 끊겼다 돌아온 경우 등) 터널을 새로 띄운 뒤 macOS 알림으로 새 주소를
  알려 줍니다. 웹 서버가 꺼져 있는 동안에는 건드리지 않고, 새 주소도 계속 응답이 없으면 간격을
  최대 10분까지 늘립니다. 기록은 `/tmp/vn_cf_watch.log`, 현재 주소는 `./vn.sh url`.
- **처리 중 컨테이너가 재시작되면**: 진행 중이던 작업은 끊기지만, 다음 기동 시 자동으로
  "실패" 상태로 전환되어 "다시 시도" 버튼이 뜹니다 (서버 쪽 원본 음성 파일은 보존됨). 저장만 해 둔 녹음("녹음됨")은 그대로이고,
  녹음 도중이었으면 받아 둔 소리까지 "녹음됨"으로 남습니다.
- **스피커로 튼 영상 받아쓰기**: 노트북 마이크로 스피커 소리를 받으면 여러 사람이 겹쳐 말하고 배경음이 섞인
  예능·드라마는 거의 알아듣지 못합니다(실제 시험 녹음 기준). 회의처럼 한 사람씩 말하는 소리가 훨씬 낫습니다.
- **Silero VAD 모델**: 워커가 처음 쓸 때 `data/worker/models/silero/silero_vad.onnx`(약 0.6MB)를 내려받습니다.
  내려받지 못하면 유튜브 끝인사 규칙만 씁니다.
- **이전 구성과 비교 (같은 시험 음성)**: 컨테이너 안 faster-whisper medium(CPU)은 3분 대화에 72초,
  CER 6.1% / 워커(mlx turbo, GPU)는 8초, CER 3.9%.
- `record_and_transcribe.py` — Docker 이전에 만든 macOS 전용(MLX, Apple Silicon GPU) 터미널
  스크립트입니다. 웹 버전과 별개로 남겨둔 것으로, 쓰려면 `python3 -m venv venv && source
  venv/bin/activate && pip install -r`가 필요한데 이 파일을 위한 requirements는 따로 없으니
  `sounddevice numpy soundfile mlx-whisper`를 직접 설치해야 합니다.

## 프로젝트 구조

```
voice-notes/
├── manager.py                # 설정 화면의 켜기·끄기를 맡는 관리 프로그램 (macOS에서 실행)
├── vn.sh                     # 운영 스크립트 (워커 + docker compose + cloudflared)
├── docker-compose.yml
├── Dockerfile
├── .env.example
├── server/                    # [Docker] 웹 서버
│   ├── app.py                 # FastAPI 백엔드 (업로드/저장/재시도/요약/화자 수 변경 API, 추론은 워커 호출)
│   ├── speakers.py            # 화자 정리 (대표 발언, 줄 나누기·합치기, 직접 정한 화자 이어 붙이기)
│   ├── summary.py             # 상세·간략 요약 만들기 (Ollama)
│   ├── sumdoc.py              # 요약 저장 형식, 복사·내보내기·게시용 글로 바꾸기
│   ├── publish.py             # 요약 게시 (PUBLISH_URL로 JSON 보내기)
│   ├── stream.py              # 실시간 세션 (받아쓰기 방식, 확정, 실시간 화자)
│   ├── glossary.py            # 용어집 (힌트 문자열, AI 갱신)
│   ├── glossary_fix.py        # 한글로 적힌 영어 용어 고치기 (GLOSSARY_FIX)
│   ├── suspect.py             # 잘못 받아썼을 수 있는 곳 찾기 (이상한 부분 표시)
│   ├── translate.py           # 실시간 번역 백엔드 (ollama, 바꿔 끼울 수 있게)
│   └── requirements.txt
├── worker/                    # [macOS 직접 실행] 추론 워커
│   ├── app.py                 # /transcribe, /regroup, /cluster, /embed, /partial, /vad, /langcheck, /speech, /llm, /progress/{job}, /health
│   ├── diarize.py             # 화자 분리 (CAM++/ECAPA 임베딩 + 군집화, 단어 단위 화자 매칭)
│   ├── hallucination.py       # 무음에서 지어낸 조각 거르기 (Silero VAD)
│   └── requirements.txt
├── bench/scripts/             # 정확도/속도/자원 측정 스크립트
├── public/
│   ├── index.html             # 프론트엔드 (새 녹음 / 회의 / 실시간 번역 / 용어집)
│   ├── speakers.js            # 화자 이름·줄 고르기·나누기, 소리 듣기와 재생 막대 (app.js보다 먼저 읽음)
│   ├── app.js
│   └── summary.js             # 간략·상세 탭, 요약 고치기·복사 (app.js 다음에 읽음)
├── data/                       # 런타임 생성, git 추적 안 함
│   ├── recordings/ transcripts/ summaries/ meta.json, glossary.json
│   ├── translations/           # 실시간 번역 녹음의 결과 (줄마다 원문·언어·번역, 번역 지연 통계)
│   └── worker/                 # 워커 로그/pid, 화자 모델 캐시
└── record_and_transcribe.py   # (레거시) macOS 전용 터미널 CLI
```

## API (참고용)

| | |
|---|---|
| `GET /health` | 헬스 체크 |
| `GET /api/recordings` | 녹음 목록 |
| `GET /api/recordings/{id}` | 녹음 상세 (전사/요약 포함) |
| `POST /api/glossary/terms/{term}/misheard` | 이 용어로 바꿀 잘못 받아쓴 표기 추가 (form: text) |
| `DELETE /api/glossary/terms/{term}/misheard/{text}` | 저장된 표기 지우기 |
| `GET /api/recordings/{id}/speakers` | 화자마다 말한 시간·대표 발언, 이름 추천 |
| `POST /api/recordings/{id}/speaker-name` | 화자 이름 붙이기 (form: speaker, name — 비우면 지움. 이미 있는 이름이면 `merge=true`일 때만 합침) |
| `POST /api/recordings/{id}/lines/speaker` | 여러 줄의 화자 바꾸기 (json: lines, speaker — 0이면 새 화자, name, rev) |
| `POST /api/recordings/{id}/lines/{i}/speaker` | 줄 하나의 화자 바꾸기 (form: speaker, 0이면 새 화자) |
| `POST /api/recordings/{id}/lines/{i}/split` | 줄 나누기 (json: at — 글자 자리, speaker·name — 뒷줄 화자, rev, `dry`면 나뉠 시각만) |
| `POST /api/recordings/{id}/lines/{i}/merge` | 아랫줄과 합치기 (json: rev) |
| `POST /api/recordings/{id}/undo` | 대화에서 마지막으로 바꾼 것 하나 되돌리기 (최근 10개) |
| `DELETE /api/recordings/{id}/audio` | 소리만 지우기 (되살릴 수 없음, localhost에서만). `dry=true`면 지우지 않고 크기만 |
| `GET /api/recordings/{id}/audio?start=&end=` | 그 구간의 소리만 wav로 (Range 지원, localhost에서만, 녹음 중에는 거절) |
| `GET /api/recordings/{id}/export?fmt=md\|txt` | 내보내기 (md: 제목·간략·상세 요약·대화 / txt: 대화만) |
| `POST /api/recordings/{id}/transcribe` | 텍스트로 만들기 (`recorded`일 때만). 선택: `langs`, `num_speakers` |
| `PUT /api/recordings/{id}/note` | 제목과 내용 (json: `title`, `note`. 보낸 것만 바꿈, 처리 중에도 됨) |
| `POST /api/recordings/{id}/summary?what=both\|detail\|brief` | 요약 만들기·다시 만들기 (상세와 간략 / 상세만 / 지금 상세에서 간략만). `local=true`면 이번만 Ollama로 |
| `POST /api/recordings/{id}/stop` | 텍스트 만들기(차례 기다림·화자 나누기·번역 포함)나 요약 멈추기. 정말 멈출 때까지 `GET`의 `stopping`이 참 |
| `GET·PUT /api/settings`, `POST /api/settings/reset` | 설정 보기·바꾸기·처음으로 (아래까지 모두 localhost에서만, `GET /api/settings`만 다른 기기에 요약 모델 이름을 알려 줌) |
| `GET /api/settings/server`, `POST …/server/{worker\|tunnel}/{start\|stop}` | 서버 상태 / 켜고 끄기 |
| `GET /api/settings/ai`, `POST·DELETE /api/settings/ai/{claude\|codex}`, `POST …/check` | 설치·로그인 여부 / 연결·끊기 / "안녕"으로 확인 |
| `GET /api/settings/ollama`, `GET …/size?name=`, `GET·POST·DELETE …/pull` | 깔린 모델 / 받을 크기와 남은 용량 / 받기 상태·받기·취소 |
| `GET /api/settings/models` | 하는 일별로 지금 쓰는 모델 |
| `POST /api/recordings` | 녹음 업로드 → 저장만. 선택: `num_speakers`, `stt_langs`, `title`, `note` |
| `POST /api/recordings/partial` | 실시간 미리보기용 끝부분 전사 (`tail_seconds`) |
| `POST /api/recordings/{id}/retry` | 실패한 녹음 재처리 |
| `POST /api/recordings/{id}/reprocess` | 끝난 녹음을 처음부터 다시 처리 (직전 결과 보관, 실시간 녹음 중이면 대기). `langs`: `ko` \| `ko,ja` \| `ko,ja,en` (비우면 지난번 선택) |
| `GET·POST /api/recordings/{id}/termcheck` | 용어집으로 바꿀 곳 미리 보기(저장 안 함) / 고른 것만 바꾸기 (`picks: [[줄, 원래 표기, 용어]]`) |
| `GET /api/recordings/{id}/suspects` | 이상해 보이는 곳 (심한 순, `top`은 처음에 보여 줄 수) |
| `POST /api/recordings/{id}/suspects/ok` | "괜찮음": 이 표시를 다시 보이지 않게 (form: key) |
| `PUT·DELETE /api/recordings/{id}/lines/{줄}/text` | 줄 글 직접 고치기 / 처음 글로 되돌리기 |
| `GET /api/recordings/{id}/summary/{brief\|detail}?fmt=plain\|md` | 요약 하나를 밖에 붙일 글로 (이름까지 입힘) |
| `GET·POST /api/recordings/{id}/publish` | 게시 미리 보기 / 미리 본 글을 한 번 보내기 (`kind`, `rev`) |
| `PUT /api/recordings/{id}/summary/{brief\|detail}` | 요약 직접 고치기 (문서를 통째로) |
| `POST /api/recordings/{id}/summary/{brief\|detail}/{undo\|first\|kept\|asis}` | 바로 전으로 / 처음 만든 요약으로 / 보관한 요약과 맞바꾸기 / 간략 그대로 두기 |
| `POST /api/recordings/{id}/restore` | 다시 처리하기 전 결과로 되돌리기 |
| `POST /api/recordings/{id}/speakers` | 녹음 후 화자 수 바꾸기 (`num_speakers`, 0이면 자동). 다시 받아쓰지 않음. `dry=true`면 바꾸지 않고 이어지지 않는 것만 셈 |
| `GET /api/recordings/{id}/translation` | 실시간 번역 녹음의 번역 결과 (번역 녹음이 아니면 404) |
| `GET /api/glossary`, `POST /api/glossary/terms`, `DELETE /api/glossary/terms/{term}` | 용어집 보기·추가·삭제 |
| `POST /api/recordings/{id}/glossary` | 이 녹음으로 용어집 AI 갱신 다시 돌리기 (API 키 필요) |
| `POST /api/uploads` | 파일 올리기 시작 (form: filename, size, num_speakers) → `upload_id`, `chunk_size` |
| `PUT /api/uploads/{uid}?offset=N` | 조각 올리기 (본문 = 파일 바이트, offset이 서버가 받은 크기와 다르면 409와 `received`) |
| `GET /api/uploads/{uid}` | 지금까지 받은 크기 (이어 올리기용) |
| `POST /api/uploads/{uid}/finish` | 다 올림 → 녹음 항목을 만들고 소리로 변환 (글은 만들지 않음) |
| `GET /api/stream/{id}` | 실시간·저전력 녹음이 끊긴 뒤 서버가 아직 기다리는지 (이어서 녹음용) |
| `GET /api/remote`, `PUT /api/remote/password` | 외부 주소·QR·비밀번호가 있는지 / 비밀번호 정하기 (localhost에서만) |
| `GET·POST /login`, `POST /logout` | 외부 주소로 연 기기의 로그인·로그아웃 |
| `POST /api/client-log` | 브라우저 진단 기록 `{page, events:[{ev, t, ...}]}` → `data/client_log.jsonl` |
| `WS /ws/stream` | 실시간 녹음. 브라우저→서버: int16 PCM(16kHz 모노) 바이너리, `{"type":"stop"}` / 서버→브라우저: `session`, `ack`, `update`(확정 줄·임시 텍스트), `final`, `state`(받아쓰는 중/조용함). 재연결: `?resume=<id>` (페이지를 다시 불러왔으면 `&reload=1`), 저전력: `?mode=record` |
