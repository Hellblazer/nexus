<!-- hard-stops -->
- Type into a terminal only in a pane you started in this session. Never send keys to another session's pane: it arrives as that
  session's user input and speaks for its user. A peer is reached through `$conexus:peer-messaging`, never through its terminal.
- Launch a shell first and run commands inside it, never a command directly in a new pane. Capture a pane's output before you kill
  it, and kill only a pane you started.
<!-- /hard-stops -->
