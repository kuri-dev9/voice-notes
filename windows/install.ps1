# voice-notes 설치 (Windows 10/11 x64). PC를 살펴보고 없는 것만 받아 설치하고 켠다. 관리자 권한은 필요 없다.
#   한 줄로:        irm https://raw.githubusercontent.com/kuri-dev9/voice-notes/main/windows/install.ps1 | iex
#   준비 상태만:    & ([scriptblock]::Create((irm https://raw.githubusercontent.com/kuri-dev9/voice-notes/main/windows/install.ps1))) -Check   (아무것도 바꾸지 않는다)
#   받은 폴더에서:  windows\install.cmd   (그 폴더에 설치한다. -Check 도 된다)
#   다른 브랜치:    -Branch 이름 이나 $env:VN_BRANCH (커밋 해시도 된다). 정하지 않으면 main
# 다시 실행해도 된다: 있는 것은 건너뛰고 끊긴 곳부터 이어서 한다. .env와 data 폴더는 덮어쓰지 않는다.
# 받는 것은 모두 설치 폴더 안에 둔다 (Ollama만 따로 설치된다). Windows에 든 PowerShell 5.1로 돈다.
# 주의: 변수 바로 뒤에 한글이 오면 변수 이름으로 읽힌다. ${이름}으로 적는다. 이 파일은 BOM 없는 UTF-8이어야 한다.
param([switch]$Check, [switch]$Yes, [switch]$NoLlm, [switch]$Cpu, [switch]$NoStart, [switch]$Here, [string]$Dir, [string]$Model, [string]$Branch)

function Install-VoiceNotes {
    param([bool]$Check, [bool]$Yes, [bool]$NoLlm, [bool]$Cpu, [bool]$NoStart, [bool]$Here, [string]$Dir, [string]$Model, [string]$Branch)
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

    if (-not $Branch) { $Branch = if ($env:VN_BRANCH) { $env:VN_BRANCH } else { 'main' } }
    if ($Branch -notmatch '^[\w./-]+$') { throw "브랜치 이름이 올바르지 않아요: $Branch" }
    $CodeUrl = "https://github.com/kuri-dev9/voice-notes/archive/$Branch.zip"
    $Uv = @{ Url = 'https://github.com/astral-sh/uv/releases/download/0.14.0/uv-x86_64-pc-windows-msvc.zip'; Sha = '4599e5fcab7f4eb1c1524c2ead0a95f825971b5d32015cdc22477193b4b7e27f' }
    $Cf = @{ Url = 'https://github.com/cloudflare/cloudflared/releases/download/2026.12.2/cloudflared-windows-amd64.exe'; Sha = '6957105acaf646bd45a85f651057bde93738a7124dc41d6324f8abfe530a7264' }
    $OllamaSetup = @{ Url = 'https://github.com/ollama/ollama/releases/download/v0.40.26/OllamaSetup.exe'; Sha = 'c9863bd8abebee1edc956b10513ee80e553e8a9e23c23b3b2ba342e9d4ffcd66' }
    $Campp = @{ Url = 'https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx'
        File = 'data\worker\models\spk\3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx'; Sha = '53cab20ba8f2eb2f6e2d89ecc18e88ef3222169b61b4419cbc13666744a4574b' }
    $Vad = @{ Url = 'https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx'
        File = 'data\worker\models\silero\silero_vad.onnx'; Sha = '9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6' }
    $Whisper = @{
        'tiny'           = @{ MB = 78; Repo = 'Systran/faster-whisper-tiny'; Rev = 'd90ca5fe260221311c53c58e660288d3deb8d356'; Sha = 'dcb76c6586fc06cbdac6dd21f14cfd129cc4cdd9dce19bf4ffa62e59cbe6e6d1'; Files = @('config.json', 'tokenizer.json', 'vocabulary.txt') }
        'base'           = @{ MB = 148; Repo = 'Systran/faster-whisper-base'; Rev = 'ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66'; Sha = 'd01c3014881c9c6f3133c182f3d2887eb6ca1c789a7538c5c007196857a0a6a9'; Files = @('config.json', 'tokenizer.json', 'vocabulary.txt') }
        'small'          = @{ MB = 486; Repo = 'Systran/faster-whisper-small'; Rev = '536b0662742c02347bc0e980a01041f333bce120'; Sha = '3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671'; Files = @('config.json', 'tokenizer.json', 'vocabulary.txt') }
        'large-v3-turbo' = @{ MB = 1621; Repo = 'mobiuslabsgmbh/faster-whisper-large-v3-turbo'; Rev = '0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf'; Sha = 'e76620f83d5f5b69efd3d87e3dc180c1bd21df9fbebacfd4335e5e1efcc018da'; Files = @('config.json', 'preprocessor_config.json', 'tokenizer.json', 'vocabulary.json') }
    }
    $Utf8 = New-Object Text.UTF8Encoding $false

    function Say([string]$t = '', [string]$color = '') { if ($color) { Write-Host $t -ForegroundColor $color } else { Write-Host $t } }
    function Step([string]$t) { Say; Say "== $t" 'Cyan' }
    function Size([double]$mb) { if ($mb -ge 1000) { return ('{0:0.0}GB' -f ($mb / 1000)) } else { return ('{0:0}MB' -f $mb) } }
    function In-Dir([string]$rel) { return (Join-Path $Dir $rel) }
    function Run([string]$exe) {
        & $exe @args
        if ($LASTEXITCODE -ne 0) { throw "$(Split-Path $exe -Leaf) 실행이 실패했어요 (코드 $LASTEXITCODE)" }
    }
    function Answers([string]$url) {
        try { return (Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 3).Content } catch { return $null }
    }
    # 받던 것이 있으면 이어서 받고, 해시가 맞을 때만 제자리에 놓는다. curl.exe에는 영문 파일 이름만 넘긴다 (한글 경로를 못 읽을 수 있다)
    function Get-File([string]$url, [string]$path, [string]$sha) {
        if (Test-Path -LiteralPath $path) { return }
        $folder = Split-Path $path; $name = Split-Path $path -Leaf; $part = "$name.part"
        New-Item -ItemType Directory -Force -Path $folder | Out-Null
        Push-Location -LiteralPath $folder
        try {
            for ($i = 1; $i -le 4; $i++) {
                if ($sha -and (Test-Path -LiteralPath $part) -and ((Get-FileHash -LiteralPath $part -Algorithm SHA256).Hash -eq $sha)) { break }
                & "$env:SystemRoot\System32\curl.exe" --location --fail --retry 5 --retry-delay 3 --connect-timeout 20 --progress-bar --continue-at - --output $part $url
                $code = $LASTEXITCODE
                if ($code -eq 0) {
                    if (-not $sha -or (Get-FileHash -LiteralPath $part -Algorithm SHA256).Hash -eq $sha) { break }
                    Remove-Item -LiteralPath $part -Force
                    Say "  받은 파일이 원본과 달라 처음부터 다시 받아요: $name"
                }
                elseif ($code -eq 22 -or $code -eq 33) { Remove-Item -LiteralPath $part -Force -ErrorAction SilentlyContinue }   # 이어 받을 수 없다
                if ($i -eq 4) { throw "$name 을 받지 못했어요 (curl $code). 인터넷을 확인한 뒤 같은 명령을 다시 실행하면 이어서 받아요" }
                Start-Sleep -Seconds 3
            }
            Move-Item -LiteralPath $part -Destination $name -Force
        }
        finally { Pop-Location }
    }
    function Whisper-Ready([string]$m) {
        foreach ($f in @('model.bin') + $Whisper[$m].Files) { if (-not (Test-Path -LiteralPath (In-Dir "data\worker\models\whisper\$m\$f"))) { return $false } }
        return $true
    }
    function Get-Whisper([string]$m) {
        $w = $Whisper[$m]; $base = "https://huggingface.co/$($w.Repo)/resolve/$($w.Rev)"
        foreach ($f in $w.Files) { Get-File "$base/$f" (In-Dir "data\worker\models\whisper\$m\$f") '' }
        Get-File "$base/model.bin" (In-Dir "data\worker\models\whisper\$m\model.bin") $w.Sha
    }
    function Find-Python {
        $all = @(Get-ChildItem -Path (In-Dir 'tools\python') -Directory -Filter 'cpython-3.13.*' -ErrorAction SilentlyContinue | Where-Object { Test-Path -LiteralPath (Join-Path $_.FullName 'python.exe') })
        if ($all.Count) { return (Join-Path ($all | Sort-Object { [version](($_.Name -split '-')[1]) } | Select-Object -Last 1).FullName 'python.exe') }
        return $null
    }
    function Pack-Stamp([bool]$gpu) {
        # 줄바꿈이 달라도(git의 CRLF) 같은 값이 되게 글로 읽어 견준다
        $t = ''
        foreach ($f in @('windows\requirements.txt') + $(if ($gpu) { @('windows\requirements-gpu.txt') } else { @() })) {
            $p = In-Dir $f
            if (-not (Test-Path -LiteralPath $p)) { return '' }
            $t += [IO.File]::ReadAllText($p).Replace("`r", '')
        }
        $h = [Security.Cryptography.SHA256]::Create()
        return ([BitConverter]::ToString($h.ComputeHash([Text.Encoding]::UTF8.GetBytes($t)))).Replace('-', '')
    }
    function Env-Value([string]$key, [string]$default) {
        $f = In-Dir '.env'
        if (Test-Path -LiteralPath $f) {
            foreach ($ln in [IO.File]::ReadAllLines($f)) { if ($ln -match "^\s*$key\s*=\s*([^#\s]+)") { return $Matches[1].Trim('"', "'") } }
        }
        return $default
    }
    function Find-Ollama {
        $c = Get-Command ollama.exe -ErrorAction SilentlyContinue
        if ($c) { return $c.Source }
        $p = Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe'
        if (Test-Path -LiteralPath $p) { return $p }
        return $null
    }
    function Gemma-Ready {
        $tags = Answers 'http://127.0.0.1:11434/api/tags'
        if ($tags) { return $tags.Contains("`"$Gemma`"") }
        $root = if ($env:OLLAMA_MODELS) { $env:OLLAMA_MODELS } else { Join-Path $env:USERPROFILE '.ollama\models' }
        $name, $tag = $Gemma -split ':', 2
        if (-not $tag) { $tag = 'latest' }
        return (Test-Path -LiteralPath (Join-Path $root "manifests\registry.ollama.ai\library\$name\$tag"))
    }
    # 이 설치 폴더의 Python으로 도는 프로그램 (서버, 워커, 트레이 앱, cloudflared)
    function Ours {
        $tools = (In-Dir 'tools') + '\'
        return @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($tools, [StringComparison]::OrdinalIgnoreCase) })
    }

    # ---------- 살펴보기 ----------
    $arch = if ($env:PROCESSOR_ARCHITEW6432) { $env:PROCESSOR_ARCHITEW6432 } else { $env:PROCESSOR_ARCHITECTURE }
    $os = [Environment]::OSVersion.Version
    if ($arch -ne 'AMD64' -or $os.Major -lt 10) { throw "Windows 10이나 11의 64비트(x64) PC에서만 설치할 수 있어요 (이 PC: Windows $($os.Major), $arch)" }
    if (-not (Test-Path "$env:SystemRoot\System32\curl.exe")) { throw 'Windows 업데이트가 필요해요 (Windows 10 버전 1803 이상)' }
    if ($Model -and -not $Whisper.ContainsKey($Model)) { throw "모르는 모델이에요: $Model" }

    if (-not $Dir) { $Dir = if ($Here) { (Get-Location).ProviderPath } else { Join-Path $env:LOCALAPPDATA 'VoiceNotes' } }
    $Dir = [IO.Path]::GetFullPath($Dir).TrimEnd('\')
    $hasCode = Test-Path -LiteralPath (In-Dir 'windows\vn.py')
    if ($Here -and -not $hasCode) { throw '이 폴더에는 voice-notes 프로그램이 없어요. 압축을 푼 폴더에서 windows\install.cmd를 실행해 주세요' }
    if (-not $hasCode -and (Test-Path -LiteralPath $Dir) -and -not (Test-Path -LiteralPath (In-Dir 'tools')) -and @(Get-ChildItem -LiteralPath $Dir -Force).Count) {
        throw "설치 폴더에 다른 파일이 있어 멈췄어요: $Dir"
    }
    $keepCode = $Here -or (Test-Path -LiteralPath (In-Dir '.git'))   # 직접 받은 폴더의 프로그램은 바꾸지 않는다

    $pc = Get-CimInstance Win32_ComputerSystem
    $mem = [math]::Round($pc.TotalPhysicalMemory / 1GB)
    $cores = [Environment]::ProcessorCount
    $free = [math]::Floor((New-Object IO.DriveInfo ([IO.Path]::GetPathRoot($Dir))).AvailableFreeSpace / 1MB)

    $gpu = $null; $gpuWhy = $null
    $smi = "$env:SystemRoot\System32\nvidia-smi.exe"
    if (-not $Cpu -and (Test-Path $smi)) {
        try {
            $ErrorActionPreference = 'Continue'
            $row = @(& $smi --query-gpu=name,memory.total,driver_version --format=csv,noheader,nounits 2>$null)[0]
            $ErrorActionPreference = 'Stop'
            $name, $vram, $driver = "$row" -split '\s*,\s*'
            if ($vram -match '^\d+$') {
                if ([double](($driver -split '\.')[0]) -lt 528) { $gpuWhy = "그래픽카드 드라이버(${driver})가 오래돼 CPU로 해요. 드라이버를 새로 깔고 다시 설치하면 빨라져요" }
                elseif ([int]$vram -lt 3500) { $gpuWhy = "그래픽카드 메모리(${vram}MB)가 작아 CPU로 해요" }
                else { $gpu = @{ Name = $name; MB = [int]$vram } }
            }
        }
        catch { $gpuWhy = '그래픽카드를 확인하지 못해 CPU로 해요' }
        finally { $ErrorActionPreference = 'Stop' }
    }
    $useGpu = [bool]$gpu
    # 앞서 설치할 때 그래픽카드로 안 됐으면 까닭이 적혀 있다. 다시 시험해 본다
    $small = if ($mem -lt 8 -or $cores -le 4) { 'base' } else { 'small' }
    $stt = if ($Model) { $Model } elseif ($useGpu) { 'large-v3-turbo' } else { $small }
    $Gemma = Env-Value 'OLLAMA_MODEL' 'gemma4:12b'
    $ports = @((Env-Value 'VOICE_NOTES_PORT' '8095'), (Env-Value 'WORKER_PORT' '8096'), (Env-Value 'MANAGER_PORT' '8094'))

    Say; Say 'Voice Notes 설치 (Windows)' 'Cyan'
    Say "이 PC: 메모리 ${mem}GB, CPU 스레드 ${cores}개, 남은 용량 $(Size $free)"
    if ($gpu) { Say "그래픽카드: $($gpu.Name) ($(Size $gpu.MB))" } elseif ($gpuWhy) { Say $gpuWhy } else { Say '그래픽카드: 받아쓰기에 쓸 수 있는 NVIDIA 그래픽카드가 없어 CPU로 해요' }
    Say "설치 폴더: $Dir"; Say

    $python = Find-Python
    $stampFile = In-Dir 'tools\.packages'
    $stamp = if (Test-Path -LiteralPath $stampFile) { [IO.File]::ReadAllText($stampFile) } else { '' }
    $packs = $python -and $stamp -and ($stamp -eq (Pack-Stamp $useGpu))
    $ollama = Find-Ollama
    $gemmaOk = Gemma-Ready
    # 이름, 받는 크기(MB), 다 풀었을 때(MB), 있나, 요약·번역용인가
    $parts = @(
        @('프로그램', 3, 5, ($hasCode -and $keepCode), $false),
        @('Python과 실행 도구', 95, 230, [bool]($python -and (Test-Path -LiteralPath (In-Dir 'tools\cloudflared.exe'))), $false),
        @('받아쓰기·화자 구분 패키지', 214, 800, [bool]$packs, $false)
    )
    if ($useGpu) { $parts += , @('그래픽카드용 패키지 (NVIDIA)', 1323, 2400, [bool]$packs, $false) }
    $parts += , @("받아쓰기 모델 ($stt)", $Whisper[$stt].MB, $Whisper[$stt].MB, (Whisper-Ready $stt), $false)
    $parts += , @('화자·말소리 모델', 29, 29, ((Test-Path -LiteralPath (In-Dir $Campp.File)) -and (Test-Path -LiteralPath (In-Dir $Vad.File))), $false)
    if (-not $NoLlm) {
        $parts += , @('Ollama (요약·번역)', 2109, 5000, [bool]$ollama, $true)
        $parts += , @("$Gemma 모델 (요약·번역)", 7700, 7700, $gemmaOk, $true)
    }
    $get = 0; $use = 0; $getLlm = 0; $useLlm = 0
    foreach ($p in $parts) {
        if ($p[3]) { Say "  있음   $($p[0])" 'DarkGray' }
        else {
            Say "  없음   $($p[0])  약 $(Size $p[1])"
            if ($p[4]) { $getLlm += $p[1]; $useLlm += $p[1] + $p[2] } else { $get += $p[1]; $use += $p[2] + $(if ($p[1] -ne $p[2]) { $p[1] } else { 0 }) }
        }
    }
    # 모델은 받는 자리에 그대로 남으므로 한 번만 센다
    if ($getLlm -ge 7700) { $useLlm -= 7700 }

    Say
    if ($useGpu) { Say "받아쓰기: 그래픽카드로 $stt 모델을 써요. 녹음하면서 글이 나올 만한 사양이에요 (어림)." }
    else {
        Say "받아쓰기: CPU로 $stt 모델을 써요. 그래픽카드로 하는 것보다 느리고 덜 정확해요."
        Say '  실시간은 늦을 수 있어요. 녹음만 하고(녹음 방식에서 "저전력") 끝난 뒤 글로 만드는 걸 추천해요.' 'Yellow'
    }
    $llmHard = -not $NoLlm -and $mem -lt 16 -and -not ($gpu -and $gpu.MB -ge 10000)
    if ($llmHard) { Say "요약·번역: 메모리가 ${mem}GB라 $Gemma 모델이 아주 느리거나 돌지 않을 수 있어요. 빼고 설치하는 걸 추천해요." 'Yellow' }
    elseif (-not $NoLlm -and -not ($gpu -and $gpu.MB -ge 10000)) { Say "요약·번역: 되지만 느릴 수 있어요 ($Gemma 모델은 그래픽카드 메모리가 10GB는 있어야 빨라요)." }

    $bad = @()
    $mine = @(Ours | ForEach-Object { [int]$_.ProcessId })
    foreach ($p in $ports) {
        foreach ($c in @(Get-NetTCPConnection -State Listen -LocalPort ([int]$p) -ErrorAction SilentlyContinue)) {
            if ($mine -notcontains [int]$c.OwningProcess -and $bad -notcontains $p) { $bad += $p }
        }
    }
    if ($bad.Count) { Say "포트 $($bad -join ', ')을(를) 다른 프로그램이 쓰고 있어요. 그 프로그램을 끄거나, .env에서 포트를 바꿔 주세요." 'Yellow' }

    if ($Check) {
        Say
        if ($get + $getLlm -le 3) { Say '결과: 모두 준비돼 있어요.' }
        else { Say "결과: 없는 것을 모두 받으면 약 $(Size ($get + $getLlm)), 필요한 빈 공간은 약 $(Size ($use + $useLlm))예요$(if ($getLlm) { " (요약·번역을 빼면 $(Size $get), $(Size $use))" })." }
        if ($free -lt $use) { Say '남은 용량이 모자라요.' 'Yellow' }
        Say '아무것도 바꾸지 않았어요.'
        return
    }
    if ($bad.Count) { throw '포트를 쓸 수 없어 설치하지 않았어요. 바뀐 것은 없어요' }

    # ---------- 한 번만 묻는다 ----------
    $llm = -not $NoLlm
    if (-not $Yes) {
        Say
        if ($llm -and $getLlm) {
            Say "  1) 모두 설치          약 $(Size ($get + $getLlm)) 받음, 빈 공간 약 $(Size ($use + $useLlm)) 필요"
            Say "  2) 요약·번역 빼고     약 $(Size $get) 받음, 빈 공간 약 $(Size $use) 필요$(if ($llmHard) { ' (추천)' })"
            Say '  3) 설치하지 않음'
            Say '이미 있는 프로그램과 .env, data 폴더는 바꾸지 않아요. Voice Notes가 켜져 있으면 껐다가 다시 켜요. 요약·번역은 나중에 이 명령을 다시 실행해 넣을 수 있어요.'
            $a = (Read-Host '번호를 고르세요').Trim()
            if ($a -eq '2') { $llm = $false } elseif ($a -ne '1') { Say '설치하지 않았어요. 바뀐 것은 없어요.'; return }
        }
        else {
            Say "약 $(Size $get)를 받아요. .env와 data 폴더는 바꾸지 않아요. Voice Notes가 켜져 있으면 껐다가 다시 켜요."
            $a = (Read-Host '설치할까요? [y/N]').Trim()
            if (@('y', 'yes', '네', '예', 'ㅛ') -notcontains $a.ToLower()) { Say '설치하지 않았어요. 바뀐 것은 없어요.'; return }
        }
    }
    $needRoom = $use + $(if ($llm) { $useLlm } else { 0 })
    if ($free -lt $needRoom) { throw "남은 용량이 모자라요: $(Size $needRoom) 필요, $(Size $free) 남음" }

    # ---------- 켜져 있으면 끈다 ----------
    New-Item -ItemType Directory -Force -Path (In-Dir 'tools'), (In-Dir 'data\worker') | Out-Null
    $env:PYTHONUTF8 = '1'
    if ($python -and $hasCode -and $stamp) {
        $env:PATH = "$(In-Dir 'tools');$env:PATH"
        $doing = (& $python (In-Dir 'windows\vn.py') busy | Out-String).Trim()
        if ($doing) { throw "지금 끄면 끊기는 일이 있어 멈췄어요. 끝난 뒤 다시 실행해 주세요 (녹음 중이거나 글·요약을 만드는 중)" }
        if (@(Ours).Count) { Step '켜져 있는 Voice Notes를 끄는 중'; & $python (In-Dir 'windows\vn.py') stop | Out-Null }
    }
    foreach ($p in Ours) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }

    # ---------- 받기 ----------
    if (-not $keepCode) {
        Step '프로그램'
        $tmp = In-Dir 'tools\code'
        if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Recurse -Force }
        New-Item -ItemType Directory -Force -Path $tmp | Out-Null
        $zip = In-Dir 'tools\code.zip'
        foreach ($f in $zip, "$zip.part") { if (Test-Path -LiteralPath $f) { Remove-Item -LiteralPath $f -Force } }   # 늘 지금 것으로
        Get-File $CodeUrl $zip ''
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        [IO.Compression.ZipFile]::ExtractToDirectory($zip, $tmp)
        Remove-Item -LiteralPath $zip -Force
        $src = @(Get-ChildItem -LiteralPath $tmp -Directory)[0].FullName
        if (-not (Test-Path -LiteralPath (Join-Path $src 'windows\vn.py'))) { throw '받은 프로그램이 온전하지 않아요. 다시 실행해 주세요' }
        # 프로그램 폴더만 새것으로 바꾼다. .env, data, tools는 건드리지 않는다
        foreach ($d in 'server', 'worker', 'windows', 'public') {
            if (Test-Path -LiteralPath (In-Dir $d)) { Remove-Item -LiteralPath (In-Dir $d) -Recurse -Force }
            Copy-Item -LiteralPath (Join-Path $src $d) -Destination (In-Dir $d) -Recurse -Force
        }
        # 맥에서만 쓰는 것은 넣지 않는다
        foreach ($f in 'worker\apple_stt', 'worker\apple_mt', 'worker\engine_mlx.py', 'worker\requirements.txt') {
            if (Test-Path -LiteralPath (In-Dir $f)) { Remove-Item -LiteralPath (In-Dir $f) -Recurse -Force }
        }
        foreach ($f in 'manager.py', 'docker-compose.yml') { Copy-Item -LiteralPath (Join-Path $src $f) -Destination (In-Dir $f) -Force }
        Remove-Item -LiteralPath $tmp -Recurse -Force
        Say '넣었어요.'
    }
    if (-not (Test-Path -LiteralPath (In-Dir '.env'))) { Copy-Item -LiteralPath (In-Dir 'windows\env.example') -Destination (In-Dir '.env') }

    Step 'Python과 실행 도구'
    $uvExe = In-Dir 'tools\uv.exe'
    if (-not (Test-Path -LiteralPath $uvExe)) {
        $zip = In-Dir 'tools\uv.zip'; $tmp = In-Dir 'tools\uv-new'
        Get-File $Uv.Url $zip $Uv.Sha
        if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Recurse -Force }
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        [IO.Compression.ZipFile]::ExtractToDirectory($zip, $tmp)
        Move-Item -LiteralPath (Get-ChildItem -LiteralPath $tmp -Recurse -Filter uv.exe | Select-Object -First 1).FullName -Destination $uvExe
        Remove-Item -LiteralPath $tmp -Recurse -Force; Remove-Item -LiteralPath $zip -Force
    }
    Get-File $Cf.Url (In-Dir 'tools\cloudflared.exe') $Cf.Sha
    # PC에 깔린 Python이나 uv의 설정은 쓰지도 바꾸지도 않는다
    $env:UV_CACHE_DIR = In-Dir 'tools\cache'; $env:UV_PYTHON_INSTALL_DIR = In-Dir 'tools\python'; $env:UV_NO_CONFIG = '1'; $env:UV_HTTP_TIMEOUT = '600'
    if (-not $python) {
        Run $uvExe python install 3.13 --no-bin --no-registry
        $python = Find-Python
        $stamp = ''
        if (-not $python) { throw 'Python을 설치하지 못했어요' }
    }
    Say '준비됐어요.'

    Step '패키지'
    $packs = $stamp -and ($stamp -eq (Pack-Stamp $useGpu))   # 프로그램이 새것으로 바뀌었으면 목록도 바뀌었을 수 있다
    if ($packs) { Say '이미 있어요.' }
    else {
        $req = @('-r', (In-Dir 'windows\requirements.txt'))
        if ($useGpu) { $req += @('-r', (In-Dir 'windows\requirements-gpu.txt')) }
        # 끊기면 다시 실행했을 때 받은 패키지(tools\cache)부터 이어서 한다
        Run $uvExe pip install --python $python --break-system-packages --require-hashes --only-binary ':all:' --link-mode copy @req
        [IO.File]::WriteAllText($stampFile, (Pack-Stamp $useGpu), $Utf8)
        Remove-Item -LiteralPath $env:UV_CACHE_DIR -Recurse -Force -ErrorAction SilentlyContinue
    }
    $env:PATH = "$(In-Dir 'tools');$env:PATH"
    Push-Location -LiteralPath $Dir
    try {
        if (-not (Test-Path -LiteralPath (In-Dir 'tools\ffmpeg.exe'))) {
            Run $python -c "import imageio_ffmpeg, shutil; shutil.copyfile(imageio_ffmpeg.get_ffmpeg_exe(), 'tools/ffmpeg.exe')"
        }

        Step "받아쓰기 모델 ($stt)"
        Get-Whisper $stt
        Get-File $Campp.Url (In-Dir $Campp.File) $Campp.Sha
        Get-File $Vad.Url (In-Dir $Vad.File) $Vad.Sha
        $conf = In-Dir 'data\worker\engine.json'
        function Keep-Engine($m, $d, $why) { [IO.File]::WriteAllText($conf, (@{ model = $m; device = $d; why = $why } | ConvertTo-Json -Compress), $Utf8) }
        $trying = In-Dir 'data\worker\gpu.trying'
        if (Test-Path -LiteralPath $trying) { Remove-Item -LiteralPath $trying -Force }
        if ($useGpu) {
            Say '그래픽카드로 되는지 확인하는 중 (처음에는 1분쯤 걸려요)...'
            Keep-Engine $stt 'cuda' $null
            & $python -m worker.engine_faster
            if ($LASTEXITCODE -ne 0) {
                if (Test-Path -LiteralPath $trying) { Remove-Item -LiteralPath $trying -Force }
                Say "그래픽카드로 켜지지 않아 CPU로 할게요. $small 모델을 받아요." 'Yellow'
                Get-Whisper $small
                Keep-Engine $small 'cpu' '그래픽카드를 쓰지 못해 CPU로 해요'
                $useGpu = $false
            }
        }
        else { Keep-Engine $stt 'cpu' $gpuWhy }
        Say '준비됐어요.'

        # ---------- 요약·번역 ----------
        $later = @()
        if ($llm) {
            Step "요약·번역 ($Gemma)"
            try {
                if (-not $ollama) {
                    $setup = In-Dir 'tools\OllamaSetup.exe'
                    Get-File $OllamaSetup.Url $setup $OllamaSetup.Sha
                    Say 'Ollama를 설치하는 중...'
                    $r = Start-Process -FilePath $setup -ArgumentList '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART' -Wait -PassThru
                    $ollama = Find-Ollama
                    if (-not $ollama) { throw "Ollama가 설치되지 않았어요 (코드 $($r.ExitCode))" }
                    Remove-Item -LiteralPath $setup -Force -ErrorAction SilentlyContinue
                }
                for ($i = 0; $i -lt 30 -and -not (Answers 'http://127.0.0.1:11434/api/version'); $i++) {
                    if ($i -eq 5) { Start-Process -FilePath $ollama -ArgumentList 'serve' -WindowStyle Hidden }
                    Start-Sleep -Seconds 1
                }
                if (-not (Gemma-Ready)) { Run $ollama pull $Gemma }
                Say '준비됐어요.'
            }
            catch {
                $llm = $false
                $later += "요약·번역은 준비하지 못했어요 ($($_.Exception.Message)). 같은 설치 명령을 다시 실행하면 이어서 해요."
            }
        }
        [IO.File]::WriteAllText((In-Dir 'data\win.json'), (@{ llm = $llm } | ConvertTo-Json -Compress), $Utf8)
        & $python (In-Dir 'windows\vn.py') secure

        # ---------- 시작 메뉴 ----------
        Step '시작 메뉴'
        $pythonw = Join-Path (Split-Path $python) 'pythonw.exe'
        $tray = "`"$(In-Dir 'windows\tray.py')`""
        $lnk = Join-Path ([Environment]::GetFolderPath('Programs')) 'Voice Notes.lnk'
        # WScript.Shell은 Windows의 언어가 한국어가 아니면 한글 경로를 망가뜨려서 유니코드 쪽을 직접 부른다
        if (-not ('VnLink' -as [type])) {
            Add-Type -TypeDefinition @'
using System; using System.Runtime.InteropServices; using System.Runtime.InteropServices.ComTypes; using System.Text;
[ComImport, Guid("00021401-0000-0000-C000-000000000046")] class VnShellLink { }
[ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("000214F9-0000-0000-C000-000000000046")]
interface IVnShellLinkW {
  void GetPath([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder f, int n, IntPtr d, uint g);
  void GetIDList(out IntPtr p); void SetIDList(IntPtr p);
  void GetDescription([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder s, int n); void SetDescription([MarshalAs(UnmanagedType.LPWStr)] string s);
  void GetWorkingDirectory([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder s, int n); void SetWorkingDirectory([MarshalAs(UnmanagedType.LPWStr)] string s);
  void GetArguments([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder s, int n); void SetArguments([MarshalAs(UnmanagedType.LPWStr)] string s);
  void GetHotkey(out short k); void SetHotkey(short k); void GetShowCmd(out int c); void SetShowCmd(int c);
  void GetIconLocation([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder s, int n, out int i); void SetIconLocation([MarshalAs(UnmanagedType.LPWStr)] string s, int i);
  void SetRelativePath([MarshalAs(UnmanagedType.LPWStr)] string s, uint r); void Resolve(IntPtr h, uint f); void SetPath([MarshalAs(UnmanagedType.LPWStr)] string s);
}
public static class VnLink {
  public static void Save(string lnk, string exe, string args, string dir, string icon) {
    var l = (IVnShellLinkW)new VnShellLink();
    l.SetPath(exe); l.SetArguments(args); l.SetWorkingDirectory(dir); l.SetIconLocation(icon, 0); l.SetDescription("Voice Notes");
    ((IPersistFile)l).Save(lnk, true);
  }
  public static string Target(string lnk) {
    var l = (IVnShellLinkW)new VnShellLink(); ((IPersistFile)l).Load(lnk, 0);
    var s = new StringBuilder(1024); l.GetPath(s, s.Capacity, IntPtr.Zero, 4); return s.ToString();
  }
}
'@
        }
        [VnLink]::Save($lnk, $pythonw, "$tray --open", $Dir, (In-Dir 'windows\icon.ico'))
        Say '시작 메뉴에 "Voice Notes"를 넣었어요.'
    }
    finally { Pop-Location }

    if (-not $NoStart) { Start-Process -FilePath $pythonw -ArgumentList "$tray --open" -WorkingDirectory $Dir }
    Say; Say "설치가 끝났어요$(if (-not $NoStart) { '. 곧 웹페이지가 열려요' }): http://localhost:$($ports[0])" 'Green'
    Say '- 작업 표시줄 오른쪽 아래의 말풍선 아이콘에서 켜고 끄고, 휴대폰 QR도 볼 수 있어요. 안 보이면 ^ 를 눌러 보세요.'
    Say '- PC를 다시 켰을 때는 시작 메뉴에서 "Voice Notes"를 열어요. 아이콘 메뉴의 "PC를 켤 때 자동 실행"을 켜 두면 저절로 돼요.'
    Say '- 처음 녹음할 때 브라우저가 마이크를 물으면 [허용]을 눌러 주세요.'
    Say '- 휴대폰은 아이콘 메뉴의 [휴대폰에서 접속]으로 열어요. 처음에는 비밀번호를 먼저 정해요.'
    foreach ($t in $later) { Say "- $t" 'Yellow' }
}

$global:VnExit = 0
try { Install-VoiceNotes -Check $Check -Yes $Yes -NoLlm $NoLlm -Cpu $Cpu -NoStart $NoStart -Here $Here -Dir $Dir -Model $Model -Branch $Branch }
catch {
    $global:VnExit = 1
    Write-Host ''
    Write-Host "설치하지 못했어요: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host '같은 명령을 다시 실행하면 끊긴 곳부터 이어서 해요.'
    if ($env:CI) { Write-Host $_.ScriptStackTrace }
}
