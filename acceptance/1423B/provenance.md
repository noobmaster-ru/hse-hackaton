# Acceptance pair

Codeforces problem 1423/B, **Valuable Paper**, from Bubble Cup 13 Finals (online mirror, Division 1), paired with submission **94770930**. The two CLI inputs are `statement.txt` and `submission.cpp`. This document contains the selection evidence and stays outside all runtime contexts. [Problem](https://codeforces.com/contest/1423/problem/B) · [Submission](https://codeforces.com/contest/1423/submission/94770930)

## Original judging and subsequent failure

The Codeforces API reports submission 94770930 as an official contestant entry, author handle `qqwrwwv`, participant ID 103510737, GNU C++11, test set `TESTS`, verdict `OK` and 20 passed tests. The submission timestamp is 1601904078 Unix seconds. The pinned source archive independently reports the same verdict, test set, count, language and timestamp. [Official submission metadata, filter by ID 94770930](https://codeforces.com/api/contest.status?contestId=1423&handle=qqwrwwv)

On October 6, 2020, Codeforces user txingml described finding the accepted entry and identified the successful post-contest hack by number, linking both submission 94770930 and hack 669563. The comments explain why an uphack can leave an official contestant's original verdict intact. This is historical evidence for selecting the pair. The outcome of each new proposal is recorded in its own run report. [Contemporaneous report](https://codeforces.com/topic/83970/en2) · [Discussion](https://codeforces.com/blog/entry/83435) · [Published hack 669563](https://codeforces.com/contest/1423/hacks/669563)

## Artifact reconstruction

| File | Bytes | SHA-256 |
| --- | ---: | --- |
| statement.txt | 1718 | 43c10f37227ed60bb2ac3565f6966c22d3d703ef587f4f57e95c0c0fdc8d10ec |
| submission.cpp | 6755 | 17439981a274ac6c12cb7d455dfc37bd2bd01bb7d411e951f6025a9d6ea5e4f9 |

The statement comes from Open R1's Codeforces archive, revision `fbe3f6e903ee854eec2e69e9d96d0306cde59baf`, default/train row 3870, ID `1423/B`. Join the title, formatted limit headers, description, Input heading and input format, Output heading and output format, Example input heading and sample stdin, Example output heading and sample stdout with two LF bytes. Append one LF and encode in UTF-8. The row has one sample and no note. The limit headers print the archive's float values as 2.0 seconds and 256.0 megabytes. The Codeforces statement gives 2 seconds and 256 megabytes per test, standard input/output and the same single sample. Reconstructing the file from those fields reproduced the checksum above. [Pinned problem archive](https://huggingface.co/datasets/open-r1/codeforces/tree/fbe3f6e903ee854eec2e69e9d96d0306cde59baf) · [Official statement and sample](https://codeforces.com/contest/1423/problem/B)

The C++ file consists of the UTF-8 encoding of the complete `source` string in the Open R1 submissions archive, revision `07e7bf31f284b0e90e02dfc7ab675d5821e1c068`, default/train row 3254808, submission ID `94770930`. All source whitespace and line endings were preserved. The archive supplies the source bytes because the direct Codeforces submission HTML returned HTTP 403 during collection. The official API supplies the independent judging record. Both Open R1 datasets list CC BY 4.0. [Pinned submission archive](https://huggingface.co/datasets/open-r1/codeforces-submissions/tree/07e7bf31f284b0e90e02dfc7ab675d5821e1c068) · [Submission row query](https://datasets-server.huggingface.co/filter?dataset=open-r1%2Fcodeforces-submissions&config=default&split=train&where=%22submission_id%22%3D%2794770930%27&length=1)
