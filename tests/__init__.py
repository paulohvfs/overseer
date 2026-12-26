"""Keeps the suite apart from the machine it runs on. The git configuration, identity, accounts and options of the
developer would change what the tests see, and sign their commits with a real key.

This runs before any test, whatever starts the suite: every test module that needs it imports `tests.helpers`.
"""

import os

for _name in list(os.environ):
    if _name.startswith(("GIT_", "OVERSEER_")) or _name in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "EMAIL", "NO_COLOR", "SSH_ASKPASS", "XDG_CONFIG_HOME"):
        del os.environ[_name]
# No account, and no file of the user: a test that needs a home directory makes one.
os.environ.update(HOME="/nonexistent", USERPROFILE="/nonexistent", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", OVERSEER_NO_UPDATE_CHECK="1")
