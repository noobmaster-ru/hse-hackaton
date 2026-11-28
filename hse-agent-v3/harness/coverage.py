"""Ranges of input properties observed in a family, independent of its requested scale."""


def merge_ranges(destination, source):
    for key, (low, high) in source.items():
        if key in destination:
            low = min(low, destination[key][0])
            high = max(high, destination[key][1])
        destination[key] = [low, high]


def record_metrics(coverage, metrics):
    if metrics:
        coverage["measured_inputs"] += 1
        merge_ranges(coverage["ranges"], {name: (value, value) for name, value in metrics.items()})
