#!/usr/bin/env bash
# Interactive bootstrap only. Updates triggered by Telegram never execute this file.
set -euo pipefail
umask 077
cd -- "$(dirname -- "$0")"
app=/opt/fitness-coach
conf=/etc/fitness-coach
state=/var/lib/fitness-coach
units=/etc/systemd/system
trusted=/usr/local/lib/fitness-coach
files=(VERSION bot.py gymup_sync.py auto_review.py fitness_menu.py training_history.py gymup_ru.json install.py updates.py)
fail() { echo "$*" >&2; exit 1; }
[[ $EUID -eq 0 && -t 0 ]] || fail 'Используй sudo bash setup.sh в терминале SSH.'
[[ "$(ps -p 1 -o comm=)" == systemd ]] || fail 'Нужен сервер Linux с systemd.'
for cmd in install systemctl systemd-analyze runuser useradd sha256sum python3 flock; do command -v "$cmd" >/dev/null; done
python3 -I -c 'import sys,sqlite3,venv; assert sys.version_info >= (3,10), "Нужен Python 3.10+"'
exec 9>/run/fitness-coach-install.lock
flock -n 9 || fail 'Установка уже выполняется.'
if systemctl is-active --quiet fitness-coach-update.service; then fail 'Идёт обновление из Telegram.'; fi
install -d -m 0700 /var/backups/fitness-coach
if [[ -f "$app/bot.py" ]]; then
    echo 'Найдена установка. Сохраняю подключение Google, токены и базу.'
    bash upgrade.sh
else
    for p in "$app" "$conf" "$state" "$trusted" "$units"/fitness-{coach.service,gymup-sync.service,gymup-sync.timer,gymup-sync.path,coach-update.path,coach-update.service}; do
        [[ ! -e "$p" && ! -L "$p" ]] || fail "Уже существует $p. Остановка без замены."
    done
    if getent passwd fitness-coach >/dev/null || getent group fitness-coach >/dev/null; then fail 'Пользователь или группа fitness-coach уже существует.'; fi
    stage="$(mktemp -d)"
    trap 'rm -rf -- "$stage"' EXIT
    install -m 0644 "${files[@]}" test_*.py "$stage/"
    chmod 0755 "$stage"
    (cd "$stage" && runuser -u nobody -- python3 -B -m unittest -q)
    python3 -m venv --without-pip "$stage/check-venv"
    echo 'Понадобятся Telegram-токен из BotFather и ключ OpenAI. Ввод скрыт.'
    read -r -s -p 'Telegram bot token: ' TELEGRAM_BOT_TOKEN; echo
    read -r -s -p 'OpenAI API key: ' OPENAI_API_KEY; echo
    [[ "$TELEGRAM_BOT_TOKEN" =~ ^[0-9]+:[A-Za-z0-9_-]+$ && "$OPENAI_API_KEY" =~ ^[A-Za-z0-9_-]+$ ]] || fail 'Проверь формат токена и ключа.'
    read -r -p 'Модель OpenAI [gpt-6.1-terra]: ' OPENAI_MODEL
    OPENAI_MODEL="${OPENAI_MODEL:-gpt-6.1-terra}"
    read -r -p 'Часовой пояс [Asia/Krasnoyarsk]: ' TZ_NAME
    TZ_NAME="${TZ_NAME:-Asia/Krasnoyarsk}"
    [[ "$TZ_NAME" =~ ^[A-Za-z0-9_+/-]+$ ]] || fail 'Проверь часовой пояс.'
    python3 -I -c 'import sys,zoneinfo;zoneinfo.ZoneInfo(sys.argv[1])' "$TZ_NAME"
    PAIR_CODE="$(python3 -I -c 'import secrets; print(secrets.token_urlsafe(24))')"
    TELEGRAM_BOT_TOKEN="$TELEGRAM_BOT_TOKEN" OPENAI_API_KEY="$OPENAI_API_KEY" OPENAI_MODEL="$OPENAI_MODEL" PAIR_CODE="$PAIR_CODE" python3 -B bot.py --check
    echo 'Google Диск. 1 — закрытая папка и сервисный аккаунт. 2 — папка по ссылке.'
    read -r -p 'Способ [1]: ' mode
    case "${mode:-1}" in
      1)
        [[ -x /usr/bin/openssl ]] || fail 'Нужен openssl.'
        read -r -p 'Путь к JSON-ключу сервисного аккаунта на VPS: ' keyfile
        read -r -s -p 'ID папки Google Диска: ' folder; echo
        [[ -f "$keyfile" && "$folder" =~ ^[A-Za-z0-9_-]{10,200}$ ]] || fail 'Проверь файл и ID.'
        python3 -B -c 'from pathlib import Path; import sys, gymup_sync as s
try: s.service_token(Path(sys.argv[1]))
except Exception: raise SystemExit("Не удалось проверить сервисный аккаунт.")' "$keyfile"
        install -m 0600 "$keyfile" "$stage/google-drive.json"
        printf 'GYMUP_FOLDER_ID=%s\n' "$folder" > "$stage/gymup.env"
        sync_unit=fitness-gymup-api.service
        ;;
      2)
        echo 'Внимание! Каждый, кто получит ссылку, сможет скачать бэкап со всеми его данными.'
        read -r -s -p 'Ссылка на папку Google Диска: ' link; echo
        folder="$(printf '%s' "$link" | python3 -B -c 'import sys,gymup_sync as s; print(s.parse_folder_link(sys.stdin.read().strip()))')"
        printf 'GYMUP_FOLDER_URL=https://drive.google.com/drive/folders/%s\n' "$folder" > "$stage/gymup.env"
        echo 'Загружаю и сверяю зависимости gdown с контрольными суммами.'
        python3 -I -B install_vendor.py SHA256SUMS "$stage/gymup-vendor"
        (cd "$stage" && runuser -u nobody -- env PYTHONPATH="$stage/gymup-vendor" python3 -B -c 'import gdown')
        sync_unit=fitness-gymup-sync.service
        ;;
      *) fail 'Допустимы 1 и 2.' ;;
    esac
    printf 'TZ_NAME=%s\n' "$TZ_NAME" >> "$stage/gymup.env"
    install -d -m 0755 "$app"
    (umask 022; python3 -m venv --without-pip "$app/.venv")
    runuser -u nobody -- "$app/.venv/bin/python" -I -B -c 'import sqlite3, zoneinfo'
    install -m 0644 "${files[@]}" "$app/"
    (cd "$app" && sha256sum "${files[@]}" > .release.sha256)
    if [[ -d "$stage/gymup-vendor" ]]; then cp -a "$stage/gymup-vendor" "$app/"; fi
    useradd --system --user-group --home-dir "$state" --no-create-home --shell /usr/sbin/nologin fitness-coach
    install -d -m 0700 "$conf"
    install -m 0600 "$stage/gymup.env" "$conf/"
    if [[ -f "$stage/google-drive.json" ]]; then install -m 0600 "$stage/google-drive.json" "$conf/"; fi
    cat > "$conf/bot.env" <<ENV
TELEGRAM_BOT_TOKEN=$TELEGRAM_BOT_TOKEN
OPENAI_API_KEY=$OPENAI_API_KEY
OPENAI_MODEL=$OPENAI_MODEL
PAIR_CODE=$PAIR_CODE
TZ_NAME=$TZ_NAME
MONTHLY_BUDGET_USD=5
ENV
    unset TELEGRAM_BOT_TOKEN OPENAI_API_KEY
    install -m 0644 fitness-coach.service fitness-gymup-sync.timer fitness-gymup-sync.path "$units/"
    install -m 0644 "$sync_unit" "$units/fitness-gymup-sync.service"
    systemd-analyze verify "$units/fitness-coach.service" "$units"/fitness-gymup-sync.{service,path,timer}
    systemctl daemon-reload
    systemctl enable --now fitness-coach.service
    sleep 3
    systemctl is-active --quiet fitness-coach.service
    systemctl enable --now fitness-gymup-sync.path fitness-gymup-sync.timer
    echo "Для привязки отправь в личном чате своего бота: /start $PAIR_CODE"
    unset PAIR_CODE
fi
install -d -m 0755 "$trusted"
install -m 0644 install.py upgrade.sh rollback.sh "$trusted/"
install -m 0644 fitness-coach-update.{service,path} "$units/"
systemd-analyze verify "$units"/fitness-coach-update.{service,path}
systemctl daemon-reload
systemctl enable --now fitness-coach-update.path
systemctl is-active --quiet fitness-coach-update.path
echo 'Готово. Проверь /version и /sync. Новые версии доступны через /update.'
echo 'Авторазбор новых занятий использует бюджет OpenAI. Управление — /auto.'
