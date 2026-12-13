"""Statistical evaluation helpers shared by every experiment type."""
from dataclasses import dataclass, asdict
from math import sqrt

Z95 = 1.959963984540054


@dataclass(frozen=True)
class Summary:
    n: int
    mean: float
    variance: float      # unbiased sample variance of the observations
    std_error: float
    ci95_low: float      # normal-approximation interval; needs n large enough for the CLT
    ci95_high: float

    def to_dict(self) -> dict:
        return asdict(self)


def summarize(values) -> Summary:
    values = list(values)
    n = len(values)
    if n < 2:
        raise ValueError("At least two observations are required")
    mean = sum(values) / n
    variance = sum((v - mean) ** 2 for v in values) / (n - 1)
    se = sqrt(variance / n)
    return Summary(n, mean, variance, se, mean - Z95 * se, mean + Z95 * se)
