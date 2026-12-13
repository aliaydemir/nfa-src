"""Serialize the Docker tag operations supplied by docker-build.sh on stdin."""

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tarfile


@contextmanager
def tag_lock(daemon_id):
    # Builders may use different logins, checkouts and tmpdir settings. Keep
    # the inode between runs. A read-only descriptor supports flock on the
    # local filesystems used by the builders and needs no shared write access.
    if not daemon_id:
        raise ValueError("Missing Docker daemon ID")
    key = hashlib.sha256(daemon_id.encode()).hexdigest()
    path = Path("/tmp") / (".nfa-docker-tags-" + key + ".lock")
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
    # Build workers can inherit umask 077. Create the read-only inode with
    # its final mode so a second user arriving concurrently can open it.
    mask = os.umask(0)
    try:
        try:
            fd = os.open(path, flags | os.O_CREAT | os.O_EXCL, 0o444)
        except FileExistsError:
            fd = os.open(path, flags)
    finally:
        os.umask(mask)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_mode & 0o222 or info.st_size):
            raise ValueError("Invalid Docker tag lock")
        fcntl.flock(fd, fcntl.LOCK_EX)
        if not os.path.samestat(info, path.lstat()):
            raise ValueError("Docker tag lock changed while waiting")
        yield fd
        if not os.path.samestat(info, path.lstat()):
            raise ValueError("Docker tag lock changed during export")
    finally:
        os.close(fd)


def verify(path, arch, release, revision):
    # A separate client can change tags without taking our lock. Check the
    # bytes being published, independently of the tags currently in Docker.
    with tarfile.open(path, "r:gz") as archive:
        image, = json.load(archive.extractfile("manifest.json"))
        tags = image["RepoTags"]
        if len(tags) != 2 or set(tags) != {"nfa:latest", "nfa:" + release}:
            raise ValueError("Unexpected NFA tags in docker save archive")
        config = json.load(archive.extractfile(image["Config"]))
        labels = config["config"]["Labels"]
        if (config["architecture"] != arch or config["os"] != "linux"
                or labels.get("version") != release
                or labels.get("org.opencontainers.image.revision") != revision):
            raise ValueError("Docker archive does not match the requested build")


def main():
    daemon_id = subprocess.check_output(
        ["sudo", "docker", "info", "--format", "{{.ID}}"],
        stdin=subprocess.DEVNULL, text=True,
    ).strip()
    with tag_lock(daemon_id) as fd:
        # Keep the lock in the child as well if the parent is interrupted.
        subprocess.run(["bash", "-c", sys.stdin.read()], stdin=subprocess.DEVNULL,
                       pass_fds=(fd,), check=True)
    verify(*sys.argv[1:])


if __name__ == "__main__":
    try:
        main()
    except (KeyError, ValueError, TypeError, OSError, tarfile.TarError,
            subprocess.CalledProcessError) as error:
        sys.exit(f"Docker build/export failed: {error}")
