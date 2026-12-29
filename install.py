#!/usr/bin/env python3
"""Public installer and read-only release discovery. No GitHub token is required."""
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
import zipfile

REPO = "AzdarChankurov/fitness-coach"
OWNER_ID = 64682468
PROJECT_ID = 1516685668
WEB = "https://github.com/" + REPO
API = "https://api.github.com/repos/" + REPO
ASSET = "fitness-coach.zip"
APP = Path("/opt/fitness-coach")
STATE = Path("/var/lib/fitness-coach")
TRUSTED = Path("/usr/local/lib/fitness-coach")
REQUEST = "update.request"
RESULT = "update.result"
MAX_ZIP = 5 * 1024 * 1024
RUNTIME = ("VERSION", "bot.py", "gymup_sync.py", "auto_review.py", "fitness_menu.py",
           "training_history.py", "gymup_ru.json", "install.py", "updates.py")
DEPLOY = ("README.md","CHANGELOG.md","setup.sh","upgrade.sh","rollback.sh","install_vendor.py",
          "SHA256SUMS","fitness-coach.service","fitness-gymup-sync.path","fitness-gymup-sync.service",
          "fitness-gymup-api.service","fitness-gymup-sync.timer","fitness-coach-update.path",
          "fitness-coach-update.service")
TESTS = ("test_auto.py","test_history.py","test_upgrade.py","test_gymup.py",
         "test_menu.py","test_bot.py","test_release.py")


def version(value):
    if not isinstance(value,str) or not re.fullmatch(r"(?:0|[1-9]\d{0,6})(?:\.(?:0|[1-9]\d{0,6})){2}",value,re.ASCII):
        raise ValueError("invalid version")
    return tuple(map(int,value.split(".")))


def installed(root=APP):
    v=(root/"VERSION").read_text(encoding="ascii").strip()
    version(v)
    return v


def get(url,limit,timeout=12):
    req=urllib.request.Request(url,headers={"User-Agent":"fitness-coach-updater","Accept":"application/vnd.github+json"})
    with urllib.request.urlopen(req,timeout=timeout) as response:
        if urllib.parse.urlsplit(response.geturl()).scheme!="https":
            raise ValueError("HTTPS required")
        data=response.read(limit+1)
    if len(data)>limit:
        raise ValueError("response too large")
    return data


def latest():
    repo=json.loads(get(API,256000))
    if repo["id"]!=PROJECT_ID or repo["full_name"]!=REPO or repo["owner"]["id"]!=OWNER_ID:
        raise ValueError("repository has changed")
    info=json.loads(get(API+"/releases/latest",1024*1024))
    tag=info["tag_name"]
    if info["draft"] or info["prerelease"] or not tag.startswith("v") or info["author"]["id"]!=OWNER_ID:
        raise ValueError("not a stable release by the owner")
    v=tag[1:]
    version(v)
    assets=[asset for asset in info["assets"] if asset["name"]==ASSET]
    if len(assets)!=1:
        raise ValueError("missing package")
    asset=assets[0]
    digest=asset.get("digest") or ""
    if (asset["state"]!="uploaded" or asset["uploader"]["id"]!=OWNER_ID or
        asset["browser_download_url"]!=f"{WEB}/releases/download/{tag}/{ASSET}" or
        not 0<asset["size"]<=MAX_ZIP or not re.fullmatch("sha256:[a-f0-9]{64}",digest)):
        raise ValueError("unexpected package")
    return v,digest[7:]


def extract(data,dest,v,digest,*,runtime_only):
    if hashlib.sha256(data).hexdigest()!=digest:
        raise ValueError("package SHA-256 mismatch")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names=z.namelist()
        required=RUNTIME+TESTS+( () if runtime_only else DEPLOY )
        if len(set(names))!=len(names) or not set(required)<=set(names):
            raise ValueError("incomplete or duplicated package entries")
        if sum(f.file_size for f in z.infolist())>16*1024*1024:
            raise ValueError("unpacked package too large")
        for name in required:
            info=z.getinfo(name)
            if info.is_dir() or stat.S_ISLNK(info.external_attr>>16):
                raise ValueError("unexpected archive link")
            # No archive-provided paths, permissions, scripts or symlinks are followed.
            (dest/name).write_bytes(z.read(info))
    if installed(dest)!=v:
        raise ValueError("package version mismatch")


def package(dest,release,*,runtime_only=False):
    v,digest=release
    version(v)
    data=get(f"{WEB}/releases/download/v{v}/{ASSET}",MAX_ZIP,timeout=75)
    extract(data,dest,v,digest,runtime_only=runtime_only)


def receive():
    """Consume only a small version/digest request. Never take a URL or command from Telegram."""
    path=STATE/REQUEST
    try:
        fd=os.open(path,os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd,"rb") as f:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError("unexpected request type")
            data=f.read(200).decode("ascii")
    finally:
        path.unlink(missing_ok=True)
    v,digest=data.split()
    version(v)
    if not re.fullmatch("[a-f0-9]{64}",digest):
        raise ValueError("invalid digest")
    return v,digest


def publish_result(message):
    with tempfile.NamedTemporaryFile(dir=STATE,delete=False) as out:
        out.write(message.encode("utf-8"))
        # File contains only a version or a generic failure notice. Directory is 0700.
        os.fchmod(out.fileno(),0o644)
    os.replace(out.name,STATE/RESULT)


def apply_update():
    requested=receive()
    if not version(requested[0])>version(installed()):
        raise ValueError("no upgrade available")
    if requested!=latest():
        raise ValueError("available release changed, check again")
    with tempfile.TemporaryDirectory(prefix="fitness-update-") as directory:
        root=Path(directory)
        package(root,requested,runtime_only=True)
        # Only the locally installed root-owned script is executed with privileges.
        subprocess.run(["/bin/bash",str(TRUSTED/"upgrade.sh"),str(root)],check=True)
    publish_result("✅ Установлена версия "+installed()+". История и настройки сохранены.")


def bootstrap():
    with tempfile.TemporaryDirectory(prefix="fitness-install-") as directory:
        root=Path(directory)
        release=latest()
        if (APP/"VERSION").exists() and version(installed())>version(release[0]):
            raise ValueError("downgrade refused")
        print("Загружаю выпуск v"+release[0]+" из "+WEB,flush=True)
        package(root,release)
        # curl may own stdin. All prompts, including secrets, must read from the terminal.
        with open("/dev/tty","rb") as terminal:
            subprocess.run(["/bin/bash",str(root/"setup.sh")],cwd=root,stdin=terminal,check=True)


if __name__=="__main__":
    if sys.version_info<(3,10) or not hasattr(os,"geteuid") or os.geteuid()!=0:
        raise SystemExit("Требуются Ubuntu с systemd, sudo и Python 3.10+.")
    os.umask(0o077)
    service=sys.argv[1:]==["--apply"]
    try:
        if service:
            apply_update()
        elif sys.argv[1:]:
            raise ValueError("unknown parameters")
        else:
            bootstrap()
    except Exception as e:
        if service:
            publish_result("Обновление не завершено. Проверь /version и журнал fitness-coach-update на сервере.")
        raise SystemExit(f"Ошибка установки ({type(e).__name__}): {e}") from None
