"""Pipebridge bounded single-job stash helper."""

import os
import re
import shutil
import sys
from pathlib import Path

STASH_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
LITERAL_SEG_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def _valid_glob(pattern: str) -> bool:
    if not pattern or "\\" in pattern or pattern.startswith("/") or pattern.endswith("/"):
        return False
    for seg in pattern.split("/"):
        if seg in ("", ".", ".."):
            return False
        if seg in ("*", "**"):
            continue
        if LITERAL_SEG_RE.fullmatch(seg) is None:
            return False
    return True


def _match_segments(pat_segs: list[str], path_segs: list[str]) -> bool:
    if not pat_segs:
        return not path_segs
    if pat_segs[0] == "**":
        return _match_segments(pat_segs[1:], path_segs) or (
            bool(path_segs) and _match_segments(pat_segs, path_segs[1:])
        )
    if not path_segs:
        return False
    if pat_segs[0] == "*" or pat_segs[0] == path_segs[0]:
        return _match_segments(pat_segs[1:], path_segs[1:])
    return False


def _matches(pattern: str, rel_posix: str) -> bool:
    return _match_segments(pattern.split("/"), rel_posix.split("/"))


def _can_descendant_match(pat_segs: list[str], dir_segs: list[str]) -> bool:
    if not dir_segs:
        return bool(pat_segs)
    if not pat_segs:
        return False
    if pat_segs[0] == "**":
        return _can_descendant_match(pat_segs[1:], dir_segs) or _can_descendant_match(
            pat_segs, dir_segs[1:]
        )
    if pat_segs[0] == "*" or pat_segs[0] == dir_segs[0]:
        return _can_descendant_match(pat_segs[1:], dir_segs[1:])
    return False


def _all_descendants_match(pat_segs: list[str], dir_segs: list[str]) -> bool:
    if pat_segs == ["**"]:
        return True
    if not pat_segs or not dir_segs:
        return False
    if pat_segs[0] == "**":
        return _all_descendants_match(pat_segs[1:], dir_segs) or _all_descendants_match(
            pat_segs, dir_segs[1:]
        )
    if pat_segs[0] == "*" or pat_segs[0] == dir_segs[0]:
        return _all_descendants_match(pat_segs[1:], dir_segs[1:])
    return False


def _symlink_dir_could_match(includes: str, excludes: str | None, rel_posix: str) -> bool:
    dir_segs = rel_posix.split("/")
    inc_segs = includes.split("/")
    if not (_matches(includes, rel_posix) or _can_descendant_match(inc_segs, dir_segs)):
        return False
    if excludes is not None:
        exc_segs = excludes.split("/")
        if _all_descendants_match(exc_segs, dir_segs):
            return False
    return True


def main(argv: list[str]) -> int:
    if len(argv) not in (2, 3):
        print("pipebridge-stash: usage: pipebridge_stash.py <name> <includes> [excludes]", file=sys.stderr)
        return 2
    name, includes = argv[0], argv[1]
    excludes = argv[2] if len(argv) == 3 else None
    if STASH_NAME_RE.fullmatch(name) is None:
        print(f"pipebridge-stash: invalid stash name: {name}", file=sys.stderr)
        return 2
    if not _valid_glob(includes):
        print(f"pipebridge-stash: invalid includes glob: {includes}", file=sys.stderr)
        return 2
    if excludes is not None and not _valid_glob(excludes):
        print(f"pipebridge-stash: invalid excludes glob: {excludes}", file=sys.stderr)
        return 2

    ws_env = os.environ.get("GITHUB_WORKSPACE", "")
    rt_env = os.environ.get("RUNNER_TEMP", "")
    if not ws_env or not rt_env:
        print("pipebridge-stash: GITHUB_WORKSPACE and RUNNER_TEMP must be set", file=sys.stderr)
        return 2

    workspace = Path(ws_env).resolve()
    rt_root = Path(rt_env).resolve()
    custom_root = os.environ.get("PIPEBRIDGE_STASH_ROOT", "")
    if custom_root:
        stash_root = Path(custom_root).resolve()
        try:
            stash_root.relative_to(rt_root)
        except ValueError:
            print(f"pipebridge-stash: PIPEBRIDGE_STASH_ROOT escapes RUNNER_TEMP: {stash_root}", file=sys.stderr)
            return 2
    else:
        stash_root = rt_root / "pipebridge-stash"
    dest = stash_root / name
    try:
        dest.resolve().relative_to(stash_root)
    except ValueError:
        print(f"pipebridge-stash: stash destination escapes root: {dest}", file=sys.stderr)
        return 2
    if dest.exists() or dest.is_symlink():
        print(f"pipebridge-stash: stash destination already exists: {name}", file=sys.stderr)
        return 2

    matched: list[tuple[Path, Path]] = []
    for dirpath, dirnames, filenames in os.walk(workspace, followlinks=False):
        dirnames.sort()
        filenames.sort()
        cur_dir = Path(dirpath)
        for dname in dirnames:
            cand = cur_dir / dname
            if cand.is_symlink():
                rel = cand.relative_to(workspace).as_posix()
                if _symlink_dir_could_match(includes, excludes, rel):
                    print(f"pipebridge-stash: symlink matched: {rel}", file=sys.stderr)
                    return 2
        for fname in filenames:
            cand = cur_dir / fname
            rel_path = cand.relative_to(workspace)
            rel = rel_path.as_posix()
            if not _matches(includes, rel):
                continue
            if excludes is not None and _matches(excludes, rel):
                continue
            if cand.is_symlink():
                print(f"pipebridge-stash: symlink matched: {rel}", file=sys.stderr)
                return 2
            try:
                cand.resolve().relative_to(workspace)
            except ValueError:
                print(f"pipebridge-stash: path escapes workspace: {rel}", file=sys.stderr)
                return 2
            if not cand.is_file():
                continue
            matched.append((cand, rel_path))

    if not matched:
        print("pipebridge-stash: no files matched", file=sys.stderr)
        return 1

    created = False
    try:
        dest.mkdir(parents=True, exist_ok=False)
        created = True
        for src_file, rel_path in matched:
            target = dest / rel_path
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, target)
    except OSError as exc:
        if created:
            shutil.rmtree(dest, ignore_errors=True)
        print(f"pipebridge-stash: failed copying files: {exc}", file=sys.stderr)
        return 1
    return 0



# Validated cross-job stash transport. Never extract tar members directly.
import gzip
import stat
import tarfile
import tempfile
import zlib

ARCHIVE_ERRORS = (OSError, tarfile.TarError, EOFError, zlib.error)


def _archive_root(kind):
    rt = Path(os.environ["RUNNER_TEMP"]).resolve()
    custom = os.environ.get("PIPEBRIDGE_STASH_ROOT")
    root = Path(custom) / kind if custom else rt / ("pipebridge-" + kind)
    root = root.absolute()
    root.relative_to(rt)
    cur = rt
    for part in root.relative_to(rt).parts:
        cur = cur / part
        if cur.is_symlink() or (cur.exists() and not cur.is_dir()):
            raise OSError("invalid stash staging parent: " + str(cur))
    return root


def _archive_target(workspace, name):
    parts = name.split("/")
    if not name or name.startswith("/") or "\\" in name or "\x00" in name or any(p in ("", ".", "..") for p in parts):
        raise ValueError("invalid archive path: " + repr(name))
    target = workspace.joinpath(*parts)
    cur = workspace
    for part in parts[:-1]:
        cur = cur / part
        if cur.is_symlink() or (os.path.lexists(cur) and not stat.S_ISDIR(cur.lstat().st_mode)):
            raise ValueError("invalid destination parent: " + name)
    if target.is_symlink() or (os.path.lexists(target) and not stat.S_ISREG(target.lstat().st_mode)):
        raise ValueError("invalid destination: " + name)
    target.resolve().relative_to(workspace)
    return target


def _archive_pack(name, includes, excludes, keep_local):
    workspace = Path(os.environ["GITHUB_WORKSPACE"]).resolve()
    staging = _archive_root("stash-archive") / name
    if os.path.lexists(staging):
        raise ValueError("stash archive already exists: " + name)
    selected = []
    for root, dirs, files in os.walk(workspace, followlinks=False):
        root = Path(root)
        for entry in dirs:
            candidate = root / entry
            rel = candidate.relative_to(workspace).as_posix()
            if candidate.is_symlink() and _symlink_dir_could_match(includes, excludes, rel):
                raise ValueError("symlink matched: " + rel)
        for entry in files:
            candidate = root / entry
            rel = candidate.relative_to(workspace).as_posix()
            if not _matches(includes, rel) or (excludes and _matches(excludes, rel)):
                continue
            if candidate.is_symlink() or not stat.S_ISREG(candidate.lstat().st_mode):
                raise ValueError("symlink or non-regular file matched: " + rel)
            candidate.resolve().relative_to(workspace)
            selected.append((rel, candidate))
    if not selected:
        print("pipebridge-stash: no files matched", file=sys.stderr)
        return 1
    staging.mkdir(parents=True)
    try:
        with tarfile.open(staging / "stash.tar.gz", "w:gz", format=tarfile.PAX_FORMAT) as archive:
            for rel, candidate in sorted(selected):
                # O_NOFOLLOW prevents a selected regular file becoming a symlink before open.
                fd = os.open(candidate, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
                with os.fdopen(fd, "rb") as stream:
                    source_stat = os.fstat(stream.fileno())
                    if not stat.S_ISREG(source_stat.st_mode):
                        raise OSError("selected file is no longer regular: " + rel)
                    info = tarfile.TarInfo(rel)
                    info.size = source_stat.st_size
                    info.mode = source_stat.st_mode & 0o0777
                    info.mtime = int(source_stat.st_mtime)
                    info.uid = info.gid = 0
                    info.uname = info.gname = ""
                    archive.addfile(info, stream)
        if keep_local:
            args = [name, includes] + ([excludes] if excludes is not None else [])
            code = main(args)
            if code:
                shutil.rmtree(staging, ignore_errors=True)
                return code
    except ARCHIVE_ERRORS:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return 0


def _restore_member(archive, member, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=".pipebridge-unstash-", suffix=".tmp", dir=target.parent)
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as dest:
            source = archive.extractfile(member)
            if source is None:
                raise tarfile.ReadError("missing member payload")
            count = 0
            with source:
                while True:
                    block = source.read(1024 * 1024)
                    if not block:
                        break
                    dest.write(block)
                    count += len(block)
            if count != member.size:
                raise EOFError("truncated member: " + member.name)
        os.chmod(temp, member.mode & 0o0777)
        # Recheck every ancestor before replacing, not just the immediate parent.
        _archive_target(Path(os.environ["GITHUB_WORKSPACE"]).resolve(), member.name)
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)


def _archive_restore(name):
    workspace = Path(os.environ["GITHUB_WORKSPACE"]).resolve()
    staging = _archive_root("unstash-archive") / name
    path = staging / "stash.tar.gz"
    if staging.is_symlink() or path.is_symlink():
        raise ValueError("symlink in archive staging")
    if not path.is_file():
        print("pipebridge-unstash: stash archive not found: " + name, file=sys.stderr)
        return 1
    path.resolve().relative_to(_archive_root("unstash-archive"))
    archive = None
    try:
        # Read through the gzip trailer too: tar end markers alone need not validate CRC.
        with gzip.open(path, "rb") as compressed:
            while compressed.read(1024 * 1024):
                pass
        archive = tarfile.open(path, "r:gz")
        members = archive.getmembers()
        if not members:
            raise ValueError("empty stash archive")
        names = set()
        targets = []
        for member in members:
            if not member.isreg() or member.size < 0:
                raise ValueError("non-regular archive entry: " + member.name)
            target = _archive_target(workspace, member.name)
            if member.name in names:
                raise ValueError("duplicate archive entry: " + member.name)
            names.add(member.name)
            targets.append((member, target))
        for name_in_archive in names:
            parts = name_in_archive.split("/")
            if any("/".join(parts[:i]) in names for i in range(1, len(parts))):
                raise ValueError("archive file/parent collision: " + name_in_archive)
    except (ValueError, *ARCHIVE_ERRORS) as exc:
        if archive is not None:
            archive.close()
        shutil.rmtree(staging, ignore_errors=True)
        print(f"pipebridge-unstash: corrupt or unreadable stash archive '{name}': {exc}", file=sys.stderr)
        return 2
    try:
        for member, target in targets:
            try:
                _restore_member(archive, member, target)
            except (ValueError, *ARCHIVE_ERRORS) as exc:
                print(f"pipebridge-unstash: failed restoring '{member.name}' from stash '{name}': {exc}", file=sys.stderr)
                return 1
    finally:
        archive.close()
        shutil.rmtree(staging, ignore_errors=True)
    return 0


def archive_main(argv, mode):
    if not argv or argv[0] != "--archive":
        return main(argv)
    args = argv[1:]
    keep_local = mode == "stash" and args[:1] == ["--keep-local"]
    if keep_local:
        args = args[1:]
    prefix = "pipebridge-" + mode
    if (mode == "stash" and len(args) not in (2, 3)) or (mode == "unstash" and len(args) != 1):
        print(prefix + ": invalid archive arguments", file=sys.stderr)
        return 2
    if STASH_NAME_RE.fullmatch(args[0]) is None:
        print(prefix + ": invalid stash name", file=sys.stderr)
        return 2
    if mode == "stash" and (not _valid_glob(args[1]) or (len(args) == 3 and not _valid_glob(args[2]))):
        print(prefix + ": invalid stash glob", file=sys.stderr)
        return 2
    try:
        if mode == "stash":
            return _archive_pack(args[0], args[1], args[2] if len(args) == 3 else None, keep_local)
        return _archive_restore(args[0])
    except ValueError as exc:
        print(prefix + ": " + str(exc), file=sys.stderr)
        return 2
    except (KeyError, *ARCHIVE_ERRORS) as exc:
        print(prefix + ": archive I/O failure: " + str(exc), file=sys.stderr)
        return 1

if __name__ == "__main__":
    raise SystemExit(archive_main(sys.argv[1:], 'stash'))
