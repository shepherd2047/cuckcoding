"""`cuckcoding update`: re-install from the published source with the installer that source ships.

Downloads the same archive install.sh / install.ps1 download (CUCKCODING_REF, CUCKCODING_TARBALL_URL,
CUCKCODING_SHA256 mean the same here), verifies it, extracts it safely into a private temp dir and runs that
tree's own installer with --no-deps (update never touches a package manager). The installer is idempotent and
swaps the app dir by rename, so running viewers keep going and your data dir, settings and hook stay as they are.
"""
import os
import re
import sys
import stat
import shutil
import hashlib
import tarfile
import zipfile
import tempfile
import subprocess
import urllib.error
import urllib.parse
import urllib.request

from . import common

REPO = "shepherd2047/cuckcoding"
MAX_BYTES = 200 * 1024 * 1024
USAGE = "usage: cuckcoding update [--check] [--ref REF]"


class UpdateError(Exception):
    """Something the user should read as one line."""


def tarball_url(ref):
    ext = "zip" if common.IS_WIN else "tar.gz"
    return "https://github.com/%s/archive/%s.%s" % (REPO, urllib.parse.quote(ref, safe="/"), ext)


def download(url, dest):
    scheme = urllib.parse.urlparse(url).scheme.lower()
    if scheme not in ("http", "https", "file"):
        raise UpdateError("unsupported download URL %r (need http, https or file)" % url[:80])
    try:
        got = 0
        with urllib.request.urlopen(url, timeout=30) as r, open(dest, "wb") as f:
            while True:
                b = r.read(1 << 16)
                if not b:
                    break
                got += len(b)
                if got > MAX_BYTES:
                    raise UpdateError("download is larger than %d MB, giving up" % (MAX_BYTES >> 20))
                f.write(b)
    except UpdateError:
        raise
    except urllib.error.HTTPError as e:
        raise UpdateError("could not download %s: HTTP %s" % (url, e.code))
    except (urllib.error.URLError, OSError, ValueError) as e:
        why = getattr(e, "reason", None) or e
        raise UpdateError("could not download %s: %s" % (url, why))


def verify_sha256(path):
    want = os.environ.get("CUCKCODING_SHA256", "").strip().lower()
    if not want:
        return
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 16), b""):
            h.update(b)
    if h.hexdigest() != want:
        raise UpdateError("SHA-256 mismatch: expected %s, got %s. Nothing was installed." % (want, h.hexdigest()))


def _parts(name):
    """Archive member name -> path parts below the archive's top folder, or None for the top folder itself.
    Absolute paths and `..` are refused (like `tar --strip-components=1`, the first component is dropped)."""
    n = name.replace("\\", "/")
    if n.startswith("/") or re.match(r"^[A-Za-z]:", n):
        raise UpdateError("unsafe path in archive: %r" % name)
    parts = [p for p in n.split("/") if p not in ("", ".")]
    if ".." in parts:
        raise UpdateError("unsafe path in archive: %r" % name)
    return parts[1:] or None


def _inside(path, root):
    path, root = os.path.realpath(path), os.path.realpath(root)
    return path == root or path.startswith(root + os.sep)


def _dest(root, parts, name):
    dest = os.path.join(root, *parts)
    if not _inside(os.path.dirname(dest), root):
        raise UpdateError("unsafe path in archive: %r" % name)
    return dest


def _write(dest, src, executable, name):
    if os.path.islink(dest):
        raise UpdateError("unsafe path in archive: %r" % name)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    with open(dest, "wb") as f:
        shutil.copyfileobj(src, f)
    os.chmod(dest, 0o755 if executable else 0o644)


def _extract_tar(path, root):
    total = 0
    with tarfile.open(path, "r:*") as tf:
        for m in tf:
            parts = _parts(m.name)
            if parts is None:
                continue
            dest = _dest(root, parts, m.name)
            if m.isdir():
                os.makedirs(dest, exist_ok=True)
            elif m.isreg():
                total += m.size
                if total > MAX_BYTES:
                    raise UpdateError("archive is larger than %d MB, giving up" % (MAX_BYTES >> 20))
                _write(dest, tf.extractfile(m), m.mode & 0o111, m.name)
            elif m.issym():
                link = m.linkname.replace("\\", "/")
                if link.startswith("/") or not _inside(os.path.join(os.path.dirname(dest), link), root):
                    raise UpdateError("symlink escapes the archive: %r -> %r" % (m.name, m.linkname))
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                os.symlink(link, dest)
            else:
                raise UpdateError("unsupported member in archive: %r" % m.name)


def _extract_zip(path, root):
    total = 0
    with zipfile.ZipFile(path) as zf:
        for zi in zf.infolist():
            parts = _parts(zi.filename)
            if parts is None:
                continue
            if stat.S_ISLNK(zi.external_attr >> 16):
                raise UpdateError("unsupported member in archive: %r" % zi.filename)
            dest = _dest(root, parts, zi.filename)
            if zi.filename.endswith("/"):
                os.makedirs(dest, exist_ok=True)
                continue
            total += zi.file_size
            if total > MAX_BYTES:
                raise UpdateError("archive is larger than %d MB, giving up" % (MAX_BYTES >> 20))
            with zf.open(zi) as src:
                _write(dest, src, (zi.external_attr >> 16) & 0o111, zi.filename)


def extract(path, root):
    os.makedirs(root)
    try:
        if tarfile.is_tarfile(path):
            _extract_tar(path, root)
        elif zipfile.is_zipfile(path):
            _extract_zip(path, root)
        else:
            raise UpdateError("the download is not a tar.gz or zip archive")
    except (tarfile.TarError, zipfile.BadZipFile, EOFError, OSError) as e:
        raise UpdateError("could not unpack the download: %s" % e)
    for need in ("lib/cc.py", "install.ps1" if common.IS_WIN else "install.sh"):
        if not os.path.isfile(os.path.join(root, *need.split("/"))):
            raise UpdateError("the download is not a cuckcoding source tree (%s missing)" % need)


def tree_version(app_or_src):
    """__version__ of a tree (installed app dir or extracted source), read from the file: never imported."""
    try:
        with open(os.path.join(app_or_src, "lib", "cuckcoding", "__init__.py"), encoding="utf-8") as f:
            m = re.search(r"""^__version__\s*=\s*["']([^"']+)["']""", f.read(), re.M)
        return m.group(1) if m else None
    except OSError:
        return None


def lib_hash(app_or_src):
    """sha256 of the lib/ tree (relative paths and bytes; __pycache__ and .pyc are ignored)."""
    base = os.path.join(app_or_src, "lib")
    if not os.path.isdir(base):
        return None
    h = hashlib.sha256()
    for d, dirs, files in os.walk(base):
        dirs[:] = sorted(x for x in dirs if x != "__pycache__")
        for n in sorted(files):
            if n.endswith(".pyc"):
                continue
            p = os.path.join(d, n)
            h.update(os.path.relpath(p, base).replace(os.sep, "/").encode("utf-8", "replace") + b"\0")
            try:
                with open(p, "rb") as f:
                    h.update(f.read())
            except OSError:
                h.update(b"?")
            h.update(b"\0")
    return h.hexdigest()


def describe(version, digest):
    return "%s (%s)" % (version or "unknown", digest[:12]) if digest else "not installed"


def fetch(ref):
    """Download, verify and unpack the source. Returns (private temp dir, source root inside it)."""
    url = os.environ.get("CUCKCODING_TARBALL_URL") or tarball_url(ref)
    tmp = tempfile.mkdtemp(prefix="cuckcoding-update-")  # mode 0700
    try:
        archive = os.path.join(tmp, "src.archive")
        download(url, archive)
        verify_sha256(archive)
        root = os.path.join(tmp, "x")
        extract(archive, root)
        return tmp, root
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def run_installer(src):
    env = dict(os.environ)
    for k in ("CUCKCODING_SRC",):  # the installer must use the tree we just verified, not another checkout
        env.pop(k, None)
    env["CUCKCODING_HOME"] = common.data_dir()
    env["CUCKCODING_APP"] = common.app_dir()
    if os.environ.get("CUCKCODING_BIN_DIR"):
        env["CUCKCODING_BIN_DIR"] = os.environ["CUCKCODING_BIN_DIR"]
    if common.IS_WIN:
        cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", os.path.join(src, "install.ps1"), "-NoDeps"]
    else:
        cmd = ["sh", os.path.join(src, "install.sh"), "--yes", "--no-deps"]
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        return subprocess.run(cmd, env=env, stdin=subprocess.DEVNULL).returncode
    except OSError as e:
        raise UpdateError("could not run the installer: %s" % e)


def main(args):
    check, ref, i = False, None, 0
    while i < len(args):
        a = args[i]
        if a in ("-h", "--help"):
            print(USAGE + "\n  re-installs cuckcoding from the published source (CUCKCODING_REF, CUCKCODING_TARBALL_URL and\n"
                  "  CUCKCODING_SHA256 work as in install.sh). --check only compares versions and installs nothing.")
            return 0
        if a == "--check":
            check = True
        elif a == "--ref" and i + 1 < len(args):
            i += 1
            ref = args[i]
        elif a.startswith("--ref="):
            ref = a[len("--ref="):]
        else:
            print("cuckcoding update: unknown argument %r\n%s" % (a, USAGE), file=sys.stderr)
            return 2
        i += 1
    ref = ref or os.environ.get("CUCKCODING_REF") or "main"
    if not ref or ref.startswith("-"):
        print("cuckcoding update: bad --ref %r" % ref, file=sys.stderr)
        return 2
    app = common.app_dir()
    before_v, before_h = tree_version(app), lib_hash(app)
    tmp = None
    try:
        tmp, src = fetch(ref)
        new_v, new_h = tree_version(src), lib_hash(src)
        if check:
            print("installed: %s" % describe(before_v, before_h))
            print("available: %s" % describe(new_v, new_h))
            if before_h == new_h:
                print("up to date")
            elif before_v and new_v and before_v != new_v:
                print("update available (%s -> %s). Run: cuckcoding update" % (before_v, new_v))
            else:
                print("update available (same version number, different files). Run: cuckcoding update")
            return 0
        print("cuckcoding: updating %s -> %s" % (before_v or "(not installed)", new_v or "unknown"))
        code = run_installer(src)
        if code != 0:
            raise UpdateError("the installer exited with status %d; see its output above" % code)
    except UpdateError as e:
        print("cuckcoding: update failed: %s" % e, file=sys.stderr)
        return 1
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
    after_v = tree_version(app)
    if before_v == after_v:
        print("cuckcoding: reinstalled version %s" % after_v)
    else:
        print("cuckcoding: updated %s -> %s" % (before_v or "(not installed)", after_v))
    print("Open viewers keep running the old code: press q in each and start it again.")
    print("Claude Code may need a restart to pick up hook changes.")
    return 0
