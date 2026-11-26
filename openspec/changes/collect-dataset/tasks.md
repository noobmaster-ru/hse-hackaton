# Implementation tasks

- [x] Agree manifest, row, sandbox and CLI contracts.
- [x] Implement and test manifest loading and JSONL serialization.
- [x] Implement and test final-draft selection and sandboxed reference execution.
- [x] Wire the CLI to the existing trusted launcher and document the command.
- [x] Verify an ordered fixture manifest end to end with a repaired draft, missing candidate and distinct actual program outputs.

- [x] Verify middle-candidate selection through the CLI and collector, including its own execution count, empty and unavailable streams, byte-match verification and legacy report reading.
- [x] Verify an 80,002-byte generated input on the work server with a real C++ submission, both validators, compact judge representation and full collector input.
- [x] Exercise the main-branch full benchmark with statement fixtures and a fresh cache, preserving syntax and fixture repair, four generation strategies and final selection. Verify zero model review calls with a transport double.
