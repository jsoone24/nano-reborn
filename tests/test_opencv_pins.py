# SPDX-License-Identifier: MIT
"""The commit ids recorded for the OpenCV archives are those of the archives, not of the annotated tags."""
import gzip
from pathlib import Path
import sys
import tarfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from nano_reborn_sdk import opencv, opencv5  # noqa: E402

DL = ROOT / 'artifacts/nano-reborn-sdk/src/dl'


class OpencvPins(unittest.TestCase):
    def test_commit_is_the_commit_behind_the_tag(self):
        # git ls-remote https://github.com/opencv/opencv 'refs/tags/4.14.0^{}'
        self.assertEqual(opencv.OPENCV[2], '0654a42e19215ef25b1d367d822f3c630447e7c7')

    def test_commit_is_the_one_the_archive_names(self):
        """git archive writes the commit id into the first header of the tar file."""
        rows = [('opencv-4.14.0.tar.gz', opencv.OPENCV[2]), (opencv5.CONTRIB[1], opencv5.CONTRIB[4])]
        rows = [(DL / name, commit) for name, commit in rows if (DL / name).is_file()]
        if not rows:
            self.skipTest('the archives are not downloaded')
        for path, commit in rows:
            with gzip.open(path) as f, tarfile.open(fileobj=f, mode='r|') as t:
                self.assertEqual(t.pax_headers.get('comment'), commit, path.name)


if __name__ == '__main__':
    unittest.main()
