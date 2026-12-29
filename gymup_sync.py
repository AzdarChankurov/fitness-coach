#!/usr/bin/env python3
"""Read only the newest GymUp SQLite backup; never modify Google Drive."""
import base64
import datetime as dt
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import re
import secrets
import sqlite3
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

LOG = logging.getLogger("gymup")
REQUEST = "gymup.request"
MANUAL_TIMEOUT = 540  # a queued automatic run and a manual one, each up to 240s
FORMAT = "gymup-id-ru-1"
TOKEN_URL = "https://oauth2.googleapis.com/token"
DRIVE_URL = "https://www.googleapis.com/drive/v3/files"
MAX_BYTES = 64 * 1024 * 1024
BACKUP_NAME = re.compile(r"\d{4}\.\d{2}\.\d{2}-\d{2}\.\d{2}\.\d{2}_workout\.db")
IDENT = re.compile(r"[A-Za-z0-9_-]{1,200}")
SCHEMA = """
CREATE TABLE IF NOT EXISTS gymup_workout(
    source_id INTEGER PRIMARY KEY,
    started INTEGER NOT NULL,
    finished INTEGER NOT NULL,
    body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS gymup_review(
    job INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id INTEGER NOT NULL UNIQUE,
    started INTEGER NOT NULL,
    manual INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'queued',
    message TEXT NOT NULL DEFAULT ''
);
"""
class SyncError(Exception):
    pass

def local_db(path):
    if not path.is_file():
        raise SyncError("bot database missing")
    c = sqlite3.connect(path, timeout=30)
    c.execute("PRAGMA busy_timeout=30000")
    c.executescript(SCHEMA)
    return c

def get(c, key):
    row = c.execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
    return row[0] if row else ""

def put(c, key, value):
    c.execute("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (key,str(value)))

def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=")
def service_token(keyfile):
    key = json.loads(keyfile.read_text())
    if key.get("type") != "service_account" or not key.get("client_email") or not key.get("private_key"):
        raise SyncError("invalid service account JSON")
    now = int(time.time())
    payload = {"iss":key["client_email"], "scope":"https://www.googleapis.com/auth/drive.readonly",
               "aud":TOKEN_URL,"iat":now,"exp":now+3600}
    message = b64(b'{"alg":"RS256","typ":"JWT"}') + b"." + b64(json.dumps(payload,separators=(",",":")).encode())
    with tempfile.TemporaryDirectory() as td:
        private = Path(td)/"key.pem"
        private.write_text(key["private_key"])
        private.chmod(0o600)
        signed = subprocess.run(["/usr/bin/openssl","dgst","-sha256","-sign",str(private)],
                                input=message,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                                timeout=15,check=True).stdout
    assertion = message+b"."+b64(signed)
    body = urllib.parse.urlencode({"grant_type":"urn:ietf:params:oauth:grant-type:jwt-bearer",
                                   "assertion":assertion.decode()}).encode()
    return json_request(TOKEN_URL,body=body)["access_token"]

def json_request(url, token=None, body=None):
    headers = {"Authorization":"Bearer "+token} if token else {}
    if body is not None:
        headers["Content-Type"]="application/x-www-form-urlencoded"
    with urllib.request.urlopen(urllib.request.Request(url,data=body,headers=headers),timeout=30) as r:
        raw = r.read(2*1024*1024+1)
        if len(raw)>2*1024*1024:
            raise SyncError("response too large")
        return json.loads(raw)

def api_newest_backup(folder, token):
    if not IDENT.fullmatch(folder):
        raise SyncError("invalid folder ID")
    query={"q":f"'{folder}' in parents and trashed = false and name contains '_workout.db'",
           "fields":"nextPageToken,files(id,name,size,md5Checksum,modifiedTime,mimeType)",
           "pageSize":"1000","orderBy":"name desc"}
    latest = None
    for _ in range(20):
        data=json_request(DRIVE_URL+"?"+urllib.parse.urlencode(query),token)
        for f in data.get("files",[]):
            if BACKUP_NAME.fullmatch(f.get("name","")) and IDENT.fullmatch(f.get("id","")) and not f.get("mimeType","").startswith("application/vnd.google-apps."):
                if latest is None or (f["name"],f.get("modifiedTime",""),f["id"])>(latest["name"],latest.get("modifiedTime",""),latest["id"]):
                    latest=f
        if not data.get("nextPageToken"):
            break
        query["pageToken"]=data["nextPageToken"]
    else:
        raise SyncError("too many backup pages")
    if latest is None:
        raise SyncError("no GymUp .db found directly in folder")
    return latest

def api_download(f, token, dest):
    if int(f.get("size",0)) > MAX_BYTES:
        raise SyncError("backup exceeds 64 MiB limit")
    req=urllib.request.Request(DRIVE_URL+"/"+urllib.parse.quote(f["id"],safe="")+"?alt=media",
                               headers={"Authorization":"Bearer "+token})
    md5=hashlib.md5(usedforsecurity=False)
    count=0
    with urllib.request.urlopen(req,timeout=60) as r, dest.open("wb") as out:
        while chunk:=r.read(65536):
            count+=len(chunk)
            if count>MAX_BYTES: raise SyncError("backup exceeds 64 MiB limit")
            md5.update(chunk)
            out.write(chunk)
    if f.get("size") and count!=int(f["size"]):
        raise SyncError("download size mismatch")
    if f.get("md5Checksum") and md5.hexdigest()!=f["md5Checksum"]:
        raise SyncError("download checksum mismatch")

def parse_folder_link(url):
    u=urllib.parse.urlsplit(url)
    if u.scheme!="https" or u.netloc!="drive.google.com":
        raise SyncError("expected HTTPS Google Drive folder link")
    match=re.fullmatch(r"/drive/(?:u/\d+/)?folders/([A-Za-z0-9_-]{10,200})/?",u.path)
    if not match:
        raise SyncError("expected Google Drive folder URL")
    # gdown folder listing does not forward resourcekey in version 7.0.1.
    if urllib.parse.parse_qs(u.query).get("resourcekey"):
        raise SyncError("resource-key link needs official Drive API")
    return match.group(1)

def newest_backup(folder, destination):
    import gdown
    # Only list metadata, then select a direct child with the GymUp backup filename.
    files=gdown.download_folder(id=folder,output=str(destination),quiet=True,
                                use_cookies=False,skip_download=True,timeout=30)
    choices=[]
    for f in files:
        if isinstance(f.path,str) and BACKUP_NAME.fullmatch(f.path) and IDENT.fullmatch(f.id):
            choices.append((f.path,f.id))
    if not choices:
        raise SyncError("no GymUp .db found directly in folder")
    return max(choices)

def download(file_id,dest):
    import gdown
    result=gdown.download(id=file_id,output=str(dest),quiet=True,use_cookies=False,
                          timeout=60,retries=1)
    if not result or not dest.is_file():
        raise SyncError("backup download failed")
    if dest.stat().st_size>MAX_BYTES:
        raise SyncError("backup exceeds 64 MiB limit")
    h=hashlib.sha256()
    with dest.open("rb") as f:
        for chunk in iter(lambda:f.read(65536),b""):
            h.update(chunk)
    return h.hexdigest()

def number(value):
    return value if type(value) in (int,float) and math.isfinite(value) else None

def label(value):
    return " ".join(str(value or "").split())[:250]

def catalog():
    path = Path(__file__).with_name("gymup_ru.json")
    return json.loads(path.read_text(encoding="utf-8"))

def exercise_label(row, names):
    # Built-in Russian labels live in the app, while the SQLite backup
    # contains blank names. Always prefer a custom/renamed exercise.
    name = label(row["name"])
    if name and name.casefold() != "без названия":
        return name
    key = row["exercise_id"]
    entry = names.get(str(key))
    if entry and row["template_id"] is not None and not row["custom"]:
        return entry
    if key is not None:
        return f"Упражнение GymUp №{key}"
    return f"Упражнение из записи №{row['_id']}"

def read_workouts(path, zone):
    # No photos, profiles, notes, measurements, or unused exercise guides are read.
    with path.open("rb") as f:
        if f.read(16)!=b"SQLite format 3\x00":
            raise SyncError("not a SQLite GymUp backup")
    c=sqlite3.connect(path.resolve().as_uri()+"?mode=ro&immutable=1",uri=True)
    c.row_factory=sqlite3.Row
    try:
        c.execute("PRAGMA trusted_schema=OFF")
        c.execute("PRAGMA query_only=ON")
        if c.execute("PRAGMA quick_check(1)").fetchone()[0]!="ok":
            raise SyncError("SQLite integrity check failed")
        required={"training","workout","set_","th_exercise"}
        actual={r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not required<=actual: raise SyncError("unknown GymUp schema")
        columns={r[1] for r in c.execute("PRAGMA table_info(th_exercise)")}
        custom="e.isAddedByUser" if "isAddedByUser" in columns else "0"
        names=catalog()
        rows=[]
        for t in c.execute("SELECT _id, startDateTime, finishDateTime, name FROM training WHERE finishDateTime>0 AND startDateTime>0 ORDER BY startDateTime,_id"):
            start,end=int(t["startDateTime"]),int(t["finishDateTime"])
            if not (10**12<=start<=end<10**13):
                raise SyncError("unexpected workout timestamp")
            exercises=[]
            for w in c.execute(f"""SELECT w._id, w.th_exercise_id AS exercise_id,
                   e._id AS template_id, e.name, {custom} AS custom, w.isMeasureWeight, w.isMeasureReps,
                   w.isMeasureTime, w.isMeasureDistance FROM workout w
                   LEFT JOIN th_exercise e ON e._id=w.th_exercise_id
                   WHERE w.training_id=? ORDER BY w.order_num,w._id""",(t["_id"],)):
                sets=[]
                for s in c.execute("""SELECT weight,reps,time,distance FROM set_
                   WHERE workout_id=? AND finishDateTime>0 ORDER BY finishDateTime,_id""",(w["_id"],)):
                    values={k:number(s[k]) for k,flag in [("weight","isMeasureWeight"),("reps","isMeasureReps"),("time","isMeasureTime"),("distance","isMeasureDistance")] if w[flag] and number(s[k]) is not None}
                    if values: sets.append(values)
                if sets:
                    exercises.append({"id":w["exercise_id"], "name":exercise_label(w,names), "sets":sets})
            if not exercises:
                continue
            body={"date":dt.datetime.fromtimestamp(start/1000,zone).isoformat(timespec="minutes"),
                  "duration_minutes":round((end-start)/60000), "name":label(t["name"]), "exercises":exercises}
            rows.append((t["_id"],start,end,json.dumps(body,ensure_ascii=False,separators=(",",":"))))
        return rows
    finally:
        c.close()

def queue_newest(c, rows):
    """Run inside the import transaction, before the workout upserts."""
    if not rows:
        return False
    latest = max(rows, key=lambda row: (row[1],row[0]))
    source_id, started = latest[:2]
    saved = c.execute("SELECT max(started) FROM gymup_workout").fetchone()[0]
    watermark = max(saved or 0, int(get(c,"gymup_review_through") or 0))
    put(c,"gymup_review_through",max(watermark,started))
    # A first archive, re-import, edit, or historical backfill must not incur charges.
    if not watermark or started <= watermark or not get(c,"owner") or get(c,"auto_review")=="0":
        return False
    if c.execute("SELECT 1 FROM gymup_workout WHERE source_id=?",(source_id,)).fetchone():
        return False
    return bool(c.execute("INSERT OR IGNORE INTO gymup_review(source_id,started) VALUES(?,?)",
                          (source_id,started)).rowcount)


def forget_reviews(c):
    c.execute("DELETE FROM gymup_review")
    put(c,"gymup_last_review","")


def import_rows(c, rows, marker, filename, source_folder, *, epoch=None, ticket=""):
    with c:
        c.execute("BEGIN IMMEDIATE")
        if get(c,"gymup_paused")=="1" or (epoch is not None and get(c,"gymup_epoch")!=epoch):
            return None
        known_source=get(c,"gymup_source")
        if known_source and known_source!=source_folder:
            raise SyncError("backup source changed; review before switching")
        previous=get(c,"gymup_file")
        if get(c,"gymup_marker")!=marker:
            put(c,"gymup_confirmation","")
        reviewing=queue_newest(c,rows)
        changed=0
        for row in rows:
            changed+=c.execute("""INSERT INTO gymup_workout VALUES(?,?,?,?)
             ON CONFLICT(source_id) DO UPDATE SET started=excluded.started, finished=excluded.finished,body=excluded.body
             WHERE gymup_workout.started!=excluded.started OR gymup_workout.finished!=excluded.finished OR gymup_workout.body!=excluded.body""",row).rowcount
        put(c,"gymup_source",source_folder)
        put(c,"gymup_marker",marker)
        put(c,"gymup_file",filename)
        put(c,"gymup_last_success",dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes"))
        put(c,"gymup_error","")
        put(c,"gymup_format",FORMAT)
        if ticket and get(c,"gymup_manual")==ticket:
            msg = (f"GymUp обновлён. Добавлено или исправлено тренировок — {changed}."
                   if changed else "Проверил Google Диск. Изменений в тренировках нет.")
            if rows:
                date = json.loads(rows[-1][3])["date"]
                msg += "\nПоследняя тренировка в бэкапе — " + display_date(date) + ".\n/gymup last"
            else:
                msg += "\nВ бэкапе нет завершённых тренировок с подходами."
            if get(c,"gymup_compare")==ticket:
                msg += "\n\n"+compare_snapshot(c,rows,filename,previous)
            if reviewing:
                msg += "\n\n🤖 Пришлю разбор последней тренировки отдельным сообщением."
            put(c,"gymup_result",msg)
        return changed

def display_date(iso):
    return dt.datetime.fromisoformat(iso).strftime("%d.%m.%Y в %H:%M")


def set_paused(c, paused):
    # Invalidate any download already in flight, even if resume follows immediately.
    put(c, "gymup_epoch", secrets.token_hex(12))
    put(c, "gymup_paused", int(paused))
    put(c, "gymup_manual", "")
    put(c, "gymup_result", "")
    put(c, "gymup_requested", "")
    put(c, "gymup_compare", "")
    put(c, "gymup_confirmation", "")
    if paused:
        c.execute("DELETE FROM gymup_review WHERE manual=0")
    else:
        put(c, "gymup_marker", "")


def offer(c, action, explanation, missing=None):
    code = str(100000+secrets.randbelow(900000))
    payload = {"action":action,"code":code,"until":int(time.time())+600,
               "missing":missing or [],"marker":get(c,"gymup_marker")}
    put(c,"gymup_confirmation",json.dumps(payload))
    return (explanation + f"\n\nПодтвердить в течение 10 минут — /confirm {code}."
            "\nДля отмены нажми /cancel. На Google Диске ничего не изменится.")


def compare_snapshot(c, rows, filename, previous):
    put(c,"gymup_confirmation","")
    if not rows:
        return "Бэкап пуст. Удаление по нему запрещено, локальная история сохранена."
    current={row[0] for row in rows}
    old=[(key,start) for key,start in c.execute(
        "SELECT source_id,started FROM gymup_workout ORDER BY started") if key not in current]
    summary=f"Файл {filename}\nВ бэкапе — {len(current)}, у бота — {len(current)+len(old)}."
    if not old:
        return summary+"\nИстория совпадает."
    if previous and filename<previous:
        summary+="\nВнимание! Этот файл старее предыдущего. Проверь, что выбрана нужная копия."
    zone=ZoneInfo(os.environ.get("TZ_NAME","Asia/Krasnoyarsk"))
    dates=[dt.datetime.fromtimestamp(ms/1000,zone).strftime("%d.%m.%Y %H:%M") for _,ms in old[:8]]
    summary+=f"\nТолько у бота — {len(old)}.\n"+"\n".join(dates)
    if len(old)>8:
        summary+=f"\nИ ещё {len(old)-8}."
    return offer(c,"prune",summary+"\nУдалить из локальной истории все записи, отсутствующие в этом файле? "
                 "Старые ответы ИИ перестанут подмешиваться в новые вопросы.", [key for key,_ in old])


def request_clear(c, action):
    with c:
        c.execute("BEGIN IMMEDIATE")
        if action=="chat":
            return offer(c,action,"Забыть диалоги с ИИ в локальной базе? План, анкета, дневник, GymUp "
                         "и сообщения в Telegram сохранятся.")
        count=c.execute("SELECT COUNT(*) FROM gymup_workout").fetchone()[0]
        return offer(c,"gymup",f"Удалить все тренировки GymUp с сервера ({count}) и поставить импорт на паузу? "
                     "Анкета, план, ручные записи, напоминания и бюджет сохранятся. "
                     "Прежняя переписка перестанет включаться в запросы.")


def current_offer(c):
    raw=get(c,"gymup_confirmation")
    if raw:
        info=json.loads(raw)
        if info["until"]>time.time():
            return info
    return None


def confirm_clear(c, code):
    with c:
        c.execute("BEGIN IMMEDIATE")
        info=current_offer(c)
        put(c,"gymup_confirmation","")
        if not info or info["code"]!=code or info["marker"]!=get(c,"gymup_marker"):
            return "Подтверждение устарело или код неверен. Ничего не удалено. Повтори действие."
        action=info["action"]
        if action=="chat":
            forget_reviews(c)
            c.execute("DELETE FROM history")
            put(c,"chat_after",0)
            return "Диалоги с ИИ удалены из локальной базы. Данные GymUp и сохранённый план оставлены."
        if action=="prune":
            if get(c,"gymup_paused")=="1" or not info["missing"]:
                return "Состояние изменилось. Ничего не удалено. Повтори сверку."
            count=c.executemany("DELETE FROM gymup_workout WHERE source_id=?",
                                [(key,) for key in info["missing"]]).rowcount
            message=f"История приведена к последнему проверенному бэкапу. Удалено локальных тренировок — {count}."
        elif action=="gymup":
            c.execute("DELETE FROM gymup_workout")
            c.execute("DELETE FROM kv WHERE k GLOB 'gymup_*' AND k!='gymup_source'")
            set_paused(c,True)
            message=("История GymUp очищена. Импорт на паузе. Чтобы загрузить тренировки снова, "
                     "отправь /gymup resume и /sync.")
        else:
            return "Неизвестное действие. Ничего не удалено."
        # A previous analysis in the chat must not repopulate the context after cleanup.
        forget_reviews(c)
        put(c,"chat_after",c.execute("SELECT coalesce(max(id),0) FROM history").fetchone()[0])
        return message


def request_sync(c, state, compare=False):
    """Only Telegram's owner can reach this. No credentials or elevated commands."""
    try:
        with c:
            c.execute("BEGIN IMMEDIATE")
            if get(c, "gymup_paused") == "1":
                return "Импорт на паузе. Сначала отправь /gymup resume, затем /sync."
            if get(c, "gymup_manual"):
                return "Проверка уже запрошена. Сообщу результат отдельным сообщением."
            put(c, "gymup_manual", secrets.token_hex(12))
            put(c, "gymup_compare", get(c,"gymup_manual") if compare else "")
            put(c, "gymup_confirmation","")
            put(c, "gymup_requested", int(time.time()))
            put(c, "gymup_result", "")
            # systemd.path starts the same oneshot unit as the timer.
            # The worker acquires the SQLite lock before consuming the signal.
            try:
                (state / REQUEST).touch(mode=0o600, exist_ok=False)
            except FileExistsError:
                pass  # Reuse an unconsumed signal after a pause/restart.
        if compare:
            return "Сверяю тренировки с последним бэкапом. Обновлю подходы и покажу расхождения. Удаление только после подтверждения."
        return "Проверяю последний бэкап GymUp на Google Диске. Пришлю результат сюда."
    except (OSError, sqlite3.Error):
        return "Не удалось запросить синхронизацию. Проверь доступ к каталогу и базе бота на VPS."


def pending_result(c):
    ticket = get(c, "gymup_manual")
    if not ticket:
        return None
    result = get(c, "gymup_result")
    if not result and time.time() - int(get(c, "gymup_requested") or 0) >= MANUAL_TIMEOUT:
        result = ("Нет ответа от службы GymUp. Проверь /gymup и состояние "
                  "fitness-gymup-sync.path на VPS, затем повтори /sync.")
    return (ticket, result) if result else None


def acknowledge(c, ticket):
    with c:
        c.execute("BEGIN IMMEDIATE")
        if get(c, "gymup_manual") == ticket:
            for k in ("gymup_manual", "gymup_requested", "gymup_result", "gymup_compare"):
                put(c, k, "")


def claim(c, state):
    with c:
        c.execute("BEGIN IMMEDIATE")
        signal = state / REQUEST
        ticket = ""
        if signal.exists():
            signal.unlink()
            if not get(c, "gymup_result"):
                ticket = get(c, "gymup_manual")
        return get(c, "gymup_epoch"), ticket, get(c, "gymup_paused") == "1"


def unchanged(c, folder, marker, epoch, ticket):
    if ticket:  # /sync always downloads and parses the latest file.
        return False
    with c:
        c.execute("BEGIN IMMEDIATE")
        if get(c, "gymup_paused") == "1" or get(c, "gymup_epoch") != epoch:
            return True
        if not (get(c, "gymup_source") == folder and get(c, "gymup_format") == FORMAT
                and get(c, "gymup_marker") == marker):
            return False
        put(c, "gymup_last_success", dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes"))
        put(c, "gymup_error", "")
        return True


def synchronize(c, epoch, ticket):
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "backup.db"
        if os.environ.get("GYMUP_FOLDER_URL"):
            folder = parse_folder_link(os.environ["GYMUP_FOLDER_URL"])
            name, file_id = newest_backup(folder, Path(td) / "listing")
            marker = json.dumps([file_id, download(file_id, path)])
            if unchanged(c, folder, marker, epoch, ticket):
                return
        else:
            folder = os.environ["GYMUP_FOLDER_ID"]
            token = service_token(Path(os.environ["CREDENTIALS_DIRECTORY"]) / "google-drive.json")
            meta = api_newest_backup(folder, token)
            name = meta["name"]
            marker = json.dumps([meta["id"], meta.get("md5Checksum"),
                                 meta.get("modifiedTime"), meta.get("size")])
            if unchanged(c, folder, marker, epoch, ticket):
                return
            api_download(meta, token, path)
        rows = read_workouts(path, ZoneInfo(os.environ.get("TZ_NAME", "Asia/Krasnoyarsk")))
    changed = import_rows(c, rows, marker, name, folder, epoch=epoch, ticket=ticket)
    LOG.info("GymUp sync: completed records=%d, new or updated=%s", len(rows), changed)


def safe_error(exc):
    if isinstance(exc, SyncError):
        return str(exc)
    if isinstance(exc, urllib.error.HTTPError):
        return f"HTTP {exc.code}"
    if type(exc).__module__.startswith("gdown"):
        return "Ссылка на папку недоступна или изменился ответ Google Диска"
    return type(exc).__name__


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    state = Path(os.environ.get("STATE_DIRECTORY", "/var/lib/fitness-coach"))
    c = epoch = None
    ticket = ""
    try:
        c = local_db(state / "bot.sqlite3")
        epoch, ticket, paused = claim(c, state)
        if not paused:
            synchronize(c, epoch, ticket)
    except Exception as exc:
        # Never log links, credentials, response bodies, or diary text.
        safe = safe_error(exc)
        LOG.error("GymUp sync failed: %s", safe)
        if epoch is None:
            # Do not keep triggering systemd.path if the DB is unavailable.
            try:
                (state / REQUEST).unlink(missing_ok=True)
            except OSError:
                pass
        elif c is not None:
            try:
                with c:
                    c.execute("BEGIN IMMEDIATE")
                    if get(c, "gymup_epoch") == epoch and get(c, "gymup_paused") != "1":
                        put(c, "gymup_error", safe)
                        if ticket and get(c, "gymup_manual") == ticket:
                            put(c, "gymup_result", "Не удалось обновить GymUp. Прежние записи сохранены.\n"
                                + safe + "\nПроверь доступ к папке и журнал fitness-gymup-sync на VPS.")
            except sqlite3.Error:
                pass
        raise SystemExit(1) from None
    finally:
        if c is not None:
            c.close()


if __name__ == "__main__":
    main()
