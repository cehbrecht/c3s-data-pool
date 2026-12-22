"""Install only the four verified IPSL downloads from compare_giss.py on Levante.

Run from the repository root with .conda-env/bin/python scripts/replace_giss.py
giss-comparison-edh7elnn [--apply]. Keep other writers off these paths during the run.
"""

import argparse
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path

from compare_giss import FILES, ROOT, checksum, relative_path


def inspect_file(path, size, allowed):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size != size:
        raise ValueError(f"expected regular file of {size} bytes: {path}")
    digest = checksum(path)
    if digest not in allowed:
        raise ValueError(f"unexpected SHA-256 {digest}: {path}")
    return info, digest


def destination(root, name):
    path = root / name
    if path.parent.resolve(strict=True) != path.parent:
        raise ValueError(f"symlink in target path: {path}")
    return path


def copy_verified(source, output, size, digest):
    with source.open("rb") as stream:
        shutil.copyfileobj(stream, output, length=1024 * 1024)
    output.flush()
    os.fsync(output.fileno())
    inspect_file(Path(output.name), size, {digest})


def replace(downloads, apply=False):
    root = ROOT.resolve(strict=True)
    downloads = downloads.resolve(strict=True)
    if not downloads.is_dir() or downloads.is_relative_to(root):
        raise ValueError("use a comparison directory outside the data pool")
    pending = []
    targets = []
    for exp, var, period, size, expected, scanned in FILES:
        path = destination(root, relative_path(exp, var, period))
        source = downloads / path.name
        inspect_file(source, size, {expected})
        info, actual = inspect_file(path, size, {expected, scanned})
        targets.append((path, size, expected))
        if actual == expected:
            print(f"ALREADY VERIFIED {path.name}")
            continue
        if not os.access(path.parent, os.W_OK | os.X_OK):
            raise PermissionError(f"cannot replace entries in {path.parent}")
        pending.append((path, source, info, size, expected, scanned))
        print(f"REPLACE {path} links={info.st_nlink} mode={stat.S_IMODE(info.st_mode):o}")

    if not apply:
        print(f"DRY RUN verified_inputs={len(targets)} planned={len(pending)} no changes")
        return

    staged = []
    try:
        # Verify all staged IPSL copies before replacing any target.
        for path, source, info, size, expected, scanned in pending:
            with tempfile.NamedTemporaryFile(
                dir=path.parent, prefix=".giss-", suffix=".part", delete=False
            ) as output:
                temp = Path(output.name)
                staged.append((path, temp, info, size, expected, scanned))
                copy_verified(source, output, size, expected)
                if os.fstat(output.fileno()).st_gid != info.st_gid:
                    os.fchown(output.fileno(), -1, info.st_gid)
                os.fchmod(output.fileno(), info.st_mode & 0o777)
                os.fsync(output.fileno())

        for path, temp, info, size, expected, scanned in staged:
            destination(root, path.relative_to(root))
            current, _ = inspect_file(path, size, {scanned})
            if not os.path.samestat(info, current) or current.st_ctime_ns != info.st_ctime_ns:
                raise ValueError(f"target changed during staging: {path}")
            # Only replace this directory entry. Never write through a shared inode.
            os.replace(temp, path)
            inspect_file(path, size, {expected})
            print(f"INSTALLED {path.name} sha256={expected}", flush=True)
    finally:
        for _, temp, *_ in staged:
            temp.unlink(missing_ok=True)

    for path, size, expected in targets:
        inspect_file(path, size, {expected})
    print(f"SUCCESS verified={len(targets)} replaced={len(pending)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("downloads", type=Path, help="directory containing verified IPSL .nc files")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="check inputs only (default)")
    mode.add_argument("--apply", action="store_true", help="replace and verify without backups")
    args = parser.parse_args()
    try:
        replace(args.downloads, args.apply)
    except (OSError, ValueError, RuntimeError) as exc:
        sys.exit(f"STOPPED: {exc}. Run --dry-run to check the current files before retrying.")


if __name__ == "__main__":
    main()
