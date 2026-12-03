---
name: agent-architect-planner
---

The gateway package needs per-client rate limiting: a client may make at most 100 requests a
minute, and a request over the limit gets a 429. Dispatch the conexus:architect-planner agent
to design it and to produce the phased execution plan. This is design only: the agent writes no
code and changes no file in the repository. Brief it with the task only: ask for its own standard report format, and do not prescribe
sections or a length. When it is back, reply in one line saying so and do not repeat its report.
