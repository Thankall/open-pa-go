"""Test only temporary workspace copies. Never use a live Codex or DSH configuration."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_commands
import test_adapters
import adapters
import vault


class PreviewTests(unittest.TestCase):
    def setUp(self):
        case = test_adapters.AdapterTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.root = case.root

    def test_path_is_not_identity_and_markers_are_private(self):
        with patch('shutil.which',return_value='/path/never/returned'), \
                patch('subprocess.Popen',side_effect=AssertionError('launched a client')), \
                patch.object(vault,'locate',side_effect=AssertionError('read vault')):
            self.assertEqual(adapters.connect()['status'],'choose')
            os.environ['CLAUDECODE'] = 'not-a-real-session'
            info = adapters.connect()
            self.assertEqual(info['client'],'claude')
            self.assertFalse(info['detection']['verified'])
            self.assertFalse(info['changed'])
            self.assertNotIn('not-a-real-session',str(info))
            self.assertNotIn('/path/never/returned',str(info))
            os.environ['DSH_INSTALL_DIR'] = 'ambiguous'
            self.assertEqual(adapters.connect()['status'],'choose')
            self.assertEqual(adapters.connect('DSH Go')['client'],'dsh')
        self.assertEqual(list(self.root.iterdir()),[self.root/'pa.py'])

    def test_client_formats_and_fallback(self):
        for name in ('Claude Code','gemini-cli','cursor','mcp'):
            server = adapters.connect(name)['preview']['mcpServers']['open-pa-go']
            self.assertEqual(server['args'],['-I','-B',str(self.root/'pa.py'),'mcp'])
            self.assertEqual(server['command'],str(Path(sys.executable).resolve()))
        local = adapters.connect('opencode')['preview']['mcp']['servers']['open-pa-go']
        self.assertEqual(local['command'],[server['command'],*server['args']])
        self.assertEqual(local['type'],'local')
        self.assertEqual(local['protocol'],'legacy')
        self.assertFalse(local['pool'])
        v1 = adapters.connect('opencode-v1')['preview']['mcp']['open-pa-go']
        self.assertEqual(v1,{'type':'local','command':local['command']})
        for name in ['openclaw','hermes','generic']:
            info = adapters.connect(name)
            self.assertEqual(info['format'],'workspace-rule')
            self.assertIn('pa.py resume',info['preview'])
        with self.assertRaises(ValueError):
            adapters.connect('unknown-agent')
        unsafe = self.root/'${sample}'
        unsafe.mkdir()
        (unsafe/'pa.py').touch()
        with patch.object(vault,'WORKSPACE',unsafe), self.assertRaises(ValueError):
            adapters.connect('claude')


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.cli = test_commands.CliTests()
        self.addCleanup(self.cli.doCleanups)
        self.cli.setUp()
        self.pa = self.cli.invoke

    @unittest.skipUnless(os.environ.get('DSH_INSTALL_DIR') and shutil.which('node'),'needs DSH and Node')
    def test_real_dsh_probe_and_sdk(self):
        self.pa('identity','--revision','0','--name','合成北星')
        self.pa('memory','add','合成自行车','--topic','lab')
        self.pa('task','add','检查车架','--topic','lab')
        data = self.cli.data/'records.json'
        before = data.read_bytes()
        config = self.pa('connect','dsh')['preview']
        script = Path(__file__).resolve().parents[1]/'lab'/'mcp_client.mjs'
        proc = subprocess.run(['node',script,json.dumps(config),Path(sys.executable).resolve()],
                              cwd=self.cli.home,env=dict(self.cli.env,DSH_INSTALL_DIR=os.environ['DSH_INSTALL_DIR']),
                              capture_output=True,text=True,timeout=40)
        self.assertEqual(proc.returncode,0,proc.stderr)
        self.assertIn('DSH probe and SDK calls OK',proc.stdout)
        self.assertEqual(data.read_bytes(),before)

    @unittest.skipUnless(os.environ.get('PA_TEST_CODEX')=='1' and shutil.which('codex'),
                         'requires explicit opt-in and a trusted local Codex CLI')
    def test_real_codex_config_parser(self):
        config = self.pa('connect','codex')['preview']
        private = self.cli.home/'test codex'
        private.mkdir()
        (private/'config.toml').write_text('[analytics]\nenabled = false\n'+config,encoding='utf8')
        env = dict(self.cli.env,CODEX_HOME=str(private),XDG_CONFIG_HOME=str(self.cli.home/'test-config'))
        proc = subprocess.run(['codex','mcp','get','open-pa-go','--json'],cwd=self.cli.home,
                              env=env,capture_output=True,text=True,timeout=20)
        self.assertEqual(proc.returncode,0,proc.stderr)
        info = json.loads(proc.stdout)
        self.assertEqual(info['name'],'open-pa-go')
        self.assertEqual(info['transport']['command'],str(Path(sys.executable).resolve()))
        self.assertEqual(info['transport']['args'],['-I','-B',str(self.cli.app/'pa.py'),'mcp'])
        self.assertFalse((self.cli.data/'records.json').exists())


if __name__ == '__main__':
    unittest.main(verbosity=2)
