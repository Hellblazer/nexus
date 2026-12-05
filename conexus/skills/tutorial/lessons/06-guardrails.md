# Lesson 6: Guardrails

## Do

Everything here happens in a throwaway directory, not in your project. Claude Code may ask your permission for commands there, because it lies outside the directory you work in.

Make the sandbox. This lesson, lesson 7 and lesson 8 share it. It prints the real path of a new directory in your operating system's temporary location, with a random ending (use `python` if `python3` is not found):

```text
python3 -c 'import os, tempfile; print(os.path.realpath(tempfile.mkdtemp(prefix="tutorial-sandbox-")))'
```

Call that path `<sandbox>`, and put it in double quotes every time a command uses it, because a path may hold spaces. Write the `sandbox_dir:` and `created: dir` lines now, before the next command. Then make a small git repository in it, with a git name and email that belong to this repository only, and with signing off for this repository only (your own git settings stay as they are). The commits here run any git hooks you have set globally; this lesson does not turn them off, and a failing hook of yours will fail the commit:

```text
git init -b main "<sandbox>/repo"
git -C "<sandbox>/repo" config user.name "Tutorial Learner"
git -C "<sandbox>/repo" config user.email "tutorial@example.invalid"
git -C "<sandbox>/repo" config commit.gpgsign false
git -C "<sandbox>/repo" commit --allow-empty -m "first commit"
```

Now write a project settings file, `<sandbox>/repo/.nexus/project.json`, with the Write tool:

```json
{
  "version": 1,
  "subagent_git": "target"
}
```

Commit it, and add a second working directory of the same repository, called a worktree, beside the repository, not inside it:

```text
git -C "<sandbox>/repo" add .nexus/project.json
git -C "<sandbox>/repo" commit -m "add project settings"
git -C "<sandbox>/repo" worktree add --detach "<sandbox>/wt"
git -C "<sandbox>/repo" status --short
```

Write the `created: worktree <sandbox>/wt` line now. The last command prints nothing: the repository is clean. Now ask nexus what applies there:

```text
nx settings show --cwd "<sandbox>/repo"
```

The `files:` block names two files, the project file and your own user file. To see what each one says about git, run `grep subagent_git` on each path. No match means that file sets nothing.

## Check

Run `nx settings check --cwd "<sandbox>/repo"` and read its exit code. Exit 0 and the words `no problems` mean both files were read without a fault.

Then read the `subagent_git` line of the `nx settings show` output. Pass is `subagent_git = target` or `subagent_git = strict`, with a source in parentheses. The line says where the value came from: `(source: project)` when your user file sets nothing stricter, so the project file decided. A line that reads `seatbelt  (source: default)` means the project file was not read: check that it is committed at `.nexus/project.json` inside `repo`.

Nexus takes the strictest value of the files and the default, from loosest to strictest: `seatbelt`, `target`, `strict`. For example, if your own user file said `"subagent_git": "strict"`, the line would read `subagent_git = strict  (source: user)`, followed by an `in the files:` line that lists each file's value. This is an example of the rule; do not edit your settings file to see it.

## Why

Subagents run git for you, and a guard decides which git commands they may run. With `seatbelt`, the default, a short list of dangerous commands is denied, such as a force push. `target` adds one rule to that list: a git command run in the primary checkout, the repository directory itself, may only read, so an agent that must commit works in a linked worktree, like the one this lesson makes. `strict` runs the full guard as well as that rule. A project file can only tighten what you have, because the strictest value wins, so a repository you open cannot weaken your own protection.

## Undo

Remove the worktree, if its real path lies inside the real path of the `sandbox_dir:` that holds it, which is the one you just made (the cleanup guards in the skill apply), then delete its `created: worktree` line:

```text
git -C "<sandbox>/repo" worktree remove "<sandbox>/wt"
git -C "<sandbox>/repo" worktree list
```

The list shows only `repo`. The sandbox directory stays for lessons 7 and 8.

## Deeper

[How agents build and ship nexus](https://hellblazer.github.io/nexus/how-agents-ship.html#flow) shows these guards in a real flow, and [the settings page](https://github.com/Hellblazer/nexus/blob/main/docs/settings.md) lists every setting; this lesson adds a repository you can throw away, where you see the rule work without touching your own files.
