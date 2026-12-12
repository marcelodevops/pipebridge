import os
import stat

import pytest

from pipebridge.finalizerfile import MAX_FILE_BYTES, stage_file


@pytest.fixture
def roots(tmp_path):
    source = tmp_path / "source"
    destination = tmp_path / "destination"
    source.mkdir()
    destination.mkdir()
    return source, destination


def test_stages_exact_bytes_without_propagating_permissions(roots):
    source, destination = roots
    nested = source / "out"
    nested.mkdir()
    path = nested / "data.bin"
    path.write_bytes(b"\x00\xfe\r\n")
    path.chmod(0o755)

    stage_file(source, "out/data.bin", destination, "result.bin")

    target = destination / "result.bin"
    assert target.read_bytes() == path.read_bytes()
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert list(destination.iterdir()) == [target]


@pytest.mark.parametrize("kind", ["missing", "link", "directory-link", "hardlink", "fifo", "oversize"])
def test_rejects_invalid_source_without_publishing(roots, kind):
    source, destination = roots
    data = source / "data"
    relative = "data"
    if kind == "link":
        data.symlink_to(destination / "outside")
    elif kind == "directory-link":
        data.symlink_to(destination, target_is_directory=True)
        (destination / "outside").write_bytes(b"outside")
        relative = "data/outside"
    elif kind == "hardlink":
        (destination / "outside").write_bytes(b"outside")
        os.link(destination / "outside", data)
    elif kind == "fifo":
        os.mkfifo(data)
    elif kind == "oversize":
        with data.open("wb") as output:
            output.truncate(MAX_FILE_BYTES + 1)

    with pytest.raises((OSError, ValueError)):
        stage_file(source, relative, destination, "result")

    assert not (destination / "result").exists()
    assert not list(destination.glob(".pipebridge-copy-*"))


@pytest.mark.parametrize("existing_symlink", [False, True])
def test_existing_target_is_preserved(roots, existing_symlink):
    source, destination = roots
    (source / "data").write_bytes(b"new")
    target = destination / "result"
    if existing_symlink:
        (destination / "outside").write_bytes(b"old")
        target.symlink_to(destination / "outside")
    else:
        target.write_bytes(b"old")

    with pytest.raises(FileExistsError):
        stage_file(source, "data", destination, "result")

    assert target.is_symlink() is existing_symlink
    assert target.read_bytes() == b"old"
    assert not list(destination.glob(".pipebridge-copy-*"))
