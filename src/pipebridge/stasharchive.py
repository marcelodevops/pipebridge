"""Archive mode injected into emitted stash helpers; legacy templates stay unchanged."""

ARCHIVE_SOURCE = r'''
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
'''


def with_archive_mode(source: str, mode: str) -> str:
    """Extend definitions without changing legacy helper bytes or local entry points."""
    marker = 'if __name__ == "__main__":'
    definitions, separator, _ = source.rpartition(marker)
    if not separator:
        raise ValueError("helper has no entry point")
    return definitions + ARCHIVE_SOURCE + f'\nif __name__ == "__main__":\n    raise SystemExit(archive_main(sys.argv[1:], {mode!r}))\n'
