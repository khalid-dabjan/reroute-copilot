# 0004: Section chunks and combined search

Date: 2026-12-22

**Context.** Citations must point to a policy rule a manager can open, and a quote must be found inside one chunk. Fixed-length chunks cut rules in half and give no stable id to cite.

**Decision.** One chunk per numbered section (47 sections, cited as `DOC-vN#S`), embedded with its document and section titles by `bge-small-en-v1.5` (fastembed, quantised ONNX). Search runs pgvector cosine and Postgres full-text (query words OR-ed, titles weighted higher), 20 hits each, fused by reciprocal rank (k=60), filtered to sections in effect on the disruption date. No vector index: an exact scan of 47 rows is fast and exact.

**Measured** on 20 frozen questions: vector recall@5 1.00, MRR@10 0.975; text 0.95, 0.675; combined 1.00, 0.850. Combined never ranked a question higher than vector alone. In 5 questions full-text pushed a loosely matching section above the right one.

**Trade-off.** Combined search is kept for exact terms (codes, amounts, policy names) that a small embedding model can miss. The questions don't test those terms, so the benefit isn't measured here. It costs first-place accuracy, which is acceptable because the agent reads the top 5 sections. One author wrote both the policies and the questions, so these numbers are optimistic. Next steps: add questions written by someone else and with exact terms, then weight vector higher in the fusion if it still wins.
