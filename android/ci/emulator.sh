#!/usr/bin/env bash
# 에뮬레이터에서 단추로 시작하고, 화면을 끄고 1분 뒤 켜서 단추로 멈춘다. 이어서 녹음 중에 앱을 죽이고 다시 열어 소리가 살아나는지 본다.
# 에뮬레이터의 마이크는 진짜 소리가 아니므로 소리의 내용은 보지 않는다.
set -euo pipefail
apk=$1; out=$2; P=app.voicenotes.rectest
mkdir -p "$out"
shot() { adb exec-out screencap -p > "$out/$1.png"; }
tap() {   # 글자로 단추를 찾아 누른다
  for _ in 1 2 3 4 5 6; do
    adb shell uiautomator dump /sdcard/ui.xml >/dev/null 2>&1 || true
    xy=$(adb shell cat /sdcard/ui.xml | python3 -c '
import re,sys
m=re.search(r"text=\"%s\"[^>]*bounds=\"\[(\d+),(\d+)\]\[(\d+),(\d+)\]\"" % re.escape(sys.argv[1]), sys.stdin.read())
if m: a,b,c,d=map(int,m.groups()); print((a+c)//2,(b+d)//2)' "$1")
    if [ -n "$xy" ]; then adb shell input tap $xy; return; fi
    sleep 2
  done
  shot missing; echo "단추를 찾지 못함: $1"; exit 1
}
adb logcat -c
adb install -r "$apk"
adb shell pm grant $P android.permission.RECORD_AUDIO
adb shell pm grant $P android.permission.POST_NOTIFICATIONS
adb shell am start -W -n $P/.MainActivity; sleep 2; shot 1-start
tap '녹음 시작'; sleep 3; shot 2-rec
adb shell dumpsys activity services $P | grep -m1 'isForeground=true'
adb shell dumpsys power | grep -m1 '_WAKE_LOCK .*VoiceNotesTest:rec'
adb shell input keyevent KEYCODE_SLEEP; sleep 60
adb shell dumpsys power | grep -m1 'mWakefulness='
adb shell input keyevent KEYCODE_WAKEUP; adb shell wm dismiss-keyguard; sleep 2; shot 3-back
tap '중지'; sleep 4; shot 4-result
tap '들어 보기'; sleep 2; shot 4-play
adb shell input tap $xy; sleep 1; tap '결과 복사'     # 재생 중에는 막대가 움직여 화면 글을 못 읽으므로 같은 자리([멈추기])를 누른다
if adb shell dumpsys power | grep -q '_WAKE_LOCK .*VoiceNotesTest:rec'; then echo 'WakeLock이 남아 있음'; exit 1; fi
adb shell 'ls -l /sdcard/Music/VoiceNotes /sdcard/Documents/VoiceNotes'
adb pull /sdcard/Music/VoiceNotes "$out/wav"; adb pull /sdcard/Documents/VoiceNotes "$out/txt"
cat "$out"/txt/*.txt
python3 - "$out" <<'PY'
import glob, sys, wave, re
w = wave.open(glob.glob(sys.argv[1] + '/wav/*.wav')[0]); sec = w.getnframes() / w.getframerate()
assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (16000, 1, 2)
t = open(glob.glob(sys.argv[1] + '/txt/*.txt')[0]).read()
took = float(re.search(r'걸린 시간 ([\d.]+)초', t)[1]); lost = float(re.search(r'녹음되지 않은 소리 ([\d.]+)초', t)[1])
print('소리 %.1f초, 걸린 시간 %.1f초, 녹음되지 않은 소리 %.2f초' % (sec, took, lost))
assert took > 60 and abs(sec + lost - took) < 1, '소리 길이와 잰 값이 맞지 않음'
assert '화면 꺼짐' in t and '화면 켜짐' in t
PY
# 화면을 돌리고, 최근 앱에서 밀어내도 이어지는지. 그다음 녹음 도중 죽인다
tap '녹음 시작'; sleep 6
adb shell settings put system accelerometer_rotation 0; adb shell settings put system user_rotation 1; sleep 3; shot 5-turned
adb shell settings put system user_rotation 0; sleep 2
task=$(adb shell am stack list | grep -o 'taskId=[0-9]*: '$P | grep -o '[0-9]*' | head -1)
adb shell am stack remove "$task"; sleep 4
adb shell dumpsys activity services $P | grep -m1 'isForeground=true'
adb shell am start -W -n $P/.MainActivity; sleep 6; shot 6-after-swipe
adb shell am crash $P || true; sleep 3
adb shell input keyevent KEYCODE_HOME; adb shell am start -W -n $P/.MainActivity; sleep 4; shot 7-recovered
adb pull /sdcard/Music/VoiceNotes "$out/wav2"; adb pull /sdcard/Documents/VoiceNotes "$out/txt2"
cat "$(ls "$out"/txt2/*.txt | tail -1)"
python3 - "$out" <<'PY'
import array, glob, sys, wave
f = sorted(glob.glob(sys.argv[1] + '/wav2/*.wav')); assert len(f) == 2, f
for n, x in zip(('화면을 끈 녹음', '화면을 켠 녹음(죽인 뒤 살림)'), f):
    w = wave.open(x); a = array.array('h', w.readframes(w.getnframes())); sec = len(a) / 16000
    print('%s %.1f초, 초마다 0이 아닌 표본: %s' % (n, sec, [sum(1 for v in a[i:i + 16000] if v) for i in range(0, len(a), 16000)]))
assert sec > 18, '죽이기 전까지의 소리가 모자람'
PY
echo 통과
