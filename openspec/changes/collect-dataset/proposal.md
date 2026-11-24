# Collect dataset observations

Add an offline CLI that writes one ordered observation per manifest entry. Reuse the existing countertest pipeline for candidate generation and submission execution. After that pipeline finishes, the collector runs the supplied C++ reference in a separate Docker job on the final candidate. Collection produces data for later evaluation. Running a dataset or computing metrics is outside this change.
