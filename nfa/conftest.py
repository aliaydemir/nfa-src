"""What every test run starts with: the git settings of the person at the keyboard are out of reach.

The Ansible editor runs "git config --global" with a home directory of its own. Git
still follows XDG_CONFIG_HOME, so on a machine that sets it a test run put the name of
the editor and a safe.directory for every test into the real configuration.
"""

import atexit
import os
import shutil
import tempfile

_settings = tempfile.mkdtemp(prefix="nfa-tests-")
atexit.register(shutil.rmtree, _settings, ignore_errors=True)
os.environ["XDG_CONFIG_HOME"] = _settings
os.environ["GIT_CONFIG_GLOBAL"] = os.path.join(_settings, "gitconfig")
