### Fixed

- **A timed-out engine read is no longer sent a second time once the caller's hook deadline cannot hold another attempt (nexus-c6t9v.1.12).** The T2 HTTP clients re-send a read that timed out once, which doubled a hung `mailbox_peek` and left its abandoned worker running two deadlines instead of one. Under `data_token.mint_deadline`, a timeout now ends the call when less than one attempt's timeout remains; with no deadline minted, the re-send is unchanged.
