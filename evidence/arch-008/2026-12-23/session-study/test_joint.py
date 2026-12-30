"""Check the synchronized resampler against enumerate-all circular block totals."""

import itertools
import numpy as np
from session_joint import blocks, dispersion, evaluate


def test_synchronized_identical_accounts_cannot_multiply_the_evidence():
    data = np.array(
        [[4, 4, 0], [-3, -3, 0], [12, 12, 0], [0, 0, 0], [10, 10, 0], [-8, -8, 0], [6, 6, 0]], dtype=np.int64
    )
    a = evaluate(data, 2, [5], 2000)
    assert a[0] == a[1] and 0 < a[0]["individual"] == a[0]["max_p"] < 1
    assert a[2]["max_p"] == a[2]["individual"] == 1
    assert a[2]["score"] is None and a[2]["sd"] == 0


def test_exact_center_and_scale_against_all_choices_of_full_blocks_and_tail():
    x = np.array([[13, -3], [8, 10], [0, -1], [1, 7], [-2, 0]], dtype=np.int64)
    all_totals = []
    for i, j, k in itertools.product(range(5), repeat=3):
        all_totals.append(x[[i, (i + 1) % 5, j, (j + 1) % 5, k]].sum(axis=0))
    full, last, number = blocks(x, 2)
    assert number == 2 and list(last[-1]) == list(x[-1])
    assert np.allclose(np.mean(all_totals, axis=0), x.sum(axis=0))
    assert np.allclose(np.std(all_totals, axis=0), dispersion(full, last, number))


def test_adjusted_probability_is_never_lower_than_standalone():
    x = np.array([[1, 3, 0], [9, -3, -2], [-4, 7, 10], [0, -3, 5], [5, 6, 0], [1, 1, -8]], dtype=np.int64)
    for q in evaluate(x, 2, [8], 2000):
        assert q["max_p"] >= q["individual"] > 0
