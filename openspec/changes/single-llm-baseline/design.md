The inference entrypoint constructs a fresh Logic Generator and trace from a statement and submitted source. The persisted report records the provider outcome, observed usage, model call count and request prompt digest. The generator contract preserves input exactly after JSON decoding.

The batch evaluator reads the committed input and invokes two fresh Sandbox jobs with identical local limits. Run artifacts and output streams remain available even when the other program fails. Independent tasks may run concurrently. Final JSONL publication follows manifest order.

Summary generation reads stored artifacts. Adjudications are bound to the run and input digest and record how the case was checked against the statement. The report distinguishes token differences, manual evidence and unverified observations.
