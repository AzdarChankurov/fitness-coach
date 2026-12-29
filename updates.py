"""Owner-only GitHub release checks. The bot never runs privileged commands."""
import json
import os
from pathlib import Path
import secrets
import tempfile
import time
import install

VERSION = install.installed(Path(__file__).resolve().parent)


def pending(db):
    raw=db.get("update_proposal")
    if raw:
        data=json.loads(raw)
        if data["until"]>time.time():
            return data
    return None


def check(db):
    db.set("update_proposal","")
    if (db.state/install.REQUEST).exists():
        return "Заявка на обновление уже отправлена."
    try:
        version,digest=install.latest()
    except Exception:
        return ("Не удалось проверить стабильный выпуск на GitHub. Бот продолжает работу. "
                "Установлена версия "+VERSION+". Повтори /update позже.")
    if install.version(version)<=install.version(VERSION):
        return "Установлена версия "+VERSION+". Более свежих стабильных выпусков нет."
    code=str(100000+secrets.randbelow(900000))
    db.set("update_proposal",json.dumps({"version":version,"digest":digest,"code":code,
                                        "until":int(time.time())+600}))
    return (f"Доступно обновление {VERSION} → {version}.\n{install.WEB}/releases/tag/v{version}\n\n"
            "Перед заменой служба выполнит тесты и сохранит копию. Бот ненадолго перезапустится. "
            f"Для установки в течение 10 минут нажми кнопку или отправь /update {code}. Для отмены — /cancel.")


def confirm(db, code, notify):
    proposal=pending(db)
    db.set("update_proposal","")
    if not proposal or proposal["code"]!=code:
        return "Код неверный или устарел. Для новой проверки отправь /update."
    if db.cx.execute("SELECT 1 FROM gymup_review WHERE state='running'").fetchone():
        return "Сейчас идёт разбор тренировки. Дождись ответа и повтори /update."
    target=db.state/install.REQUEST
    if target.exists():
        return "Заявка уже отправлена."
    notify("Передаю запрос службе обновления. После перезапуска пришлю результат.")
    try:
        with tempfile.NamedTemporaryFile(dir=db.state,delete=False) as f:
            f.write((proposal["version"]+" "+proposal["digest"]).encode("ascii"))
        os.replace(f.name,target)
    except OSError:
        return "Не удалось создать заявку. Проверь каталог данных и fitness-coach-update.path."
    return None


def deliver(db, notify):
    result=db.state/install.RESULT
    if not result.is_file() or result.is_symlink():
        return
    with result.open("r",encoding="utf-8") as f:
        message=f.read(500)
    notify(message)
    result.unlink(missing_ok=True)
