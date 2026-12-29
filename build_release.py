#!/usr/bin/env python3
"""Build a deterministic archive using only the deployment allowlist."""
import hashlib
from pathlib import Path
import stat
import zipfile
import install


def build():
    root=Path(__file__).resolve().parent
    version=install.installed(root)
    out=root/"dist"/install.ASSET
    out.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(out,"w") as archive:
        for name in sorted(install.RUNTIME+install.TESTS+install.DEPLOY):
            path=root/name
            if not path.is_file() or path.is_symlink():
                raise SystemExit("Missing or linked file: "+name)
            content=path.read_bytes()
            if b"\r" in content:
                raise SystemExit("Use LF line endings: "+name)
            info=zipfile.ZipInfo(name,(2026,1,1,0,0,0))
            info.create_system=3
            info.external_attr=(stat.S_IFREG | (0o755 if name.endswith(".sh") else 0o644))<<16
            info.compress_type=zipfile.ZIP_DEFLATED
            archive.writestr(info,content)
    print(f"v{version}",out.name,hashlib.sha256(out.read_bytes()).hexdigest())


if __name__=="__main__":
    build()
