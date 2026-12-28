# Fixed user roots in VisitWeave experiments

This research branch enables `JAC_BIND_LOGIN_ROOT=1` by default for local
Jac Scale password logins. Keep the same setting in Jac Off, Base, Adaptive and
Assume One. The database image, account and ownership mapping must remain
stable while the token is in use. Start each trial with a fresh login.

During login the identity store supplies the user's root. The server includes
it in the signed session as `jac_login_root`. A fresh worker verifies that
token and uses the matching subject and root to fill the ordinary request
cache. Loading the root object, checking graph access and applying application
permissions still follow their existing paths. No business query results
are shared between requests by this feature.

Set `JAC_BIND_LOGIN_ROOT=0` before starting the service to force the previous
database lookup, including for already issued tokens. Tokens lacking the
claim (including legacy and refreshed tokens), system roots, malformed root
IDs and gateway-owned identities use the prior resolution path. Use the
lookup mode if account removal or root reassignment must take effect before
a token expires. Do not combine this with the earlier experimental token
digest installer.

Run the login regression suite from the Jac checkout in the local Jac
development environment. It uses a mock identity store and the real login
handler, signer and verifier.

```sh
env -u JAC_BIND_LOGIN_ROOT PYTHONPATH="$PWD/jac" python jac/tests/runtimelib/test_bound_login.py
JAC_BIND_LOGIN_ROOT=0 PYTHONPATH="$PWD/jac" python jac/tests/runtimelib/test_bound_login.py
```
