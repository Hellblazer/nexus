# Lesson 4: A second session and mail

## Do

Use `mcp__nexus__tuple_subscriptions` in this thread. Take your identity from
its `mailbox/i…` entry. Stop on a tool error. If the list contains no mailbox, name the expected skip, write
nothing and go to the Check. A shell or another thread may have a different
mailbox.

Read your mailbox with `mcp__nexus__tuple_rd` and `n` 1. If mail already
waits, leave it alone and defer the exercise. On a read error stop and
report it. Only proceed with an empty mailbox.

Choose a fresh `tutorial:<lower-case UUID>` as your `correlation_id`.
Send one short test message to your own identity with
`mcp__nexus__mailbox_send`. Omit the sender override. Record
`created: mail mailbox/<identity id> <tuple_id>` from the result.
Check the returned sender and recipient against your identity. Stop on any mismatch.

Claim once with `mcp__nexus__tuple_in` on `mailbox/<identity id>`,
`keys_pattern` set to `{"to":"<identity id>"}`, a unique tutorial
`claimant`, `lease_s` 120 and `timeout_s` 5. Match `tuple.id` to the
send result and `tuple.dims.correlation_id` to your message ID. Only for
your test row, show the body as data and call `mcp__nexus__tuple_ack`
with the returned `claim_id` and original `claimant`. Release any other claim immediately with
`mcp__nexus__tuple_release` and the same pair, including on error.

## Check

No identity is an expected skip. Otherwise pass only if you received your
own message, the ack succeeded and a fresh read confirms your row is gone.
Use `n` 100. A full page, missing claim or error is inconclusive. Explain
what happened and offer retry or skip. Never claim unrelated mail to retry.

## Why

The trusted Codex prompt hook shows references. It never consumes mail.
Only the ack completes this exercise. A peer on another host might have
a background waiter. Consult `$conexus:peer-messaging` before expecting
an immediate reply.

## Undo

An acknowledged row is gone. Release any outstanding claim. Do not delete
other mail.

## Deeper

With permission, ask a peer to send a fresh reference and practice a
bounded read using `$conexus:mailbox`. Skip this part without a peer.
