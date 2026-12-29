import hashlib
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from helpers import load

pb = load("pull-backups")
NOW = datetime(2026, 12, 28, 12, 0)


class Pull(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dest = Path(temp.name) / "copies"
        self.files = {"firefly-20261227-040000.dump": b"one"}
        self.bad = False

    def remote(self, command):
        if "sha256sum" in command:
            return "".join("%s  /p/%s\n" % (hashlib.sha256(d).hexdigest(), n) for n, d in self.files.items()).encode()
        if "jsonpath" in command:
            return b"desktop-worker2 /var/local-path-provisioner/pvc-1_firefly_firefly-backup"
        name = command.rsplit("/", 1)[1]
        return b"broken" if self.bad else self.files[name]

    def run_main(self):
        with mock.patch.object(pb, "DEST", self.dest), mock.patch.object(pb, "remote", self.remote), \
                mock.patch.object(pb, "now", lambda: NOW), mock.patch.object(pb, "notify") as notify:
            code = pb.main()
        return code, notify.called

    def names(self):
        return sorted(p.name for p in self.dest.iterdir())

    def test_copies_once_and_keeps_the_newest(self):
        self.files = {"firefly-202612%02d-040000.dump" % d: b"%d" % d for d in range(1, 29)}
        self.assertEqual(self.run_main(), (0, False))
        self.assertEqual(len(self.names()), pb.KEEP)
        self.assertEqual(self.names()[-1], "firefly-20261228-040000.dump")
        self.assertEqual(self.run_main(), (0, False))

    def test_bad_copy_is_dropped(self):
        self.bad = True
        self.assertEqual(self.run_main(), (1, True))
        self.assertEqual(self.names(), [])

    def test_offline_is_quiet_until_the_copy_is_old(self):
        self.run_main()
        with mock.patch.object(self, "remote", side_effect=pb.PullError("offline")):
            self.assertEqual(self.run_main(), (1, False))
            (self.dest / "firefly-20261227-040000.dump").rename(self.dest / "firefly-20261201-040000.dump")
            self.assertEqual(self.run_main(), (1, True))

    def test_full_disk_notifies(self):
        with mock.patch.object(Path, "write_bytes", side_effect=OSError(28, "No space left")):
            self.assertEqual(self.run_main(), (1, True))

    def test_unexpected_names_and_paths_are_refused(self):
        self.files = {"firefly-$(id).dump": b"x"}
        self.assertEqual(self.run_main()[0], 1)
        with mock.patch.object(self, "remote", return_value=b"node; id /x"):
            self.assertEqual(self.run_main()[0], 1)


if __name__ == "__main__":
    unittest.main()
