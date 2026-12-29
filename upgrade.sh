#!/usr/bin/env bash
# Called by setup.sh or the pinned updater. No downloaded shell script runs during a Telegram update.
set -euo pipefail
umask 077
cd -- "$(dirname -- "$0")"
trusted=$PWD
app=/opt/fitness-coach
state=/var/lib/fitness-coach
units=/etc/systemd/system
py="$app/.venv/bin/python"
watch=fitness-gymup-sync.path
job=fitness-gymup-sync.service
timer=fitness-gymup-sync.timer
bot=fitness-coach.service
files=(VERSION bot.py gymup_sync.py auto_review.py fitness_menu.py training_history.py gymup_ru.json install.py updates.py)
fail() { echo "$*" >&2; exit 1; }
[[ $EUID -eq 0 ]] || fail 'Используй sudo bash setup.sh'
automatic=0
if [[ $# == 1 ]]; then
    automatic=1
    cd -- "$1"
fi
for f in "$app/bot.py" "$app/gymup_sync.py" "$units/$timer" "$units/$job" \
         /etc/fitness-coach/bot.env /etc/fitness-coach/gymup.env "$state/bot.sqlite3"; do
    [[ -f "$f" && ! -L "$f" ]] || fail "Не найден обычный файл $f. Нужен работающий бот с GymUp."
done
for name in "${files[@]}" .release.sha256; do
    [[ ! -L "$app/$name" ]] || fail "Неожиданная ссылка $name"
done
[[ -x "$py" && ! -L "$units/$watch" ]] || fail 'Проверь установку бота.'
systemctl is-active --quiet "$bot" || fail 'Сначала проверь состояние fitness-coach.service.'
if [[ -f "$app/.release.sha256" ]]; then
    (cd "$app" && sha256sum --quiet -c .release.sha256) || fail 'Локальные изменения. Сверьте код перед обновлением.'
    if cmp -s VERSION "$app/VERSION"; then
        for name in "${files[@]}"; do
            cmp -s "$name" "$app/$name" || fail 'Код изменился без повышения версии.'
        done
        echo 'Эта версия уже установлена.'
        exit 0
    fi
    [[ "$(printf '%s\n' "$(cat VERSION)" "$(cat "$app/VERSION")" | sort -V | head -n1)" == "$(cat "$app/VERSION")" ]] || fail 'Понижение версии запрещено.'
else
    [[ $automatic -eq 0 && ! -e "$app/updates.py" && ! -e "$app/install.py" && ! -e "$app/VERSION" ]] || fail 'Неизвестная версия.'
"$py" -I -B - <<'PY'
from pathlib import Path
import hashlib
root=Path("/opt/fitness-coach")
known={
    "auto_review.py":{"f7211c89a58c2e58961b7fe8991af803a1e8a266152b6ea0358ab649224a9803"},
    "training_history.py":{"0d23cfc104cda64eed67be5a14e44990f86115d41ea4db51abf1e69018d1cac1"},
    "bot.py": {
        "03e7865fc18ce311d3f28ab87ae95da374703d788ab4caecee549f09da2d6ce5",
        "3cb0e566eafc645cb893f0a00fc1c5988018d5ea53c33c70e8790dbfbd644e30",
        "cdf07aab14372da6b9469e7f7a30a96b6f0f87d458ff645c006a5ec50a64920f",
        "6954571080ed426b135d0a6516492c180acfd60bf4570b4eee3ef9367ee3c572",
        "22e6c412b16cf10564de23bac8e6898dd3bbabea52e46044144170e430a5eb2d"},
    "fitness_menu.py": {"4f63b8689f44fe2f2d8b441f0e78c324312156be107b26ecf4063c009d8091ef",
                        "e488b6b9dd6951fcbd373dded9f7882a39fa33c1253b3006980be4c08550d4dc",
                        "ee5ad386f01b4ca0a50a28afc2f38e3cb109a36e3f8be3c5ce8a990cb4d8473e",
                        "728f0737e6068a44d03170b509eadf6708122a44756bcb0db2b20c347fc2aadc"},
    "gymup_sync.py": {
        "2c93ece7725537f6bb887f5945fafec5ddb5dc2fa411c2f017bccb202f883215",
        "3829da25e01a342760e772158d47b88f34245a82cfeafd108c2c0f26c0c2c15d",
        "47378858d6662098fd699a7d972cca2a5c7c961ef6fdd4c48ccf1260896804d7",
        "807675cc57e468ca1e104af6ec594e3ea9fb777ce91b93bedd2b8804964c9ddb",
        "b350216c148e551bfabd5c1f4cdda963ddd5c7e9c584635892b9b8915bccff1d"}
}
for name, hashes in known.items():
    path=root/name
    if name in ("fitness_menu.py","auto_review.py","training_history.py") and not path.exists():
        continue
    content=path.read_bytes().replace(b"\r\n",b"\n")
    if hashlib.sha256(content).hexdigest() not in hashes:
        raise SystemExit(f"Изменён или не опознан {name}. Файлы на сервере оставлены без изменений.")
PY

    [[ ! -e "$units/$watch" ]] || cmp -s "$watch" "$units/$watch" || fail 'Модуль запуска изменён.'
    [[ ! -e "$app/gymup_ru.json" ]] || cmp -s gymup_ru.json "$app/gymup_ru.json" || fail 'Справочник изменён.'
fi
if grep -q '^GYMUP_FOLDER_URL=.' /etc/fitness-coach/gymup.env; then
    runuser -u fitness-coach -- "$py" -I -B -c 'import sys; sys.path.insert(0,"/opt/fitness-coach/gymup-vendor"); import gdown'
elif grep -q '^GYMUP_FOLDER_ID=.' /etc/fitness-coach/gymup.env; then
    [[ -s /etc/fitness-coach/google-drive.json && -x /usr/bin/openssl ]] || fail 'Проверь ключ Google и openssl.'
else
    fail 'Не удалось определить способ подключения к Google Диску.'
fi

stage="$(mktemp -d)"
cleanup() { rm -rf -- "$stage"; }
trap cleanup EXIT
install -m 0644 "${files[@]}" test_*.py "$stage/"
chmod 0755 "$stage"
echo 'Офлайн-проверка новой версии…'
(cd "$stage" && runuser -u fitness-coach -- "$py" -B -m unittest -q)
if [[ $automatic -eq 0 ]]; then systemd-analyze verify "$PWD/$watch" "$units/$job"; fi

backup="$(mktemp -d "/var/backups/fitness-coach/$(date +%Y%m%d-%H%M%S)-XXXXXX")"
for name in "${files[@]}" .release.sha256; do
    if [[ -f "$app/$name" ]]; then install -m 0600 "$app/$name" "$backup/"; fi
done
if [[ -f "$units/$watch" ]]; then
    touch "$backup/.had-watch"
    if systemctl is-active --quiet "$watch"; then touch "$backup/.watch-active"; fi
fi
install -m 0700 "$trusted/rollback.sh" "$backup/rollback.sh"
if systemctl is-active --quiet "$timer"; then touch "$backup/.timer-active"; fi
touch "$backup/.ready"
echo "Команда отката — sudo bash $backup/rollback.sh"
recover() {
    trap - ERR INT TERM
    echo "Обновление прервано. Восстанавливаю предыдущую версию из $backup" >&2
    bash "$backup/rollback.sh"
    exit 1
}
trap recover ERR INT TERM
if [[ -f "$backup/.had-watch" ]]; then systemctl stop "$watch"; fi
systemctl stop "$timer"
systemctl stop "$job"
systemctl stop "$bot"
# Both writers have stopped. Copy the SQLite database and any remaining WAL.
for part in bot.sqlite3 bot.sqlite3-wal; do
    if [[ -f "$state/$part" && ! -L "$state/$part" ]]; then
        install -m 0600 "$state/$part" "$backup/"
    fi
done
test -s "$backup/bot.sqlite3"
for name in "${files[@]}"; do install -m 0644 "$stage/$name" "$app/"; done
(cd "$app" && sha256sum "${files[@]}" > .release.sha256)
if [[ $automatic -eq 0 && ! -f "$backup/.had-watch" ]]; then
    install -m 0644 "$watch" "$units/$watch"
    systemctl daemon-reload
    systemctl enable --now "$watch"
elif [[ -f "$backup/.watch-active" ]]; then
    systemctl start "$watch"
fi
systemctl start "$bot"
if [[ -f "$backup/.timer-active" ]]; then systemctl start "$timer"; fi
sleep 4
systemctl is-active --quiet "$bot"
trap - ERR INT TERM
echo "Бот обновлён. Резервная копия находится в $backup"
