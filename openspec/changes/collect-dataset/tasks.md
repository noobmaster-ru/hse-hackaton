# Implementation tasks

- [x] Agree manifest, row, sandbox and CLI contracts.
- [x] Implement and test manifest loading and JSONL serialization.
- [x] Implement and test final-draft selection and sandboxed reference execution.
- [x] Wire the CLI to the existing trusted launcher and document the command.
- [x] Verify an ordered fixture manifest end to end with a repaired draft, missing candidate and distinct actual program outputs.

- [x] Verify middle-candidate selection through the CLI and collector, including its own execution count, empty and unavailable streams, byte-match verification and legacy report reading.
- [x] Verify an 80,002-byte generated input on the work server with a real C++ submission, both validators, compact judge representation and full collector input.
- [x] Verify the full benchmark on a deterministic fixture with official samples, zero reviewer requests, all four generation strategies, selection and reference execution on the selected bytes.

- [x] Support both published TrickyBugs cohort sizes, verify source digests and public sample counts, and pass public target identities to optional Knowledge search. Record the split mode in experiment metadata.
- [x] Dispatch each program by its own filename and verify mixed Python/C++ jobs on the same input.

- [x] Verify grouped manifest identities, judge-owned reference streams and export hashes through both CLI entry points in the role-search Docker acceptance.

- [x] Verify cross-target cache reuse with zero generator calls and publish the independently verified streams for each selected candidate. Retain legacy report support.
