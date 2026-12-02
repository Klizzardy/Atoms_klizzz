#!/bin/bash
# 真实端到端冒烟测试：创建 → 生成 → 修改 → 回滚 → 再修改。
# 会真实调用百炼 3 次，产生少量费用。在服务器上执行：
#   bash deploy/smoke_test.sh [base_url]
set -euo pipefail

BASE=${1:-http://127.0.0.1:5002}
JAR=$(mktemp)
trap 'rm -f "$JAR"' EXIT

api() {
    curl -fsS -b "$JAR" -c "$JAR" -H 'Content-Type: application/json' "$@"
}

jsonget() {
    python3 -c "import json,sys;d=json.load(sys.stdin);print($1)"
}

wait_job() {
    local jid=$1 i st
    for i in $(seq 1 180); do
        st=$(api "$BASE/api/jobs/$jid" | jsonget 'd["job"]["status"]')
        case "$st" in
            succeeded) echo "   job $jid succeeded"; return 0 ;;
            failed)
                echo "   job $jid failed:"
                api "$BASE/api/jobs/$jid" || true
                return 1 ;;
        esac
        sleep 2
    done
    echo "   job $jid timeout"; return 1
}

echo "0) 身份"
api "$BASE/api/me" >/dev/null

if [ -n "${INVITE_CODE:-}" ]; then
    echo "0b) 兑换邀请码"
    if ! api -X POST "$BASE/api/invite" -d "{\"code\":\"$INVITE_CODE\"}" >/dev/null; then
        echo "   邀请码兑换失败" >&2
        exit 1
    fi
    echo "   已解锁，后续任务不占匿名额度"
fi

echo "1) 创建项目"
resp=$(api -X POST "$BASE/api/projects" -d '{"title":"冒烟测试","prompt":"做一个单页的摩旅费用计算器：输入总里程、百公里油耗、油价、过路费，实时显示总费用和每公里成本。中文界面，适配手机。"}')
pid=$(printf '%s' "$resp" | jsonget 'd["project"]["id"]')
jid=$(printf '%s' "$resp" | jsonget 'd["job_id"]')
echo "   project=$pid job=$jid"

echo "2) 等首版"
wait_job "$jid"

echo "3) 读取当前版本"
detail=$(api "$BASE/api/projects/$pid")
vid=$(printf '%s' "$detail" | jsonget 'd["project"]["current_version_id"]')
printf '%s' "$detail" | jsonget '[(v["version_no"], v["id"]) for v in d["versions"]]'

echo "4) 下载并检查 HTML"
html=$(api "$BASE/api/projects/$pid/versions/$vid/raw")
printf '%s' "$html" | grep -qi '<html' && echo "   ok: HTML"

echo "5) 基于当前版修改"
resp=$(api -X POST "$BASE/api/projects/$pid/jobs" -d '{"prompt":"把页面标题改成「冒烟测试 v2」，其余计算和界面保持不变。"}')
jid2=$(printf '%s' "$resp" | jsonget 'd["job_id"]')
wait_job "$jid2"

echo "6) 回滚到 v1，再基于 v1 修改"
api -X POST "$BASE/api/projects/$pid/versions/$vid/restore" >/dev/null
resp=$(api -X POST "$BASE/api/projects/$pid/jobs" -d '{"prompt":"把页面主色改成深绿色，其余功能和界面保持不变。"}')
jid3=$(printf '%s' "$resp" | jsonget 'd["job_id"]')
wait_job "$jid3"

echo "7) 最终状态"
api "$BASE/api/projects/$pid" | jsonget '{"current": d["project"]["current_version_no"], "versions": [(v["version_no"], v["is_current"]) for v in d["versions"]]}'
echo "PASS"
