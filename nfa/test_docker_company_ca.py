"""The CA of a company stays in a container that is made anew.

A proxy that looks into TLS signs with a CA of its own. It had to be copied
into the container again after every update; until somebody thought of it no
alert went out. The entrypoint takes it from system-config/ca at every start.

The function of the entrypoint runs here against scratch folders, with real
certificates and stand-ins for what needs root.
"""

from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import unittest

from test_docker_image_https import shell_function

TRUST = shell_function('_trust_company_ca')
STORE = '/usr/local/share/ca-certificates'


@unittest.skipUnless(shutil.which('openssl'), 'needs openssl')
class CompanyCaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.pem = {}
        for name in ('one', 'two', 'three'):
            path = Path(temporary.name) / name
            subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '30', '-subj', f'/CN={name}',
                            '-keyout', os.devnull, '-out', path], check=True, capture_output=True)
            cls.pem[name] = path.read_text()
            subprocess.run(['openssl', 'x509', '-in', path, '-outform', 'DER', '-out', f'{path}.der'], check=True)
        cls.binary = (Path(temporary.name) / 'three.der').read_bytes()

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.folder, self.store = self.root / 'system-config/ca', self.root / 'store'
        self.store.mkdir()
        (self.store / 'by-hand.crt').write_text(self.pem['two'])

    def start(self, owner=0, mounted=False):
        """(output, names trusted by the container, how often the list was made anew)."""
        self.assertIn(STORE, TRUST)
        script = (f'set -e\nSYSTEM_CONFIG_DIR={self.root}/system-config\n'
                  'chown() { echo "chown $*" >> "$CALLS"; }\n'
                  f'stat() {{ echo {owner}; }}\nmountpoint() {{ {"true" if mounted else "false"}; }}\n'
                  'update-ca-certificates() { echo update >> "$CALLS"; }\n'
                  + TRUST.replace(STORE, str(self.store)) + '_trust_company_ca\necho started\n')
        calls = self.root / 'calls'
        calls.write_text('')
        result = subprocess.run(['bash', '-c', script], env={'PATH': os.environ['PATH'], 'CALLS': str(calls)},
                                capture_output=True, text=True, check=True, timeout=60)
        self.assertTrue(result.stdout.endswith('started\n'))
        names = []
        for path in sorted(self.store.glob('nfa-ca-*.crt')):
            text = path.read_text()
            self.assertEqual((text.count('BEGIN CERTIFICATE'), path.stat().st_mode & 0o777), (1, 0o644))
            names += [name for name, pem in self.pem.items() if pem.strip() == text.strip()]
        self.assertEqual((self.store / 'by-hand.crt').read_text(), self.pem['two'])
        return (result.stdout + result.stderr).replace('started\n', ''), names, calls.read_text().count('update')

    def test_nothing_happens_without_a_ca(self):
        self.assertEqual(self.start(), ('', [], 0))
        self.assertTrue(self.folder.is_dir())       # ready for "docker cp"
        self.assertEqual(self.start(), ('', [], 0))

    def test_every_form_of_a_ca_and_only_when_something_changed(self):
        self.start()
        (self.folder / 'company.crt').write_text('Company CA\n' + self.pem['one'] + '\nsecond\n' + self.pem['two'])
        (self.folder / 'WINDOWS.CER').write_bytes(self.binary)
        found = ('  CA certificates from system-config/ca: 3\n', ['three', 'one', 'two'])
        self.assertEqual(self.start(), (*found, 1))
        self.assertEqual(self.start(), (*found, 0))
        # A new container: the folder is there, its list is not
        for path in self.store.glob('nfa-ca-*'):
            path.unlink()
        self.assertEqual(self.start(), (*found, 1))
        (self.folder / 'company.crt').unlink()
        self.assertEqual(self.start(), ('  CA certificates from system-config/ca: 1\n', ['three'], 1))
        (self.folder / 'WINDOWS.CER').unlink()
        self.assertEqual(self.start(), ('', [], 1))

    def test_what_is_no_certificate_or_not_in_the_folder_of_root_is_left_out(self):
        self.start()
        (self.folder / 'broken.crt').write_text('-----BEGIN CERTIFICATE-----\nno\n-----END CERTIFICATE-----\n')
        (self.folder / 'good.pem').write_text(self.pem['one'])
        (self.folder / 'notes.txt').write_text(self.pem['three'])
        self.assertEqual(self.start(), (f'  CA certificates from system-config/ca: 1\nWARNING: {self.folder}/broken.crt '
                                        f'holds no certificate\nWARNING: {self.folder}/notes.txt is not read: its name '
                                        'has to end in .crt, .cer or .pem\n', ['one'], 1))
        # The web server put another folder in the place of this one
        self.assertEqual(self.start(owner=33), (f'WARNING: {self.folder} does not belong to root; the CA certificates '
                                                'in it are not trusted\n', [], 1))
        # A folder of the host that is mounted there is the decision of its administrator
        (self.folder / 'broken.crt').unlink()
        self.assertEqual(self.start(owner=1000, mounted=True)[1], ['one'])


if __name__ == '__main__':
    unittest.main()
