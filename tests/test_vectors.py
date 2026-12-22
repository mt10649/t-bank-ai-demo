import math

import pytest

from app.store.vectors import cosine_similarity, unit_vector


def test_unit_vector_has_length_one_and_keeps_direction():
    v = [3.0, 4.0]
    u = unit_vector(v)
    assert math.hypot(*u) == pytest.approx(1.0)
    assert cosine_similarity(u, v) == pytest.approx(1.0)


def test_unit_vector_rejects_all_zero_vector():
    with pytest.raises(ValueError):
        unit_vector([0.0, 0.0])


def test_dot_product_of_unit_vectors_equals_cosine_similarity():
    a, b = [1.0, 2.0, 3.0], [-2.0, 0.5, 4.0]
    dot = math.sumprod(unit_vector(a), unit_vector(b))
    assert dot == pytest.approx(cosine_similarity(a, b))
