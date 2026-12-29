#!/usr/bin/env bash
# Restore only code, preserving any activity after the backup.
set -euo pipefail
cd -- "$(dirname -- "$0")"
[[ $EUID -eq 0 && $PWD == /var/backups/fitness-coach/* && -f .ready && -s bot.py ]] || {
    echo 'Запусти rollback.sh по пути из вывода установщика через sudo.'
    exit 1
}
app=/opt/fitness-coach
watch=fitness-gymup-sync.path
if [[ -f /etc/systemd/system/$watch ]]; then systemctl stop "$watch"; fi
systemctl stop fitness-gymup-sync.timer
systemctl stop fitness-gymup-sync.service
systemctl stop fitness-coach.service
for name in VERSION bot.py gymup_sync.py auto_review.py fitness_menu.py training_history.py gymup_ru.json install.py updates.py .release.sha256; do
    if [[ -f "$name" ]]; then
        install -m 0644 "$name" "$app/"
    else
        rm -f -- "$app/$name"
    fi
done
if [[ ! -f .had-watch && -f /etc/systemd/system/$watch ]]; then
    systemctl disable "$watch"
    rm -f -- "/etc/systemd/system/$watch"
    systemctl daemon-reload
fi
if [[ -f .watch-active ]]; then systemctl start "$watch"; fi
if [[ ! -f VERSION && -f /etc/systemd/system/fitness-coach-update.path ]]; then
    systemctl disable --now fitness-coach-update.path
fi
systemctl start fitness-coach.service
if [[ -f .timer-active ]]; then systemctl start fitness-gymup-sync.timer; fi
echo 'Восстановлен прежний код. Текущая база и настройки сохранены.'
