"""Settings every test run shares.

The password hash pays its iteration count on every account a test creates and
every sign-in it performs - 200 000 rounds are ~80 ms each, and the suite creates
accounts in most of its tests. The hook exists for that; a deployment never sets
it, so the production value stays untouched.
"""

import os
import tempfile

os.environ.setdefault("AVIOR_PASSWORD_ITERATIONS", "1000")
os.environ.setdefault("AVIOR_NFO_LOCK_DIR", tempfile.mkdtemp(prefix="avior-nfo-locks-"))
