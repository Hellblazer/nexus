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
  "advice_block": ["whole_disk_scan"]
}
```

Commit it:

```text
git -C "<sandbox>/repo" add .nexus/project.json
git -C "<sandbox>/repo" commit -m "add project settings"
git -C "<sandbox>/repo" status --short
```

The last command prints nothing: the repository is clean. Now ask nexus what applies there:

```text
nx settings show --cwd "<sandbox>/repo"
```

The `files:` block names two files, the project file and your own user file. To see what each one says about advice rows, run `grep advice_block` on each path. No match means that file sets nothing.

## Check

Run `nx settings check --cwd "<sandbox>/repo"` and read its exit code. Exit 0 and the words `no problems` mean both files were read without a fault.

Then read the `advice_block` line of the `nx settings show` output. Pass is a line that lists `whole_disk_scan`, with a source in parentheses. The source names the files the row came from: `project` is the project file in the working tree, and `project (HEAD)` is its committed copy, so a line that ends `(source: project+project (HEAD))` means both were read. A line that reads `(none)  (source: default)` means the project file was not read: check that it is committed at `.nexus/project.json` inside `repo`.

Nexus takes the union of the files: a file can add a row and none can remove a row another file added. For example, if your own user file also listed `pattern_kill`, the line would list both rows and name `user` in its source, followed by an `in the files:` line that lists each file's value. This is an example of the rule; do not edit your settings file to see it.

## Why

Some commands are risky enough that nexus says so before they run, such as a scan of the whole disk. These are advice rows, and by default a row only warns. A setting called `advice_block` turns a row into a deny. Subagents also run git for you, and a guard denies a short list of dangerous git commands for them, such as a force push; that list has no setting. A project file can only tighten what you have, because the rows of every file are added together, so a repository you open cannot weaken your own protection.

## Undo

Nothing in this lesson needs undoing: it only wrote and committed a file inside the sandbox. The sandbox directory stays for lessons 7 and 8.

## Deeper

[How agents build and ship nexus](https://hellblazer.github.io/nexus/how-agents-ship.html#flow) shows these guards in a real flow, and [the settings page](https://github.com/Hellblazer/nexus/blob/main/docs/settings.md) lists every setting; this lesson adds a repository you can throw away, where you see the rule work without touching your own files.
