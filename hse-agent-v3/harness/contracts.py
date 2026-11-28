"""Outcomes shared by the sandboxed checker and experiment engine."""


class ValidationInconclusive(ValueError):
    """Input validity could not be determined within the helper protocol and limits."""
