# conexus plugin settings

The conexus plugin runs one development process for every user: worktree isolation for subagents, a git guard, review gates, brief checks, advice before destructive commands. The defaults suit most users. Two small JSON files change them: a project's own file, and yours. Nothing the plugin does depends on who you are.

`nx settings show` prints what applies in the directory you are in, and where each value came from. `nx settings check` prints only the problems and exits 1 when a file has one, so a project can run it in CI.

## What the plugin does with no settings

- **Subagent git guard.** A short deny list: force pushes, `branch -D`, reflog and gc pruning, writes to hook paths and global git config, discarding uncommitted work. A subagent may commit, add, push, rebase and merge. `subagent_git: "target"` adds one rule to that list: a git command that runs in the primary checkout may only read, and the rest is left alone; `"strict"` runs the full guard instead.
- **Advice rows warn.** A pattern kill, a bulk branch delete and the other rows below advise before the command runs. `advice_block` turns a row into a deny.
- **Nothing is sent to your engine.** `telemetry` is off. The routing events the guards write and the agent-dispatch record leave the machine only when you turn it on.
- **Sessions that keep a threads board are reminded of a stale `needs_sam:` line** on each prompt you type (the mailbox-drain hook carries it), and SessionStart names the board lines that name no open ask. `board_reminder: false` turns the prompt reminder off.
- **Subagents get the generic brief.** The search-scope row, the four implementer brief questions and the T1 reminder when a named agent stops with nothing written. `t1_nudge: false` turns the reminder off.
- **The nexus tools are auto-approved**, destructive ones included (`memory_delete`, `plan_delete`, `answer_plan_delete`, `memory_consolidate`, `nx_tidy`, `tuple_in`, `mailbox_send`). To be asked first, see [Prompts](#prompts).
- **The compaction checkpoint** counts work not yet landed against the repository's default branch.

## The two files

| File | Where | Who writes it | What it can do |
| --- | --- | --- | --- |
| Project | `.nexus/project.json` at the root of a checkout (the first directory at or above the working directory that holds a `.git` entry) | the repository, tracked in git | tighten the plugin or add text to what it prints; never loosen a rule, never turn telemetry on |
| User | `.config/nexus/conexus.json` under your account home (`%USERPROFILE%\.config\nexus\conexus.json` on Windows) | you | change your own defaults, including telemetry |

A nested repository or a submodule is its own project. A path outside any repository has no project file.

The account home comes from the operating system's account database, never from `HOME`, `USERPROFILE`, `XDG_CONFIG_HOME` or `NEXUS_CONFIG_DIR`. A repository's own Claude Code settings can set environment variables that reach the plugin's hooks, so no variable may decide which file is read. This is also why `nx settings` reads your file from the account home even when `NEXUS_CONFIG_DIR` is set: it is the file the hooks read. The only environment variable the reader looks at is `CLAUDE_PROJECT_DIR`, to find the session's own checkout.

Both files are JSON. A key that starts with `$` (`"$comment"`) is ignored, so a file can carry a note. A UTF-8 byte-order mark at the start is accepted. A file over 64 KiB is not read.

Example project file:

```json
{
  "version": 1,
  "subagent_git": "strict",
  "advice_block": ["whole_disk_scan"],
  "preflight": "scripts/preflight.sh",
  "brief_questions": ["Does this change run in both local and cloud mode?"]
}
```

Example user file:

```json
{
  "version": 1,
  "subagent_git": "strict",
  "telemetry": true
}
```

## The keys

| Key | Type and limits | Default | Project | User | Combination | On a bad value |
| --- | --- | --- | --- | --- | --- | --- |
| `version` | integer, 1 or more | `1` | yes | yes | per file | `1` |
| `subagent_git` | `"strict"`, `"target"` or `"seatbelt"` | `"seatbelt"` | yes | yes | strictest wins | `"strict"` |
| `advice_block` | list of advice row ids | `[]` | yes | yes | union | `[]` |
| `brief_questions` | list of strings, each one line of at most 160 bytes of UTF-8; at most 3 added in total across both files | `[]` | yes | yes | append | `[]` |
| `preflight` | one line, at most 160 bytes of UTF-8 | none | yes | no | project only | absent |
| `ci_wait` | one line, at most 200 bytes of UTF-8; may contain the literal `<sha>` | none | yes | no | project only | absent |
| `commit_scope_audit` | one line, at most 200 bytes of UTF-8; may contain `<...>` placeholders | none | yes | no | project only | absent |
| `release_tag_check` | boolean | `false` | yes | no | project only | `false` |
| `credential_helper` | one line, at most 600 bytes of UTF-8 | none | yes | no | project only | absent |
| `integration_branch` | a branch name (no whitespace, no `..`, no leading `-`), at most 100 bytes | none | yes | no | project only | absent |
| `subagent_rules` | one line, at most 200 bytes of UTF-8; a path relative to the repository root, with no `..`, not absolute and not a link out of the repository | none | yes | no | project only | absent |
| `subagent_rules_agents` | list of strings, each one line of at most 80 bytes of UTF-8 | `[]` | yes | no | project only | `[]` |
| `telemetry` | boolean | `false` | no | yes | user only | `false` |
| `session_state_post` | boolean | `false` | no | yes | user only | `false` |
| `t1_nudge` | boolean | `true` | no | yes | user only | `true` |
| `board_reminder` | boolean | `true` | no | yes | user only | `true` |

Every limit is in bytes of the UTF-8 encoding. The table is generated from `SETTINGS` in `conexus/hooks/scripts/_audience.py`, and `tests/test_settings_docs_lint.py` fails when it and the table in the code disagree. The last column is the value a key falls to when its value is bad (see [When a file is wrong](#when-a-file-is-wrong)).

- `version`: 1, and expected to stay 1. A key's meaning is never changed in place; a new behaviour gets a new key. A reader that meets a newer `version` reads the keys it knows and says the file was written for a newer conexus.
- `subagent_git`: `"target"` (RDR-260) runs the short deny list, then works out where each git command will run (the working directory moved by `cd`, `-C`, `--git-dir`, `--work-tree`, `GIT_DIR`, `GIT_WORK_TREE` and `GIT_INDEX_FILE`) and denies one that runs in the primary checkout and is not on a closed read-only list. A target it cannot name counts as the primary, and a command it cannot read that has a git word is denied. A subagent may commit, add and rebase in a linked worktree or another repository. Hidden commands (a shell string, a pipe, a runner, a command word that is a variable the command does not set, such as `$G commit`), gh and hub are not judged. It adds the Git row to the dispatch instructions. `"strict"` runs the full subagent git guard, which denies index-writing and working-tree-destroying git verbs in the shared checkout, and the target rule as well; a subagent in its own linked worktree is exempt from the full guard's scan, not from the target rule. `"seatbelt"` runs the short deny list. An ssh command to a host named in `.config/nexus/remote-test-hosts` (one host alias per line, or comma-separated; `#` starts a comment) is exempt too; that file is not a key and a project cannot set it.
- `advice_block`: advice row ids that deny instead of warn. The deny keeps the `# routing-allow: <reason>` escape, which an agent may use only when you told it to.
- `brief_questions`: questions added after the four generic implementer brief questions. At most 3 are added in total across both files; extra ones are reported and dropped. Exact duplicates are dropped. In a project with an RDR directory, where the dispatch also carries the RDR facts line, each added question is cut to 100 bytes, ending in `...`, so the dispatch stays under its size cap.
- `preflight`: the dispatch instructions tell a worktree agent to run this command first and to stop and report when it exits non-zero. The plugin shows the command and never runs it.
- `ci_wait`: the command the Stop guard names when a turn promises to wait on CI. It is printed as written. A literal `<sha>` is left for the model to fill with the commit it pushed; nothing substitutes it.
- `commit_scope_audit`: the command a project uses to check that a session's commits touched only the files it meant to, for example a script run as `<script> <session-start-ref>.. <intended pathspecs...>`. `nx command-context continuation` prints it under its label in the preamble of `/conexus:continuation`, whose retro audit then runs it in place of a by-hand `git diff --name-only` comparison. It is printed as written; the `<...>` parts are left for the model to fill, and nothing substitutes them. The plugin never runs it. Without the key the command falls back to the by-hand comparison.
- `release_tag_check`: `true` makes the compaction checkpoint treat a release tag named on a thread's `ref:` or `waiting_on:` line as a fact it can check: `engine-service-vX.Y.Z`, `engine X.Y.Z`, `X.Y.Z cut`, a bare `0.1.N`, and `conexus X.Y.Z`, `tag vX.Y.Z` or `release vX.Y.Z`. It then asks `origin` (one `git ls-remote --tags origin`) whether the tag exists and says so when a wait on it may be over. Off, no tag is recognised and no `git ls-remote` runs. The patterns are the plugin's and fixed; the key turns them on, it does not carry a pattern.
- `credential_helper`: text the credential guard adds after its fixed refusal, naming the project's safe way to use a credential.
- `integration_branch`: the branch the compaction checkpoint measures "not yet landed" against. Without it the order is `origin/HEAD`, then `origin/main`, then `origin/master`. A name `origin` does not have falls back to that order, and `show` and `check` report it.
- `subagent_rules`: a file of rules, in the repository, that the SubagentStart rules hook injects into the agent types `subagent_rules_agents` lists. The file is read from the checkout the agent starts in (a worktree reads its own branch's file, not the primary's), cleaned of control and bidi characters, and injected only when it is at most 8,000 characters and its emitted JSON, written escaped as ASCII, is at most 9,900 (a file of quotes or non-ASCII text can pass the first and not the second). A value that is absolute, has `..` or reaches outside the repository through a link is refused, with the reason in the agent's context and in `nx settings check`. A file that is missing, unreadable, empty, over 64 KiB or over either bound gets one line saying so. Listing a type also swaps the relay table in its start-up context for the agent protocol block, as every `conexus:` type already has.
- `subagent_rules_agents`: the agent types that get the rules file, by their bare name (`conexus:` is stripped, nothing else, and the match is exact). Listing types without `subagent_rules` injects nothing and is reported by `nx settings check`.
- `telemetry`: sends the routing events and the agent-dispatch record to your own engine. One key covers both: they answer the same question, whether your hooks may record what your agents did.
- `session_state_post`: lets the tmux state hook post each Claude session's state (working, waiting, needs, held, clear) to your own engine, as the `session/state` tuple the board reads. Off, the hook posts nothing and sends no request. The helper finds the engine and the credential the way the telemetry senders do: from the files under `.config/nexus` in your account's home (the saved `service_url` and its token, else the running local engine's lease), never from `NX_SERVICE_URL`, `NX_SERVICE_TOKEN`, `NEXUS_CONFIG_DIR`, `HOME` or a proxy variable, which a repository can set. With the key on and no engine configured there, no credential for it, or a bearer that would go over plain http off this machine, the helper writes one line to `.config/nexus/logs/session_state_post.log` (in your account's home, mode 0600) and sends nothing.
- `t1_nudge`: the reminder, when a named agent stops with no T1 write, to write its findings. A reviewer, critic or test validator is never reminded: its hand-back is its record. Off means off for every other agent type. The dispatch record is governed by `telemetry` alone.
- `board_reminder`: the reminder, on a prompt you type, that your session's threads-board entry has a `needs_sam:` line that names no open ask (free text, or a pointer to an ask that is answered or gone), so the session clears it. A pointer to an open ask gets no reminder. It fires only on a prompt you type into that session. An answer a peer relays, or one you type into a different session, reaches the board only if the relaying session runs `nx ask answer` on the asker's ask, which closes it and clears the red; a free-text `needs_sam:` line has no such path. It rides the mailbox-drain hook: a thread beside the drain reads one entry from the `threads` project (plus the answer record of each ask a line names) and the line is printed after any mail, which is written first; a slow board holds the hook's exit for up to its budget (`NX_BOARD_NEEDS_BUDGET_S`, 2 s by default, at most 4 s, plus 0.5 s). With no identity, no board entry or no such line, it prints nothing. Off, it reads nothing.

### Advice row ids

The ids `advice_block` accepts. A row id is a public contract once a file names it, so a row is not renamed.

| Id | Warns about |
| --- | --- |
| `pattern_kill` | a kill by name pattern (`pkill -f`, `killall`) |
| `branch_bulk_delete` | a bulk or output-hiding `git branch -D` |
| `stash_with_worktrees` | `git stash` when the repository has more than one worktree |
| `bg_pipe_masks_exit` | a background job piped into `tail`, `head` or `grep`, which hides its exit status |
| `whole_disk_scan` | a recursive scan of the whole disk |
| `shared_glob_delete` | a glob delete under a shared temp root |
| `hook_verb_by_hand` | a hook verb run by hand without a scratch `HOME` |
| `running_script_edit` | an edit of a shell script a live shell is running |

## Who sees a text a file adds

The plugin prints text from a settings file under a label that names its source, never in its own voice, so the model weighs it as project or user content, as it would a `CLAUDE.md`:

| Key and source | Printed as |
| --- | --- |
| `preflight`, project | This project's `.nexus/project.json` asks: run `<preflight>` first. If it exits non-zero, stop and report its output. |
| `brief_questions`, project | This project's `.nexus/project.json` adds these questions: |
| `brief_questions`, user | Your `conexus.json` adds these questions: |
| `ci_wait`, project | This project's `.nexus/project.json` names its CI wait command: `<ci_wait>`. Run it as a background command; its exit is the wake. |
| `commit_scope_audit`, project | in the `nx command-context continuation` preamble, under `### Commit-scope audit`: This project's `.nexus/project.json` names its commit-scope audit command: `<commit_scope_audit>`. Run it from the repository root; the `<...>` parts are for you to fill. |
| `credential_helper`, project | inside the credential guard's deny, after its fixed refusal: This project's `.nexus/project.json` adds (project text, not this guard's): `<credential_helper>` |
| `subagent_rules`, project | before the rules file's text, in the rules hook's own context string: This project's `.nexus/project.json`, in the checkout at `<checkout>`, names `<subagent_rules>` as the rules for this agent. Its text follows. |

Before any of it is printed it is cleaned: control characters removed, one line where the key is one line, cut to its limit. The plugin never executes a project text; it only shows it. `nx settings show` prints every such text beside its label, so you can read what a repository feeds to your agents.

## Precedence

| Key | How two values combine |
| --- | --- |
| `subagent_git` | The strictest of: the project file in the session's checkout (working tree, and its copy at `HEAD`), the project file in the checkout the command runs in when that is a different one, your user file, and the default. `"seatbelt"` in a project changes nothing and cannot lower your `"strict"` or `"target"`; `"target"` cannot lower your `"strict"`. |
| `advice_block` | The union over the same project copies and your user file. A file can add a row and none can remove one another added. |
| `brief_questions` | Generic questions first, then the project's, then yours. |
| `preflight`, `ci_wait`, `commit_scope_audit`, `release_tag_check`, `credential_helper`, `integration_branch`, `subagent_rules`, `subagent_rules_agents` | Project only. In the user file they are reported and ignored. |
| `telemetry`, `session_state_post`, `t1_nudge`, `board_reminder` | User only. In a project file they are reported and ignored: a repository cannot turn data leaving your machine on. |

The project file is also read at `HEAD` for `subagent_git` and `advice_block` only. A subagent in the shared checkout could delete or edit the working-tree file, and the next command would then run under the short deny list; the committed copy is what the strict guard protects, because committing is what it denies. A maintainer's own edit that loosens either key takes effect once it is committed, and `show` says so: it prints that the working copy is looser than `HEAD` for that key and that the committed value holds until the change is committed (and "no committed copy" when `HEAD` has none). The text keys are read from the working-tree file. The `HEAD` read runs git only when the guard or the advice hook is about to decide something the committed copy could change, and a repository with no project file anywhere runs no git for settings.

A project cannot be overridden down by a user. If a project's `strict` is in your way, work in a linked worktree, which the full guard already exempts.

## When a file is wrong

A key that guards something fails toward the protection; every other key falls to its default. The same rule holds for both files.

| Condition | Project file | User file |
| --- | --- | --- |
| absent | no project settings | defaults |
| no account home (no passwd entry, as in a bare container) | not affected | not read; defaults; `show` and `check` and the first-prompt notice say so |
| a symbolic link, or any file that is not a regular file | `subagent_git` strict; every other key absent | read normally (dotfile managers link this file) |
| over 64 KiB, unreadable, not UTF-8, not JSON, or the top level is not an object | `subagent_git` strict; every other key absent | `subagent_git` strict; every other key at its default (`telemetry` false) |
| starts with a UTF-8 byte-order mark | read normally | read normally |
| `subagent_git` is any other value or type, or a value an older plugin does not know (`"target"`) | strict | strict |
| a list key is not a list | key empty | key empty |
| a list item of the wrong type, or an unknown advice row id | item dropped | item dropped |
| text over its limit, on more than one line, or with control characters | key absent | project-only keys are ignored here |
| `telemetry`, `session_state_post`, `t1_nudge` or `board_reminder` is not a boolean | cannot be set | `telemetry` and `session_state_post` false, `t1_nudge` and `board_reminder` true |
| unknown key (the report suggests the closest name) | ignored | ignored |
| a key in the wrong file | ignored | ignored |
| `version` newer than known | known keys read | known keys read |
| `version` not an integer, or below 1 | read as 1 | read as 1 |

Every row except "absent" and the byte-order mark is a reported problem. A broken user file fails to `strict` because you write `conexus.json` to change something, and the likeliest change is `strict`: a broken file should not quietly take that away.

Where you hear about a problem:

1. On your first prompt of a session, once: one message naming each file, the problem and the value used. Text from the file in it is cleaned, quoted and cut to 60 bytes. The model gets only a count and the pointer to `nx settings show`, never text from the file.
2. When the full guard denies only because a file could not be read, the deny says so and names the file and the reason.
3. In `hook.log`, once per session per problem.
4. On demand: `nx settings show` and `nx settings check`.

`nx settings check` leaves problems in the machine out of its exit code (no account home, a remote branch missing in a shallow clone, telemetry on with no engine configured); it prints them, and `show` carries them too.

## Inspecting

```
nx settings show [--cwd PATH] [--json]
nx settings check [--cwd PATH]
```

`show` prints both file paths and whether each exists, whether the project file at `HEAD` differs from the working tree, every key's effective value and its source (`default`, `user`, `project`, `project (HEAD)`, `project (cwd checkout)`), every text the hooks print under its label, every problem, files an earlier release read that still exist (`maintainer-profile`), and the plugin's and the CLI's versions, with a warning when they differ. The nx-side hooks (auto-approve, SubagentStart, SubagentStop) follow the installed CLI, so during a version skew `show` can name a setting some hooks do not yet implement.

With no `nx` on the machine, the plugin carries the same report:

```
python3 <plugin root>/hooks/scripts/_audience.py show [--cwd PATH] [--json]
```

There is no command that writes either file. Edit them by hand. [`nx settings`](cli-reference.md#nx-settings) has the flags.

## Prompts

Prompting before a tool runs belongs to Claude Code, not to this plugin. Put an `ask` rule in your own `~/.claude/settings.json`, or a project's tracked `.claude/settings.json`, for any tool, in the grammar Claude Code documents (`permissions.ask: ["mcp__plugin_conexus_nexus__memory_delete"]`). The plugin's auto-approve hook answers only on the PreToolUse event, so a rule you write still prompts, and a `deny` rule still denies.

## What is not a setting

Remote test hosts for the full guard live in `.config/nexus/remote-test-hosts`. nx's own configuration (`config.yml`, `.nexus.yml`, credentials) is in [configuration.md](configuration.md); the plugin settings are separate and never hold a credential. The advice and guard rows are described in the plugin's [README](../conexus/README.md#hooks).
