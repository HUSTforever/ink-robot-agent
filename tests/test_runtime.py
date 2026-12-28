import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from capabilities.drawing.inksteps import interpreter, ROOT


class BundledRuntime(unittest.TestCase):
    def test_follows_release(self):
        digest = (ROOT.parents[1]/'交接资料/CPU环境.sha256').read_text().split()[0]
        with patch.dict(os.environ, INK_PYTHON='/tmp/not-used', CONDA_DEFAULT_ENV='inksteps'):
            self.assertEqual(interpreter(), Path.home()/'.local/share/inksteps'/f'cpu-{digest[:16]}/bin/python3.12')

    def test_mismatch_rejected(self):
        with TemporaryDirectory() as tmp, patch.object(Path,'home',return_value=Path(tmp)):
            root = Path(tmp)/'.local/share/inksteps/cpu-c25d8fe36dfbafdf'
            (root/'bin').mkdir(parents=True)
            (root/'bin/python3.12').symlink_to('/bin/false')
            (root/'.release').write_text('wrong')
            with self.assertRaisesRegex(RuntimeError, '一键复现'):
                interpreter()
