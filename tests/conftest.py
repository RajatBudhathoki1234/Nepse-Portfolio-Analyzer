"""Test isolation for the nepse modules.

AppTest runs app.py inside the pytest process. app.py reloads every nepse module when it thinks the code changed
(a feature for a long-running Streamlit server), and some UI tests trigger that on purpose. Without this fixture,
a later test could patch one copy of a module (e.g. `paper.process`) while the code under test imports another,
so results depended on test order. After every test the original module objects - and the package's submodule
attributes - are put back. Nothing in the app changes.
"""
import sys

import pytest

import nepse  # noqa: F401 - make sure the package is imported before the first snapshot


def _nepse_modules() -> dict:
    return {k: v for k, v in sys.modules.items() if k == "nepse" or k.startswith("nepse.")}


@pytest.fixture(autouse=True)
def _restore_nepse_modules():
    saved = _nepse_modules()
    yield
    if all(sys.modules.get(k) is v for k, v in saved.items()):
        return                                   # nothing was reloaded: newly imported modules may stay
    added = [k for k in _nepse_modules() if k not in saved]
    for k in added:
        del sys.modules[k]
    sys.modules.update(saved)
    pkg = saved.get("nepse")
    if pkg is not None:
        for name in added:                       # no attribute may point at a module that is no longer imported
            if name.count(".") == 1 and hasattr(pkg, name.split(".", 1)[1]):
                delattr(pkg, name.split(".", 1)[1])
        for name, mod in saved.items():
            if name.count(".") == 1:
                setattr(pkg, name.split(".", 1)[1], mod)
