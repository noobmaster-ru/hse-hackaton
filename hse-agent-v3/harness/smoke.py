"""Two small exercises used only when the operator selects --smoke."""
from .dataset import Program, TaskSet
from .runtime.limits import limit


def smoke():
    definitions = [
        ("digits", "Read one integer from 0 to 99 inclusive. Print the sum of its decimal digits.",
         "s=input().strip()\nprint(sum(map(int,s)))", {"a": "print(int(input()) % 10)"}),
        ("neighbors", "Read an integer n from 1 to 40 inclusive. Print either n-1 or n+1.",
         "print(int(input())-1)", {"a": "print(int(input())+1)", "b": "print(int(input()))"}),
    ]
    tasks = []
    for pid, description, reference, variants in definitions:
        statement = description + "\nTime limit: 1 second\nMemory limit: 64 MiB\n"
        limits = {kind: limit(statement, kind) for kind in ("cpu", "memory")}
        submissions = {f"{pid}-{key}": Program(source.encode(), "py") for key, source in variants.items()}
        tasks.append(TaskSet(pid, statement.encode(), Program(reference.encode(), "py"), submissions, limits))
    return tasks
