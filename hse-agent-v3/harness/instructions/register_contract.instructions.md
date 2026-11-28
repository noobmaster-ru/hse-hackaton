Define contract(mode, stdin, ref, out). All four arguments are strings. In mode "valid", return True for a legal input, False for a definitely invalid input, or {"status":"inconclusive","detail":"..."} for a limit of your checker. Cover the syntax, bounds and global promises of the statement, including permitted equivalent encodings.

In mode "judge", return {"status":"match"|"wrong_answer"|"inconclusive","detail":"..."}. Check the meaning of out for stdin. Check the reference against justified task semantics, and accept alternative valid outputs or justified costs. Use inconclusive for uncertainty or a reference conflict. You may include "ambiguity":true for a genuinely ambiguous interpretation.

Provide distinct legal control inputs. Include one correct and one incorrect output for each, and an alternative correct output when the task permits it. These model-written examples help qualify the checker.
