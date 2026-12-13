import numpy as np

from engine import windows as W


def t(n, hz=10):
    return np.arange(n) / hz


def test_where_empty_and_all_false():
    assert W.where([], []) == []
    assert W.where(t(5), np.zeros(5, bool)) == []


def test_where_single_sample_and_min_duration():
    cond = np.zeros(50, bool)
    cond[10] = True
    assert W.where(t(50), cond) == [(1.0, 1.0)]
    assert W.where(t(50), cond, min_duration=0.5) == []


def test_where_merges_gaps_under_merge_gap():
    cond = np.zeros(100, bool)
    cond[10:20] = True
    cond[25:30] = True  # 0.6 s gap -> merged
    cond[60:70] = True  # far away -> separate
    assert W.where(t(100), cond, merge_gap=1.0) == [(1.0, 2.9), (6.0, 6.9)]


def test_where_run_to_the_end():
    cond = np.zeros(20, bool)
    cond[15:] = True
    assert W.where(t(20), cond) == [(1.5, 1.9)]


def test_intersect_shrink_mask_total():
    a = [(0, 10), (20, 30)]
    b = [(5, 25)]
    assert W.intersect(a, b) == [(5, 10), (20, 25)]
    assert W.intersect(a, []) == []
    assert W.shrink([(0, 10), (20, 21)], 2) == [(2, 8)]
    m = W.mask([1, 5, 15, 25], [(0, 10), (20, 30)])
    assert m.tolist() == [True, True, False, True]
    assert W.total([(0, 10), (20, 25)]) == 15
