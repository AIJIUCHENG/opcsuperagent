#!/usr/bin/env bash
# 检查脚本示例：定时跑一次，状态变了（新出问题 / 恢复）才往 opcsuperagent 发一个事件，没变化就安静退出（不叫醒模型）。
#
# 用环境变量说要查什么（都可以不填）：
#   SOURCE=dtk                      事件来源（要先登记在配置的 events.sources 里）
#   OPC_EVENT_URL=http://127.0.0.1:8790/event   OPC_EVENT_TOKEN=…
#   STATE_DIR=/var/lib/opc-probes   记上次的状态
#   CONTAINERS="a b"                Docker 容器：要在跑、不能 unhealthy
#   UNITS="x.service"               systemd 服务：要 active
#   URLS="https://example.com/"     网址：要能打开（2xx / 3xx）
#   DISK_MAX=85  MEM_MIN_MB=300     根分区用量上限（%）、可用内存下限（MB）
#   LOG_CONTAINERS="a b" LOG_PATTERN='Traceback|ERROR' LOG_MIN=5 LOG_SINCE=10m   日志里最近一段出错的行太多
#   CLEAR_AFTER=3                   连续几次都没问题才算恢复（防抖）
#
#   SOURCE=dtk CONTAINERS="dtk-api-1 dtk-worker-1" bash probe_example.sh
#   DRY_RUN=1 只打印要发的事件，不发
set -uo pipefail
SOURCE=${SOURCE:?要设 SOURCE}
STATE_DIR=${STATE_DIR:-/var/lib/opc-probes}; CLEAR_AFTER=${CLEAR_AFTER:-3}
LOG_MIN=${LOG_MIN:-5}; LOG_SINCE=${LOG_SINCE:-10m}
mkdir -p "$STATE_DIR"; state="$STATE_DIR/$SOURCE.state"; touch "$state"
red() { sed -E 's/((key|token|secret|password|passwd|pwd|cookie|authorization)["'\'']?[=: ]+["'\'']?)[^ "'\'',;]+/\1***/Ig'; }

declare -A now detail
bad() { now[$1]=$2; [ -n "${3:-}" ] && detail[$1]=$3; return 0; }

for c in ${CONTAINERS:-}; do
  s=$(docker inspect -f '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}' "$c" 2>/dev/null) || { bad "c:$c" "容器 $c 不存在"; continue; }
  case "$s" in running|"running healthy"|"running starting") ;; *) bad "c:$c" "容器 $c：$s";; esac
done
for u in ${UNITS:-}; do
  systemctl is-active --quiet "$u" || bad "u:$u" "服务 $u：$(systemctl is-active "$u" 2>/dev/null)"
done
for url in ${URLS:-}; do
  code=$(curl -s -o /dev/null -m 15 -w '%{http_code}' "$url"); case "$code" in 2*|3*) ;; *) bad "url:$url" "打不开 $url（$code）";; esac
done
if [ -n "${DISK_MAX:-}" ]; then
  p=$(df --output=pcent / | tail -1 | tr -dc 0-9); [ "$p" -ge "$DISK_MAX" ] && bad disk "根分区用了 ${p}%"
fi
if [ -n "${MEM_MIN_MB:-}" ]; then
  m=$(awk '/MemAvailable/{print int($2/1024)}' /proc/meminfo); [ "$m" -lt "$MEM_MIN_MB" ] && bad mem "可用内存只剩 ${m}MB"
fi
for c in ${LOG_CONTAINERS:-}; do
  lines=$(docker logs --since "$LOG_SINCE" "$c" 2>&1 | grep -E "${LOG_PATTERN:-Traceback|ERROR}" || true)
  n=$(printf '%s' "$lines" | grep -c . || true)
  [ "$n" -ge "$LOG_MIN" ] && bad "log:$c" "$c 最近 $LOG_SINCE 日志里 $n 行出错" "$(printf '%s\n' "$lines" | tail -8 | red | cut -c1-200)"
done

# 和上次比：新出的问题马上报；消失的问题连续 CLEAR_AFTER 次都没出现才报恢复
declare -A miss prev; new=(); gone=(); out=()
while IFS=$'\t' read -r k m msg; do [ -n "$k" ] && { miss[$k]=$m; prev[$k]=$msg; }; done < "$state"
for k in "${!now[@]}"; do [ -z "${prev[$k]:-}" ] && new+=("$k"); out+=("$k"$'\t'0$'\t'"${now[$k]}"); done
for k in "${!prev[@]}"; do
  [ -n "${now[$k]:-}" ] && continue
  m=$(( ${miss[$k]:-0} + 1 ))
  if [ "$m" -ge "$CLEAR_AFTER" ]; then gone+=("$k"); else out+=("$k"$'\t'$m$'\t'"${prev[$k]}"); fi
done
save() { printf '%s\n' "${out[@]}" > "$state.tmp"; mv "$state.tmp" "$state"; }
if [ ${#new[@]} -eq 0 ] && [ ${#gone[@]} -eq 0 ]; then save; exit 0; fi   # 没有新情况：安静退出

text=""
if [ ${#new[@]} -gt 0 ]; then
  text+="新出现的问题："$'\n'
  for k in "${new[@]}"; do text+="- ${now[$k]}"$'\n'; [ -n "${detail[$k]:-}" ] && text+="${detail[$k]}"$'\n'; done
fi
if [ ${#gone[@]} -gt 0 ]; then
  text+="已经恢复："$'\n'; for k in "${gone[@]}"; do text+="- ${prev[$k]}"$'\n'; done
fi
still=$(( ${#now[@]} - ${#new[@]} )); [ "$still" -gt 0 ] && text+="（另有 $still 个之前报过的问题还在）"$'\n'
text+="检查时间：$(date '+%F %T %Z')，主机 $(hostname)"

if [ -n "${DRY_RUN:-}" ]; then printf '%s\n' "$text"; exit 0; fi   # 试跑：不发、也不记状态
body=$(python3 -c 'import json,sys; print(json.dumps({"source": sys.argv[1], "text": sys.stdin.read()}, ensure_ascii=False))' "$SOURCE" <<<"$text")
curl -s -m 15 -X POST "${OPC_EVENT_URL:?要设 OPC_EVENT_URL}" -H "Authorization: Bearer ${OPC_EVENT_TOKEN:?要设 OPC_EVENT_TOKEN}" \
     -H "Content-Type: application/json; charset=utf-8" --data-binary "$body" -f >/dev/null \
  || { echo "发事件失败，下次再试" >&2; exit 1; }           # 没发出去就不记状态：下次还会报
save
