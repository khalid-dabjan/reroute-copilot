# 0006: Code decides entitlements, the model explains and cites them

Date: 2026-12-23

**Context.** Someone has to decide who gets a hotel and meals. A model that reads the policy could, but an approval must name an exact hotel and room count, and a passenger's note must never be able to grant anything.

**Decision.** `domain/entitlements.py` applies the hotel and meal rules. The model repeats the facts in fixed fields, explains them and cites policy. Code rejects an answer when a field, flight, time, duration or amount is not in the facts or the retrieved policy, or when a quote is not in the cited section. One retry, then manual handling.

**Trade-off.** Thresholds exist in both the policy text and code, so a policy change needs a code change. Two readings were chosen in code: a meal counts when any part of its period falls in the wait, and everyone is offered a hotel because the booking does not say who lives in Abu Dhabi. The text check can also reject a correct answer that words a number unusually, which costs a retry.
