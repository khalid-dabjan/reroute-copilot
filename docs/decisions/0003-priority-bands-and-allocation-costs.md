# 0003: Priority bands and allocation costs

Date: 2026-12-22

**Context.** Loyalty must never outrank a medical case or an unaccompanied minor, and nobody may be dropped silently, but weights get tuned by hand.

**Decision.** Two priority bands. A validator on `PriorityWeights` rejects any config where a critical weight (minor, medical) is not larger than the sum of every other factor. The CP-SAT cost is priority x passengers x minutes. Leaving a booking out costs more than all other costs put together, scaled by priority x passengers, so the solver places as many people as it can and leaves out the lowest priority first. Pins count against the seats passed in. Pins that break a hard rule raise an error instead of being dropped.

**Trade-off.** Lexicographic costs make large integers and leave little room for fine trade-offs between bands. Pins counting against capacity means the caller must add confirmed seats back when it replans (M6).
