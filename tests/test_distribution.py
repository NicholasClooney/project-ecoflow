"""Check the headers of the artifacts produced by the normal build command."""

import gzip
import os
from pathlib import Path
import tarfile
import unittest


@unittest.skipUnless(os.environ.get("ECOFLOW_TEST_DIST"), "Build artifacts not supplied")
class DistributionPrivacyTests(unittest.TestCase):
    def test_every_sdist_member_has_anonymous_ownership_including_pax_headers(self):
        archives = list(Path(os.environ["ECOFLOW_TEST_DIST"]).glob("*.tar.gz"))
        self.assertTrue(archives, "Run uv build before checking the distribution")
        for path in archives:
            with self.subTest(archive=path.name), tarfile.open(path) as archive:
                members = archive.getmembers()
                self.assertTrue(members)
                for member in members:
                    with self.subTest(member=member.name):
                        # Avoid printing actual account names in assertion failures.
                        self.assertTrue(member.uid == 0 and member.gid == 0,
                                        "Archive contains nonzero ownership IDs")
                        self.assertTrue(member.uname == "" and member.gname == "",
                                        "Archive contains owner/group names")
                        self.assertFalse(set(member.pax_headers) & {"uid", "gid", "uname", "gname"},
                                         "Archive contains extended ownership headers")
                self.assertFalse(set(archive.pax_headers) & {"uid", "gid", "uname", "gname"},
                                 "Archive contains global ownership headers")

            # tarfile hides PAX control records when presenting logical members;
            # check those physical headers as well, without logging identities.
            with gzip.open(path, "rb") as stream:
                while True:
                    block = stream.read(tarfile.BLOCKSIZE)
                    if not block or block == bytes(tarfile.BLOCKSIZE):
                        break
                    header = tarfile.TarInfo.frombuf(block, "utf-8", "surrogateescape")
                    self.assertTrue(header.uid == 0 and header.gid == 0,
                                    "Physical tar header contains ownership IDs")
                    self.assertTrue(header.uname == "" and header.gname == "",
                                    "Physical tar header contains owner/group names")
                    stream.seek((header.size + tarfile.BLOCKSIZE - 1) // tarfile.BLOCKSIZE
                                * tarfile.BLOCKSIZE, 1)
