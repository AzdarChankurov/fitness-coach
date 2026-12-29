#!/usr/bin/env bash
# Disposable GitHub-hosted Ubuntu runner only. Network clients in the test copy are stubs.
set -euo pipefail
[[ "${GITHUB_ACTIONS:-}" == true && "${RUNNER_ENVIRONMENT:-}" == github-hosted && $EUID -eq 0 ]]
[[ ! -e /opt/fitness-coach && ! -e /etc/fitness-coach && ! -e /var/lib/fitness-coach ]]
td="$(mktemp -d)"
python3 -m zipfile -e dist/fitness-coach.zip "$td"
cd "$td"
# Use isolated fake remote endpoints in the temporary copy only.
python3 - <<'PY'
from pathlib import Path
p=Path("bot.py")
s=p.read_text()
entry=s.rindex('if __name__=="__main__":')
s=s[:entry]+'''if __name__=="__main__":
    Telegram.call=lambda *args,**kw: {"username":"test"}
    Telegram.updates=lambda *args,**kw: time.sleep(2) or []
    OpenAI.validate=lambda self: None
    main()
'''
p.write_text(s)
with Path("gymup_sync.py").open("a") as out:
    out.write("\nservice_token=lambda path: 'stub'\n")
PY
printf '{}' > fixture.json
printf '123:demo\nmock-key\n\n\n1\n%s/fixture.json\nTestDriveFolder\n' "$td" | script -qec 'bash setup.sh' /dev/null
systemctl is-active --quiet fitness-coach.service
systemctl is-active --quiet fitness-coach-update.path
test -s /var/lib/fitness-coach/bot.sqlite3
cp /etc/fitness-coach/bot.env original.env
initial="$(cat VERSION)"
echo '999.0.0' > VERSION
# Exercise the exact locally pinned deployment step after archive verification.
bash /usr/local/lib/fitness-coach/upgrade.sh "$td"
test "$(cat /opt/fitness-coach/VERSION)" = '999.0.0'
cmp original.env /etc/fitness-coach/bot.env
backup=(/var/backups/fitness-coach/*/rollback.sh)
bash "${backup[0]}"
test "$(cat /opt/fitness-coach/VERSION)" = "$initial"
systemctl is-active --quiet fitness-coach.service
cmp original.env /etc/fitness-coach/bot.env
