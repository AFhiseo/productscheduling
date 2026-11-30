#!/bin/bash
# 어바웃피싱 업무일지 자동 기록 설치 (맥)
# curl -fsSL https://afhiseo.github.io/productscheduling/af-worklog-install.sh | bash
set -e
BASE="${AFWL_BASE:-https://afhiseo.github.io/productscheduling}"
D="$HOME/.config/af-worklog"
LABEL="kr.aboutfishing.worklog"
PL="$HOME/Library/LaunchAgents/$LABEL.plist"
TIME="${AFWL_TIME:-19:00}"

if [ "$1" = "--uninstall" ]; then
  launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
  rm -f "$PL"
  echo "자동 실행을 껐습니다. 키와 설정은 $D 에 남아 있습니다(지우려면 그 폴더를 지우세요)."
  exit 0
fi

[ "$(uname)" = "Darwin" ] || { echo "맥에서만 설치할 수 있습니다."; exit 1; }
PY="$(command -v python3 || true)"
[ -x /usr/bin/python3 ] && PY=/usr/bin/python3
[ -n "$PY" ] || { echo "python3가 없습니다. 터미널에서 xcode-select --install 을 먼저 실행하세요."; exit 1; }
command -v git >/dev/null || { echo "git이 없습니다. xcode-select --install 을 먼저 실행하세요."; exit 1; }

mkdir -p "$D" && chmod 700 "$D"
if [ ! -s "$D/key" ]; then
  echo "대시보드 업무일지 → 자동 기록 연결에서 만든 키가 필요합니다."
  printf "「키 복사」를 누른 뒤 여기에 붙여 넣고 Enter (화면에는 보이지 않습니다): "
  IFS= read -rs K </dev/tty; echo
  K="$(printf '%s' "$K" | tr -d '[:space:]')"
  case "$K" in afwl_*) ;; *) echo "키 형식이 아닙니다(afwl_로 시작해야 합니다). 다시 실행하세요."; exit 1;; esac
  ( umask 077; printf '%s' "$K" > "$D/key" ); unset K
fi
chmod 600 "$D/key"

curl -fsSL "$BASE/af-worklog.py?r=$(date +%s)" -o "$D/af_worklog.py.new"
mv "$D/af_worklog.py.new" "$D/af_worklog.py"
"$PY" "$D/af_worklog.py" --setup

H="${TIME%%:*}"; M="${TIME##*:}"; H=$((10#$H)); M=$((10#$M))
mkdir -p "$HOME/Library/LaunchAgents"
{
  echo '<?xml version="1.0" encoding="UTF-8"?>'
  echo '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">'
  echo '<plist version="1.0"><dict>'
  echo "<key>Label</key><string>$LABEL</string>"
  echo "<key>ProgramArguments</key><array><string>$PY</string><string>$D/af_worklog.py</string><string>--run</string></array>"
  echo '<key>StartCalendarInterval</key><array>'
  echo "<dict><key>Hour</key><integer>$H</integer><key>Minute</key><integer>$M</integer></dict>"
  echo '</array>'
  echo "<key>StandardOutPath</key><string>$D/launchd.log</string><key>StandardErrorPath</key><string>$D/launchd.log</string>"
  echo '<key>ProcessType</key><string>Background</string>'
  echo '</dict></plist>'
} > "$PL"
plutil -lint "$PL" >/dev/null
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PL"

echo
echo "매일 $(printf '%02d:%02d' $H $M)마다 자동으로 보냅니다. 맥이 잠자기였으면 깨어날 때, 꺼져 있었으면 다음 실행 때 밀린 날까지 보냅니다."
echo "지금 한 번 보내서 확인합니다…"
"$PY" "$D/af_worklog.py" --run || true
echo
echo "끝. 보낸 내용은 10분 안에 대시보드 업무일지에 「자동」 표시로 들어갑니다."
echo "미리보기: python3 ~/.config/af-worklog/af_worklog.py --dry-run"
echo "끄기: curl -fsSL $BASE/af-worklog-install.sh | bash -s -- --uninstall"
