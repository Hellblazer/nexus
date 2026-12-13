### Fixed

- **A Claude session launched without the conexus channel now holds one parked wait on the tuple space, not two.** The channel waiter in nx-mcp parked a long poll over the session's mailbox and board topics even though its notices go nowhere without the channel, while `nx tuple wait` parked a second over the same rows. In a channel-less session the waiter now parks only on topics an aura holds (the aura feed still needs it), and idles with no request when there are none. Sessions launched with the channel, and sessions where the launch flag cannot be read, are unchanged.
