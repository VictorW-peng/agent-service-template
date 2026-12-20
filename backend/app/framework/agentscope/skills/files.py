"""Copy regular files once, checking identity at open and before publishing a package."""
import os
import shutil
import stat
from contextlib import contextmanager


def stamp(info):
    # Windows Python 3.13 reports different ctimes through lstat and fstat.
    changed = info.st_birthtime_ns if os.name == "nt" else info.st_ctime_ns
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, changed


def inspect_path(path):
    info = path.lstat()
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("reparse_point")
    if stat.S_ISDIR(info.st_mode):
        return True, stamp(info)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("unsafe_file")
    return False, stamp(info)


def check_directory(directory):
    for path in (*reversed(directory.parents), directory):
        if not inspect_path(path)[0]:
            raise ValueError("invalid_directory")


@contextmanager
def checked_file(path, expected):
    with path.open("rb") as stream:
        if stamp(os.fstat(stream.fileno())) != expected:
            raise ValueError("file_changed")
        yield stream
        if stamp(os.fstat(stream.fileno())) != expected or inspect_path(path) != (False, expected):
            raise ValueError("file_changed")


def inventory(folder):
    check_directory(folder)
    files = {folder: inspect_path(folder)}

    def scan(directory):
        for path in directory.iterdir():
            files[path] = inspect_path(path)
            if files[path][0]:
                scan(path)

    scan(folder)
    return files


def copy_package(source, destination):
    before = inventory(source)
    for path, (directory, expected) in before.items():
        target = destination / path.relative_to(source)
        if directory:
            target.mkdir()
        else:
            with checked_file(path, expected) as stream, target.open("xb") as output:
                shutil.copyfileobj(stream, output)
    if inventory(source) != before:
        raise ValueError("package_changed")
