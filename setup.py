"""Build-only sdist policy; project metadata and the wheel stay in pyproject.toml."""

import os
import tarfile

from setuptools import setup
from setuptools.command.sdist import sdist


def anonymous_member(member):
    member.uid = member.gid = 0
    member.uname = member.gname = ""
    for key in ("uid", "gid", "uname", "gname"):
        member.pax_headers.pop(key, None)
    return member


class PrivateSdist(sdist):
    def make_archive(self, base_name, format, root_dir=None, base_dir=None, owner=None, group=None):
        formats = {"tar": ("", ""), "gztar": ("gz", ".gz"),
                   "bztar": ("bz2", ".bz2"), "xztar": ("xz", ".xz")}
        if format not in formats:
            return super().make_archive(base_name, format, root_dir, base_dir, owner, group)
        compression, suffix = formats[format]
        base_name = os.path.abspath(base_name) if root_dir is not None else os.fspath(base_name)
        filename = base_name + ".tar" + suffix
        if not self.dry_run:
            self.mkpath(os.path.dirname(filename))
            # Keep setuptools' release tree, archive names and streaming errors.
            # Resolve paths without changing cwd, including when tar.add fails.
            with tarfile.open(filename, "w|" + compression) as archive:
                archive.add(os.path.join(root_dir or os.curdir, base_dir or os.curdir),
                            arcname=base_dir or os.curdir, filter=anonymous_member)
        return filename


if __name__ == "__main__":
    setup(cmdclass={"sdist": PrivateSdist})
