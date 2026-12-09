#!/usr/bin/env bash
# Railway GraphQL для релизов из облачной сессии. Токен подставляет прокси сессии (сетевой секрет
# backboard.railway.com) — в скрипте и в выводе токена нет. Никогда не запускать через bash -x.
#   scripts/railway.sh status            — последние деплои сервиса бота
#   scripts/railway.sh logs [N]          — N строк лога последнего деплоя (по умолчанию 80)
#   scripts/railway.sh wait [SHA]        — ждать, пока деплой (коммита SHA) станет SUCCESS/FAILED
#   scripts/railway.sh gql '<query>' ['<variables json>']
set -euo pipefail
PROJECT=${RAILWAY_PROJECT:-b235c478-4327-4de2-bce6-71ed80d6e1c0}
ENVIRONMENT=${RAILWAY_ENVIRONMENT:-534be9e4-3823-4cd1-80cd-79bb55c5fb77}
SERVICE=${RAILWAY_SERVICE:-3f7e53ff-5584-4245-8aab-a41d89f3cbcb}   # NiggetFinance (бот)

gql() {
  local body
  body=$(python3 -c 'import json,sys; print(json.dumps({"query": sys.argv[1], "variables": json.loads(sys.argv[2])}))' "$1" "${2:-{\}}")
  curl -sS --max-time 60 https://backboard.railway.com/graphql/v2 \
    -H "Authorization: Bearer proxy-injected" -H "Content-Type: application/json" -d "$body"
}

deployments() {
  gql 'query($s:String!,$e:String!,$n:Int!){ deployments(input:{serviceId:$s, environmentId:$e}, first:$n){ edges { node { id status createdAt meta } } } }' \
      "{\"s\":\"$SERVICE\",\"e\":\"$ENVIRONMENT\",\"n\":${1:-3}}"
}

case "${1:-status}" in
  status)
    deployments 5 | python3 -c '
import json,sys
for e in json.load(sys.stdin)["data"]["deployments"]["edges"]:
    n=e["node"]; m=n.get("meta") or {}
    print(n["status"].ljust(10), n["createdAt"][:19], (m.get("commitHash") or "")[:7], (m.get("commitMessage") or "").splitlines()[0][:70] if m.get("commitMessage") else "")'
    ;;
  logs)
    id=$(deployments 1 | python3 -c 'import json,sys; print(json.load(sys.stdin)["data"]["deployments"]["edges"][0]["node"]["id"])')
    gql 'query($d:String!,$n:Int!){ deploymentLogs(deploymentId:$d, limit:$n){ timestamp message } }' "{\"d\":\"$id\",\"n\":${2:-80}}" \
      | python3 -c 'import json,sys; [print(l["timestamp"][11:19], l["message"]) for l in json.load(sys.stdin)["data"]["deploymentLogs"]]'
    ;;
  wait)
    sha=${2:-}
    for _ in $(seq 1 60); do
      line=$(deployments 5 | python3 -c '
import json,sys
sha=sys.argv[1]
for e in json.load(sys.stdin)["data"]["deployments"]["edges"]:
    n=e["node"]; h=(n.get("meta") or {}).get("commitHash") or ""
    if not sha or h.startswith(sha):
        print(n["status"], h[:7]); break' "$sha")
      echo "$(date +%H:%M:%S) ${line:-деплой ещё не появился}"
      case "$line" in SUCCESS*) exit 0;; FAILED*|CRASHED*|REMOVED*) exit 1;; esac
      sleep 15
    done
    echo "Не дождался деплоя за 15 минут"; exit 2
    ;;
  gql) gql "$2" "${3:-{\}}" ;;
  *) sed -n 2,8p "$0"; exit 64 ;;
esac
