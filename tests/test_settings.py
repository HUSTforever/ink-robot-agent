import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import patch
from settings import load

class ConfigTests(unittest.TestCase):
    def test_precedence(self):
        with TemporaryDirectory() as tmp, patch.dict('os.environ',{},clear=True):
            root=Path(tmp)
            (root/'config.yaml').write_text('model:\n  name: yaml-test\n')
            (root/'.env').write_text('DEEPSEEK_API_KEY=dummy\nDEEPSEEK_MODEL=dotenv-test\n')
            s=load(root)
            self.assertEqual(s.key.get_secret_value(),'dummy')
            self.assertNotIn('dummy',repr(s))
            self.assertEqual(s.model.name,'dotenv-test')
            with patch.dict('os.environ',DEEPSEEK_MODEL='override'):
                self.assertEqual(load(root).model.name,'override')

    def test_invalid(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/'config.yaml').write_text('robot:\n  speed: 0\n')
            with self.assertRaises(ValueError):
                load(root)
