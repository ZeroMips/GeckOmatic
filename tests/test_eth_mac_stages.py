# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# The LiteEth MAC core with the registered stages of gateware/eth_pipe.py in loopback (tests/eth_mac_loopback_run.py, in a subprocess: see there).

import os
import subprocess
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")

def test_mac_loopback_with_registered_stages():
    liteeth = os.path.join(ROOT, "deps", "liteeth")
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([liteeth, os.path.join(ROOT, "gateware")] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tests", "eth_mac_loopback_run.py")], cwd=liteeth, env=env, capture_output=True, text=True, timeout=1800)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "staged=True store_and_forward=True slow_phy=True" in r.stdout
