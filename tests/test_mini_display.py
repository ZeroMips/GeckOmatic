# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "gateware"))

from migen import *
from mini_display import DisplayPattern, SEGMENTS

def run(step, cycles):
    dut = DisplayPattern(step)
    seen = []
    def tb():
        for _ in range(cycles):
            seen.append(((yield dut.phase), (yield dut.alnum)))
            yield
    run_simulation(dut, tb())
    return seen

N = len(SEGMENTS)
FULL = (1 << N) - 1

def test_walk_then_all_in_both_polarities():
    step = 4
    seen = run(step, step * (2 * (N + 8)) + 8)
    # phase 0: exactly one pin low, walking through all segments in order
    walk0 = [v for p, v in seen if p == 0]
    assert {v ^ FULL for v in walk0} == {1 << i for i in range(N)}
    # phase 1: all pins low
    assert {v for p, v in seen if p == 1} == {0}
    # phase 2: one pin high; phase 3: all pins high
    assert {v for p, v in seen if p == 2} == {1 << i for i in range(N)}
    assert {v for p, v in seen if p == 3} == {FULL}

def test_order_is_a_to_dp():
    seen = run(2, 2 * N + 2)
    order = []
    for p, v in seen:
        if p == 0 and (v ^ FULL) not in order[-1:]:
            order.append(v ^ FULL)
    assert order[:N] == [1 << i for i in range(N)]

def test_static_overrides():
    dut = DisplayPattern(4)
    res = {}
    def tb():
        yield dut.force_low.eq(1); yield; yield
        res["low"] = (yield dut.alnum)
        yield dut.force_low.eq(0); yield dut.force_high.eq(1); yield; yield
        res["high"] = (yield dut.alnum)
    run_simulation(dut, tb())
    assert res == {"low": 0, "high": FULL}
