"""Run a deterministic data-generation subset of Python inside the disposable container."""
import ast
import builtins
from pathlib import Path
import random
from types import SimpleNamespace

NODES = set("""
Module Expr Assign AugAssign Name Constant List Tuple Dict Subscript Slice Load Store
For While If IfExp Break Continue Pass BinOp UnaryOp BoolOp Compare Add Sub Mult
FloorDiv Mod Pow Div UAdd USub Not And Or Eq NotEq Lt LtE Gt GtE In NotIn
BitAnd BitOr BitXor LShift RShift Call keyword Attribute ListComp DictComp
GeneratorExp comprehension Starred JoinedStr FormattedValue
""".split())
BUILTINS = "abs all any bool chr dict divmod enumerate int len list map max min ord range reversed round sorted str sum tuple zip"
METHODS = set("append extend join count index reverse sort randint randrange choice shuffle sample seed Random".split())


class SeededRandom(random.Random):
    def __repr__(self):
        return "SeededRandom()"


class RandomModule(SimpleNamespace):
    def __repr__(self):
        return "random"


def seeded(value):
    if type(value) is not int:
        raise ValueError("Supply an integer random seed")
    return SeededRandom(value)


def main():
    tree = ast.parse(Path("/job/generator.py").read_bytes(), "generator.py")
    # Expose a private seeded instance. No process-global random stream or SystemRandom.
    rng = None

    def seed(value):
        nonlocal rng
        rng = seeded(value)

    def draw(method):
        def call(*args):
            if rng is None:
                raise ValueError("Call random.seed(integer) first")
            return getattr(rng, method)(*args)
        return call

    facade = RandomModule(seed=seed, Random=seeded, **{
        method: draw(method) for method in ("randint", "randrange", "choice", "shuffle", "sample")})
    env = {name: getattr(builtins, name) for name in BUILTINS.split()}
    env.update(__builtins__={}, print=print)
    # Keep iterables that may appear in formatted output free of process-specific addresses.
    for name in ("map", "zip", "reversed", "enumerate"):
        def materialized(*args, function=env[name]):
            return list(function(*args))
        env[name] = materialized
    calls = {node.func for node in ast.walk(tree) if isinstance(node, ast.Call)}
    map_functions = {node.args[0] for node in ast.walk(tree) if isinstance(node, ast.Call)
                     and isinstance(node.func, ast.Name) and node.func.id == "map" and node.args
                     and isinstance(node.args[0], ast.Name) and node.args[0].id in ("str", "int", "len", "abs", "ord", "chr")}
    allowed_functions = calls | map_functions
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and len(node.names) == 1 and node.names[0].name == "random":
            continue
        if isinstance(node, ast.alias) and node.name == "random":
            continue
        if type(node).__name__ not in NODES:
            raise ValueError("Unsupported generator syntax: " + type(node).__name__)
        if isinstance(node, ast.Name) and node.id.startswith("_"):
            raise ValueError("Private names are unavailable")
        if isinstance(node, ast.Name) and node.id in env and node not in allowed_functions:
            raise ValueError("Use builtins only in calls")
        if isinstance(node, ast.Attribute) and (node.attr not in METHODS or node not in calls):
            raise ValueError("Unsupported generator method")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "seed":
            if len(node.args) != 1 or not isinstance(node.args[0], ast.Constant) or type(node.args[0].value) is not int:
                raise ValueError("Use a fixed integer seed")
    for i, node in enumerate(tree.body):
        if isinstance(node, ast.Import):
            name = node.names[0].asname or "random"
            if name.startswith("_"):
                raise ValueError("Invalid random alias")
            if name in env:
                raise ValueError("Random alias shadows a builtin")
            env[name] = facade
            tree.body[i] = ast.copy_location(ast.Pass(), node)
    class DataComprehensions(ast.NodeTransformer):
        def visit_GeneratorExp(self, expr):
            self.generic_visit(expr)
            return ast.copy_location(ast.ListComp(elt=expr.elt, generators=expr.generators), expr)

    exec(compile(DataComprehensions().visit(tree), "generator.py", "exec"), env)


if __name__ == "__main__":
    main()
