### Fixed

- **The `nx setup` credentials page lets a peer read its refusal.** The page answers a refused POST (404, 403, 400, 413) before it reads the body, then closed the socket with the body still unread; the operating system sent a reset, and on Windows the reset could discard the answer, so the browser saw a connection abort and not the 403. After such an answer the page now ends its side of the stream and reads what the peer is still sending, for at most one second and 256 KiB, and discards it. A refused body is still never parsed or submitted.
