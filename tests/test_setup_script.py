"""setup.sh, run with stand-ins for docker, curl and ip, in a folder of its own"""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCKER = """case "$*" in
  info*) exit "${DOCKER_OFF:-0}" ;;
  "container inspect"*) echo "$INSTALLED"; [ -n "$INSTALLED" ] ;;  # a blank line when there is none, as docker does
  "ps -q"*) echo "$FETCHTVWEB" ;;
  "compose ps"*) echo "$RUNNING" ;;
  "compose build"*) echo "the build says this"; exit "${BUILD:-0}" ;;
  "compose up"*) echo started > started ;;
esac"""
# nothing answers on a port unless it is in $BUSY; TMDB knows one key
CURL = """case "$*" in
  *"-K -"*) grep -q goodkey && printf 200 || printf 401 ;;
  *"--noproxy *"*:"$BUSY"/*) exit 0 ;;
  *) exit 7 ;;
esac"""
IP = 'echo "1.1.1.1 via 192.168.1.1 dev eth0 src 192.168.1.10 uid 1000"'
# not on Windows, whatever computer the tests run on
GREP = f'case "$*" in *microsoft*) exit 1 ;; esac\nexec {shutil.which("grep")} "$@"'


@unittest.skipUnless(shutil.which('sh') and os.name == 'posix', 'needs a POSIX shell')
class SetupScriptTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        for name in ('setup.sh', '.env.example'):
            shutil.copy(ROOT / name, self.folder)
        programs = {'docker': DOCKER, 'curl': CURL, 'ip': IP, 'grep': GREP,
                    'id': 'echo 1234', 'readlink': 'echo /usr/share/zoneinfo/Etc/GMT'}
        (self.folder / 'bin').mkdir()
        for name, body in programs.items():
            path = self.folder / 'bin' / name
            path.write_text(f'#!/bin/sh\n{body}\n')
            path.chmod(0o755)

    def run_it(self, *answers, **env):
        done = subprocess.run(['sh', 'setup.sh'], cwd=self.folder, input=''.join(a + '\n' for a in answers), text=True,
                              capture_output=True, timeout=30, check=False,
                              env={'PATH': f"{self.folder / 'bin'}:{os.environ['PATH']}", 'BUSY': 'none', **env})
        return done.returncode, done.stdout + done.stderr

    def settings(self):
        lines = (self.folder / '.env').read_text().splitlines()
        return dict(line.split('=', 1) for line in lines if line and not line.startswith('#'))

    def test_a_new_user(self):
        status, said = self.run_it('badkey', 'goodkey', '')
        self.assertEqual(status, 0, said)
        self.assertEqual(self.settings(), {'BIND_ADDRESS': '192.168.1.10', 'TMDB_API_KEY': 'goodkey', 'TZ': 'Etc/GMT',
                                           'PUID': '1234', 'PGID': '1234'})
        for text in ('does not accept that key', 'http://192.168.1.10:5006/guide', 'http://192.168.1.10:5006/guide.xml'):
            self.assertIn(text, said)
        self.assertEqual((self.folder / '.env').stat().st_mode & 0o777, 0o600)
        self.assertTrue((self.folder / 'data').is_dir())
        self.assertTrue((self.folder / 'started').exists())
        self.assertFalse((self.folder / 'setup.log').exists())

        before = (self.folder / '.env').read_text()
        status, said = self.run_it(RUNNING='yes', BUSY='5006')  # again: nothing is missing, and it has its port
        self.assertEqual((status, (self.folder / '.env').read_text()), (0, before), said)

    def test_what_is_set_already_is_kept(self):
        (self.folder / 'data').mkdir()
        given = 'BIND_ADDRESS=192.168.5.9\nTMDB_API_KEY=mine\nTZ=UTC\nPUBLIC_URL=http://guide.example.lan/\n'
        (self.folder / '.env').write_text(given)
        status, said = self.run_it()
        self.assertEqual((status, (self.folder / '.env').read_text()), (0, given), said)
        self.assertIn(' http://guide.example.lan/guide\n', said)

    def test_another_address_and_a_port_in_use(self):
        status, said = self.run_it('', 'my computer', '192.168.5.9', BUSY='5006')
        self.assertEqual(status, 0, said)
        found = self.settings()
        self.assertEqual((found['BIND_ADDRESS'], found['HOST_PORT'], found['TMDB_API_KEY']), ('192.168.5.9', '5007', ''))
        self.assertIn('http://192.168.5.9:5007/guide', said)

    def test_stops_before_changing_anything(self):
        for env, text in (({'DOCKER_OFF': '1'}, 'does not answer'), ({'INSTALLED': '/elsewhere'}, 'already installed'),
                          ({'FETCHTVWEB': 'abc'}, 'you do not need this one')):
            with self.subTest(text):
                status, said = self.run_it('n', **env)
                self.assertEqual(status, 1)
                self.assertIn(text, said)
                self.assertFalse((self.folder / '.env').exists())

    def test_a_failed_build_starts_nothing_and_asks_for_the_address_again(self):
        status, said = self.run_it('', '', BUILD='1')
        self.assertEqual(status, 1)
        self.assertIn('the build says this', said)
        self.assertIn('may not be this computer', said)
        self.assertFalse((self.folder / 'started').exists())
        self.assertEqual(self.settings()['BIND_ADDRESS'], '')


if __name__ == '__main__':
    unittest.main()
