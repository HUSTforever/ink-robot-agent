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

    def test_local_model_gateway_aliases(self):
        with TemporaryDirectory() as tmp, patch.dict('os.environ',{},clear=True):
            root=Path(tmp)
            (root/'config.yaml').write_text('model:\n  name: yaml-test\n  url: https://example.invalid/chat\n')
            (root/'.env').write_text(
                'LLM_API_KEY=local-dummy\n'
                'LLM_MODEL=local-general\n'
                'LLM_URL=http://127.0.0.1:11434/v1/chat/completions\n')
            s=load(root)
            self.assertEqual(s.key.get_secret_value(),'local-dummy')
            self.assertEqual(s.model.name,'local-general')
            self.assertEqual(s.model.url,'http://127.0.0.1:11434/v1/chat/completions')
            self.assertFalse(s.model.progress_feedback)

    def test_env_source_precedence_and_empty_key_override(self):
        with TemporaryDirectory() as tmp, patch.dict('os.environ', {}, clear=True):
            root = Path(tmp)
            (root/'config.yaml').write_text('model:\n  name: yaml-test\n  url: https://yaml.invalid/chat\n')
            (root/'.env').write_text(
                'LLM_API_KEY=dotenv-key\n'
                'LLM_MODEL=dotenv-new\n'
                'LLM_URL=http://127.0.0.1:9999/v1/chat/completions\n')
            with patch.dict('os.environ', {
                    'DEEPSEEK_MODEL': 'env-legacy',
                    'CHAT_URL': 'https://env.invalid/chat',
                    'DEEPSEEK_API_KEY': 'env-key'}):
                s = load(root)
                # 进程环境变量整体优先于 .env，即使使用旧别名。
                self.assertEqual(s.model.name, 'env-legacy')
                self.assertEqual(s.model.url, 'https://env.invalid/chat')
                self.assertEqual(s.key.get_secret_value(), 'env-key')
            # 显式空环境变量用于强制离线，不能被 .env 的旧密钥重新启用。
            with patch.dict('os.environ', {'LLM_API_KEY': ''}):
                s = load(root)
                self.assertEqual(s.key.get_secret_value(), '')

    def test_invalid(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/'config.yaml').write_text('robot:\n  speed: 0\n')
            with self.assertRaises(ValueError):
                load(root)

    def test_local_url_does_not_inherit_cloud_key(self):
        with TemporaryDirectory() as tmp, patch.dict('os.environ', {}, clear=True):
            root = Path(tmp)
            (root/'config.yaml').write_text('model: {}')
            (root/'.env').write_text('LLM_URL=http://localhost:8000/v1/chat/completions\nDEEPSEEK_API_KEY=cloud')
            self.assertFalse(load(root).key.get_secret_value())
