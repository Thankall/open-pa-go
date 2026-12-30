"""Offline workspace adapter tests. Only use private scratch directories."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import adapters
import vault


class AdapterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.root = self.home / '模拟 PA'
        self.root.mkdir()
        (self.root / 'pa.py').write_text('raise AssertionError("must not execute")')
        self.start(patch.object(vault, 'WORKSPACE', self.root))
        self.start(patch.dict(os.environ, {'HOME': str(self.home), 'PATH': '',
                                          'XDG_CONFIG_HOME': str(self.home / 'conf')}, clear=True))

    def start(self, mock):
        mock.start()
        self.addCleanup(mock.stop)

    def test_doctor_only_reads_metadata(self):
        cfg = vault.config_file()
        cfg.parent.mkdir(parents=True)
        cfg.write_text('SECRET NOT JSON')
        (self.root / 'AGENTS.local.md').write_text('VERY PRIVATE')
        with patch.object(Path, 'open', side_effect=AssertionError('file opened')), \
                patch.object(vault, 'locate', side_effect=AssertionError('vault loaded')), \
                patch('subprocess.run', side_effect=AssertionError('subprocess spawned')), \
                patch('shutil.which', side_effect=lambda cmd: None if cmd == 'gh' else '/fake/' + cmd):
            result = adapters.doctor()
        text = json.dumps(result, ensure_ascii=False)
        for secret in ('SECRET', 'PRIVATE', str(self.home), '/fake/'):
            self.assertNotIn(secret, text)
        self.assertEqual(result['tools'], {'python3': True, 'git': True, 'gh': False})
        self.assertEqual(result['binding_file'], 'present')
        self.assertEqual(result['rule_files']['AGENTS.local.md'], 'present')
        self.assertNotIn('host', result)

    def test_preview_and_commands(self):
        names = {'agent': 'AGENTS.md', 'Codex': 'AGENTS.md', 'Claude Code': 'CLAUDE.md',
                 'Gemini CLI': 'GEMINI.md', 'DSH': 'AGENTS.local.md',
                 'Cursor': '.cursor/rules/open-pa-go.mdc'}
        for host, name in names.items():
            with self.subTest(host=host):
                info = adapters.install(host)
                self.assertEqual(info['status'], 'preview')
                self.assertEqual(info['target'], name)
                for cmd in ('doctor', 'init', 'context --query TEXT', 'memory add TEXT',
                            'memory search TEXT', 'review', 'mcp'):
                    self.assertIn('python3 -I -B pa.py ' + cmd, info['snippet'])
                self.assertNotIn(str(self.home), info['snippet'])
        self.assertEqual(list(self.root.iterdir()), [self.root / 'pa.py'])

    def test_existing_dsh_rule_is_preserved(self):
        path = self.root / 'AGENTS.local.md'
        path.write_text('fixture')
        with patch.object(Path, 'open', side_effect=AssertionError('opened existing rule')):
            info = adapters.install('dsh', apply=True)
        self.assertEqual(info['status'], 'exists')
        self.assertNotIn('fixture', json.dumps(info))
        self.assertEqual(adapters.uninstall('dsh', apply=True)['status'], 'preserved')
        self.assertEqual(path.read_text(), 'fixture')

    def test_install_undo_and_idempotence(self):
        for host in ('generic', 'codex', 'claude', 'gemini', 'cursor', 'dsh', 'opencode', 'skill'):
            with self.subTest(host=host):
                info = adapters.install(host, apply=True)
                rule = self.root / info['target']
                self.assertTrue(info['changed'])
                self.assertEqual(rule.read_text(), info['snippet'])
                if host == 'cursor':
                    self.assertTrue(info['snippet'].startswith('---\n'))
                    self.assertIn('alwaysApply: true', info['snippet'])
                self.assertFalse(adapters.install(host, apply=True)['changed'])
                self.assertEqual(adapters.uninstall(host)['status'], 'preview')
                self.assertTrue(rule.exists())
                self.assertTrue(adapters.uninstall(host, apply=True)['changed'])
                self.assertFalse(rule.exists())
                self.assertEqual(adapters.uninstall(host, apply=True)['status'], 'absent')

    def test_edited_or_different_rule_cannot_be_removed(self):
        adapters.install('generic', apply=True)
        self.assertFalse(adapters.uninstall('codex', apply=True)['changed'])
        rule = self.root / 'AGENTS.md'
        rule.write_text(rule.read_text() + '\nmanual addition')
        self.assertFalse(adapters.uninstall('generic', apply=True)['changed'])
        self.assertTrue(rule.read_text().endswith('manual addition'))

    def test_mcp_configuration_only(self):
        before = list(self.root.iterdir())
        result = adapters.install('mcp', apply=True)
        self.assertEqual(result, adapters.install('mcp'))
        self.assertEqual(result['config']['mcpServers']['open-pa-go'],
                         {'command':'python3','args':['-I','-B',str(self.root / 'pa.py'),'mcp']})
        self.assertFalse(adapters.uninstall('mcp', apply=True)['changed'])
        self.assertEqual(list(self.root.iterdir()), before)

    def test_reject_symlink_parent_leaf_and_broken_link(self):
        (self.root / '.cursor').symlink_to(self.home, target_is_directory=True)
        (self.root / 'AGENTS.md').symlink_to(self.home / 'missing')
        (self.root / 'CLAUDE.md').symlink_to(self.root / 'pa.py')
        for host in ('cursor', 'codex', 'claude'):
            for fn in (adapters.install, adapters.uninstall):
                with self.assertRaises(ValueError):
                    fn(host, apply=True)
        self.assertFalse((self.home / 'rules').exists())
        self.assertEqual(adapters.doctor()['rule_files']['AGENTS.md'], 'unsafe')

    def test_unsafe_root_and_unknown_host(self):
        alias = self.home / 'other'
        alias.symlink_to(self.root, target_is_directory=True)
        with patch.object(vault, 'WORKSPACE', alias), self.assertRaises(ValueError):
            adapters.install('agent', apply=True)
        with self.assertRaises(ValueError):
            adapters.install('../escape', apply=True)
        self.assertFalse((self.home / 'escape').exists())

    def test_portable_skill_is_local_only(self):
        for host in ('openclaw', 'hermes'):
            template = adapters.install(host)
            self.assertEqual(template['target'],'skills/open-pa-go/SKILL.md')
            self.assertTrue(template['snippet'].startswith('---\nname: open-pa-go\n'))
            self.assertFalse((self.root / 'skills').exists())


if __name__ == '__main__':
    unittest.main(verbosity=2)
