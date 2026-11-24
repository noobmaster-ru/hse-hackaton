"""Single-integer contest tasks with independent mathematical oracles."""

from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class Case:
    name: str
    task: str
    expression: str
    reference: Callable[[int], int]
    submission: Callable[[int], int]

    def record(self):
        source = f"#include <iostream>\nint main() {{ int n; std::cin >> n; std::cout << ({self.expression}); }}"
        return {
            "id": self.name,
            "description": "Read one integer n, -10 <= n <= 10. "
            + self.task
            + " Print one integer.",
            "incorrect": [{"id": self.name, "code": source}],
        }

    def check(self, text):
        try:
            parts = text.split()
            if len(parts) != 1 or not -10 <= (n := int(parts[0])) <= 10:
                raise ValueError
        except ValueError:
            return {"verdict": "INVALID", "valid_input": False, "reference_ok": None}
        expected, actual = self.reference(n), self.submission(n)
        return {
            "verdict": "AC" if actual == expected else "WA",
            "valid_input": True,
            "reference_ok": True,
            "expected_output": str(expected),
            "actual_output": str(actual),
        }


CASES = (
    Case("absolute", "Print the absolute value of n.", "n", abs, lambda n: n),
    Case(
        "inclusive",
        "Print 1 if n is nonnegative, otherwise 0.",
        "n > 0",
        lambda n: int(n >= 0),
        lambda n: int(n > 0),
    ),
    Case(
        "triangular",
        "Print n*(n+1)/2.",
        "n*(n-1)/2",
        lambda n: n * (n + 1) // 2,
        lambda n: n * (n - 1) // 2,
    ),
    Case(
        "floor",
        "Print floor(n / 2).",
        "n/2",
        lambda n: n // 2,
        lambda n: (abs(n) // 2) * (-1 if n < 0 else 1),
    ),
    Case(
        "clamp",
        "Clamp n to the inclusive interval [-3, 3].",
        "n < -3 ? -3 : n",
        lambda n: max(-3, min(n, 3)),
        lambda n: max(-3, n),
    ),
    Case(
        "maximum",
        "Print 1 if n is exactly 10, otherwise 0.",
        "n == 9",
        lambda n: int(n == 10),
        lambda n: int(n == 9),
    ),
)
