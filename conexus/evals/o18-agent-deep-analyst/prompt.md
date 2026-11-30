---
name: agent-deep-analyst
---

`billing.invoice.total_cents([(0.29, 1)])` returns 28, not 29, and invoices whose totals end in
.29 or .99 come out a cent short. I went through `billing/invoice.py` and its summing looks
right to me. Dispatch the conexus:deep-analyst agent to find out why. It is a read-only
investigation: nothing in the repository changes. Then show me its hand-back in full, unedited.
