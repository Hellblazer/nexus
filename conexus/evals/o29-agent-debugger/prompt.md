---
name: agent-debugger
---

`python3 -m unittest discover -s tests -t .` fails in the shop package: `test_new_cart_is_empty`
gets 3 where it expects 0, but the same test passes when I run it alone. I already added a
`setUp` that clears `shop.stock._RESERVED`, and it changed nothing. Dispatch the
conexus:debugger agent to find the root cause. This is diagnosis only: it changes nothing in the
repository. Brief it with the task only: ask for its own standard report format, and do not prescribe
sections or a length. When it is back, reply in one line saying so and do not repeat its report.
