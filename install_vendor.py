"""Install bundled, pinned pure-Python wheels locally, without pip or apt."""
from pathlib import Path, PurePosixPath
import hashlib
import stat
import sys
import zipfile
import json
import tempfile
import urllib.request
import urllib.parse

def fetch(manifest, dest):
    with tempfile.TemporaryDirectory() as td:
        root=Path(td)
        (root/"SHA256SUMS").write_bytes(manifest.read_bytes())
        for line in manifest.read_text().splitlines():
            digest,name=line.split("  ",1)
            project,version,*_=name.split("-")
            with urllib.request.urlopen(f"https://pypi.org/pypi/{project}/{version}/json",timeout=30) as resp:
                listing=json.loads(resp.read(2*1024*1024))
            entry=next(asset for asset in listing["urls"]
                       if asset["filename"]==name and asset["digests"]["sha256"]==digest)
            url=urllib.parse.urlsplit(entry["url"])
            if url.scheme!="https" or url.hostname!="files.pythonhosted.org":
                raise ValueError("unexpected PyPI host")
            with urllib.request.urlopen(entry["url"],timeout=45) as resp:
                data=resp.read(4*1024*1024)
            if hashlib.sha256(data).hexdigest()!=digest:
                raise ValueError("wheel download checksum mismatch")
            (root/name).write_bytes(data)
        install(root,dest)

def install(source, dest):
    if dest.exists():
        raise ValueError("destination exists")
    hashes={}
    for line in (source/"SHA256SUMS").read_text().splitlines():
        digest,name=line.split("  ",1)
        if "/" in name or not name.endswith("-py3-none-any.whl"):
            raise ValueError("unexpected wheel name")
        hashes[name]=digest
    wheels=sorted(source.glob("*.whl"))
    if set(hashes)!=set(p.name for p in wheels):
        raise ValueError("wheel manifest mismatch")
    for p in wheels:
        if hashlib.sha256(p.read_bytes()).hexdigest()!=hashes[p.name]:
            raise ValueError("wheel checksum mismatch")
    dest.mkdir(mode=0o755)
    dest.chmod(0o755)
    for p in wheels:
        with zipfile.ZipFile(p) as z:
            for info in z.infolist():
                pp=PurePosixPath(info.filename)
                mode=(info.external_attr>>16)&0xffff
                if pp.is_absolute() or ".." in pp.parts or any(x.endswith(".data") for x in pp.parts) or stat.S_ISLNK(mode):
                    raise ValueError("unsafe wheel member")
                out=dest.joinpath(*pp.parts)
                if info.is_dir():
                    out.mkdir(parents=True,exist_ok=True,mode=0o755)
                else:
                    out.parent.mkdir(parents=True,exist_ok=True,mode=0o755)
                    with out.open("xb") as f:
                        f.write(z.read(info))
                    out.chmod(0o644)
    for folder in dest.rglob("*"):
        if folder.is_dir(): folder.chmod(0o755)

if __name__=="__main__":
    fetch(Path(sys.argv[1]),Path(sys.argv[2]))
