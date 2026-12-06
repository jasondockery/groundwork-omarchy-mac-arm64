"""Unit tests for scripts/groundwork-rex.py (issue 164)."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / 'scripts/groundwork-rex.py'
TEMPLATE = REPO / 'config/rex-init.lua'

spec = importlib.util.spec_from_file_location('groundwork_rex', SCRIPT)
rex_mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rex_mod)


class RexHelperTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='groundwork-rex-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home = self.root / 'home'
        self.home.mkdir()
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.env = {
            'HOME': str(self.home),
            'XDG_CONFIG_HOME': str(self.home / '.config'),
            'PATH': str(self.bin),
        }

    def stub(self, name, body):
        path = self.bin / name
        path.write_text(body)
        path.chmod(0o755)
        return path

    def seed_healthy(self, *, systemd_user=True, service_enabled=True):
        self.stub('rex', '#!/bin/sh\nif [ "$1" = --version ]; then echo "rex 0.1.0"; exit 0; fi\nexit 0\n')
        self.stub('little-arms', '#!/bin/sh\nexit 0\n')
        if systemd_user:
            enabled = '0' if service_enabled else '1'
            self.stub('systemctl', (
                '#!/bin/sh\n'
                'if [ "$1" = --user ] && [ "$2" = show-environment ]; then exit 0; fi\n'
                f'if [ "$1" = --user ] && [ "$2" = is-enabled ]; then exit {enabled}; fi\n'
                'exit 1\n'
            ))
        else:
            self.stub('systemctl', '#!/bin/sh\nexit 1\n')
        cfg = self.home / '.config/rex/init.lua'
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_bytes(TEMPLATE.read_bytes())

    def test_seed_config_creates_default_when_missing(self):
        status, word = rex_mod.seed_config(self.env)
        self.assertEqual((status, word), (0, 'seeded'))
        target = self.home / '.config/rex/init.lua'
        self.assertTrue(target.is_file())
        self.assertFalse(target.is_symlink())
        self.assertEqual(target.read_bytes(), TEMPLATE.read_bytes())

    def test_seed_config_preserves_existing_custom_file(self):
        target = self.home / '.config/rex/init.lua'
        target.parent.mkdir(parents=True, exist_ok=True)
        custom = b'-- my custom rex settings\nrex.set("resume.trust.codex", false)\n'
        target.write_bytes(custom)
        status, word = rex_mod.seed_config(self.env)
        self.assertEqual((status, word), (0, 'already-present'))
        self.assertEqual(target.read_bytes(), custom)

    def test_seed_config_refuses_symlinked_file_and_directory(self):
        outside = self.root / 'outside.lua'
        outside.write_text('-- outside\n')
        target = self.home / '.config/rex/init.lua'
        target.parent.mkdir(parents=True, exist_ok=True)
        target.symlink_to(outside)
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            status, word = rex_mod.seed_config(self.env)
        self.assertEqual((status, word), (1, ''))
        self.assertIn('symlinked Rex config file', stderr.getvalue())
        self.assertEqual(outside.read_text(), '-- outside\n')

        target.unlink()
        target.parent.rmdir()
        outside_dir = self.root / 'outside-dir'
        outside_dir.mkdir()
        target.parent.symlink_to(outside_dir)
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            status, word = rex_mod.seed_config(self.env)
        self.assertEqual((status, word), (1, ''))
        self.assertIn('symlinked Rex config directory', stderr.getvalue())
        self.assertEqual(list(outside_dir.iterdir()), [])

    def test_report_ok_when_all_components_healthy(self):
        self.seed_healthy(systemd_user=True, service_enabled=True)
        problems, summary = rex_mod.report(self.env)
        self.assertEqual(problems, [])
        self.assertEqual(summary, 'rex 0.1.0, little-arms')

    def test_report_skips_when_opted_out(self):
        omarchy = self.home / '.config/groundwork/omarchy.json'
        omarchy.parent.mkdir(parents=True, exist_ok=True)
        omarchy.write_text(json.dumps({'schema': 1, 'rex': False}))
        self.assertIsNone(rex_mod.report(self.env))

    def test_report_flags_missing_components(self):
        problems, summary = rex_mod.report(self.env)
        self.assertEqual(summary, '')
        joined = '\n'.join(problems)
        self.assertIn('rex is missing', joined)
        self.assertIn('https://pkgs.superlogical.com/rex/install.sh', joined)
        self.assertIn('little-arms is missing', joined)
        self.assertIn('omarchy pkg add little-arms', joined)
        self.assertIn('init.lua is missing', joined)

    def test_report_flags_disabled_user_service_only_when_systemd_user_active(self):
        self.seed_healthy(systemd_user=True, service_enabled=False)
        problems, _ = rex_mod.report(self.env)
        self.assertEqual(problems, ['Rex user service is not enabled. Enable it with: rex server install'])

        self.seed_healthy(systemd_user=False, service_enabled=False)
        problems, summary = rex_mod.report(self.env)
        self.assertEqual(problems, [])
        self.assertEqual(summary, 'rex 0.1.0, little-arms')

    def test_report_flags_unreadable_rex_version(self):
        self.seed_healthy(systemd_user=False)
        self.stub('rex', '#!/bin/sh\nexit 1\n')
        problems, _ = rex_mod.report(self.env)
        self.assertTrue(any('rex --version' in line for line in problems))


if __name__ == '__main__':
    unittest.main()
