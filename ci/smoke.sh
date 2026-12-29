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
    def fake_send(self,chat,text,reply_markup=None):
        if chat==123 and "Установлена версия" in text:
            Path("/var/lib/fitness-coach/ci-delivery").write_text(text)
    Telegram.send=fake_send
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
# Stub GitHub only on this disposable machine. The systemd units, confirmation,
# hash verification, extraction, service restart and delivery run normally.
python3 -B - <<'PY'
import hashlib, zipfile
from pathlib import Path
import install
with zipfile.ZipFile(install.TRUSTED/"ci.zip","w") as archive:
    for name in install.RUNTIME+install.TESTS+install.DEPLOY:
        archive.write(name)
helper=install.TRUSTED/"install.py"
source=helper.read_text()
entry=source.rindex('if __name__=="__main__":')
helper.write_text(source[:entry]+'''
def get(url,*args,**kwargs):
    who={"id":OWNER_ID}
    payload=(TRUSTED/"ci.zip").read_bytes()
    link=WEB+"/releases/download/v999.0.0/"+ASSET
    if url==API:
        return json.dumps({"owner":who,"full_name":REPO,"id":PROJECT_ID})
    if url==API+"/releases/latest":
        return json.dumps({"draft":False,"prerelease":False,"author":who,"tag_name":"v999.0.0",
            "assets":[{"name":ASSET,"browser_download_url":link,"uploader":who,"state":"uploaded",
                       "size":len(payload),"digest":"sha256:"+hashlib.sha256(payload).hexdigest()}]})
    assert url==link
    return payload
''' + source[entry:])
PY
(
cd /opt/fitness-coach
runuser -u fitness-coach -- .venv/bin/python -B - <<'PY'
from pathlib import Path
from zoneinfo import ZoneInfo
import bot, install, updates, hashlib
digest=hashlib.sha256((install.TRUSTED/"ci.zip").read_bytes()).hexdigest()
install.latest=lambda: ("999.0.0",digest)
db=bot.DB(install.STATE/"bot.sqlite3")
tg=bot.Telegram("test")
tg.send=lambda chat,text,reply_markup=None: print(text)
coach=bot.Bot(db,tg,None,"test",ZoneInfo("UTC"),5000000)
def send(text):
    coach.handle({"message":{"text":text,"chat":{"type":"private","id":123},"from":{"id":123}}})
send("/start test")
send("/update")
send("⬆️ Установить "+updates.pending(db)["code"])
db.cx.close()
PY
)
for i in {1..60}; do
    [[ -s /var/lib/fitness-coach/ci-delivery ]] && break
    if systemctl is-failed --quiet fitness-coach-update.service; then break; fi
    sleep 1
done
if ! grep -Fq 'Установлена версия 999.0.0' /var/lib/fitness-coach/ci-delivery; then
    journalctl -u fitness-coach-update.service -u fitness-coach.service -n 50 --no-pager
    exit 1
fi
test "$(cat /opt/fitness-coach/VERSION)" = '999.0.0'
cmp original.env /etc/fitness-coach/bot.env
backup=(/var/backups/fitness-coach/*/rollback.sh)
bash "${backup[0]}"
test "$(cat /opt/fitness-coach/VERSION)" = "$initial"
systemctl is-active --quiet fitness-coach.service
cmp original.env /etc/fitness-coach/bot.env
