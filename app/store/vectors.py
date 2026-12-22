"""Vector maths shared by the store backends. Pure Python, no database."""

import math


def cosine_similarity(a: list[float], b: list[float]) -> float:
    lengths = math.hypot(*a) * math.hypot(*b)
    return math.sumprod(a, b) / lengths if lengths else 0.0


def unit_vector(v: list[float]) -> list[float]:
    """Scale v to length 1, so dot product ranks the same as cosine similarity.

    Raises ValueError for an all-zero vector, which has no direction.
    """
    length = math.hypot(*v)
    if length == 0:
        raise ValueError("An all-zero embedding has no direction and cannot be searched")
    return [x / length for x in v]
