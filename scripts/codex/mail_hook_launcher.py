#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The install gate's stand-in for the engine behind ``mailbox_peek`` (RDR-268 Step 4, nexus-c6t9v.1.9).

It starts the real ``nx-mcp-codex`` server, with the tool the plugin's ``UserPromptSubmit`` hook calls left as it is, and
replaces what ``nexus.mcp.mail_peek`` reads from the world: the identity token, the engine's capability flag, the engine's
mailbox read and the sender lookup (``identity_of``). The read answers with the body of the JSON file named by ``NX_GATE_MAIL_REFS``, an engine answer
(``{"messages": []}`` is a mailbox with no mail). Run with the interpreter of the throwaway tool environment, so it imports the
wheel's ``nexus``. It talks to no engine and reads no real mailbox. Each read appends one line to the file named by
``NX_GATE_MAIL_CALLS``, so the gate can tell that Codex's hook did call the tool (an empty answer leaves no other trace).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from nexus.mcp import mail_peek


def synthetic_deps() -> mail_peek.Deps:
    refs = Path(os.environ["NX_GATE_MAIL_REFS"])
    calls = Path(os.environ["NX_GATE_MAIL_CALLS"])

    def read(payload: dict[str, Any], _timeout: float) -> Any:
        with calls.open("a", encoding="utf-8") as log:
            log.write(json.dumps(payload) + "\n")
        return json.loads(refs.read_text(encoding="utf-8"))

    return mail_peek.Deps(scope=mail_peek._scope, token=lambda: object(), capability=lambda _t: True, read=read,
                          identity_of=lambda: (lambda _session: ""))


def main() -> None:
    mail_peek.default_deps = synthetic_deps
    from nexus.codex_mcp import main as serve  # noqa: PLC0415 -- after the patch: the tool resolves its deps at call time

    serve()


if __name__ == "__main__":
    main()
