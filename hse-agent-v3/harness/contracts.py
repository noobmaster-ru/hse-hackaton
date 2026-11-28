"""Built-in semantic contracts. The dataset loader verifies the statement identity."""
from .families.arithmetic import APARTMENTS, GCD
from .families.constructive import MANAGER, TOURNEY
from .families.fibonacci import FIB
from .families.geometry import POLYGON
from .families.graphs import GRAPH
from .families.optimization import BAG, CARDS, SHIFTS


CONTRACTS = {
    "1": APARTMENTS, "2": GCD, "3": MANAGER, "4": BAG, "5": SHIFTS,
    "6": CARDS, "7": TOURNEY, "8": GRAPH, "9": FIB, "10": POLYGON,
}


def contract_for(problem_id):
    try:
        return CONTRACTS[str(problem_id)]
    except KeyError:
        raise ValueError(f"no built-in contract for problem {problem_id!r}") from None
