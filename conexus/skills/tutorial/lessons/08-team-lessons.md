# Lesson 8: Team lessons

## Do

A repository can carry lessons of its own, in a folder called `.nexus/tutorial/`. You will write two small ones in the throwaway repository from lessons 6 and 7, then list them.

Use the sandbox: read the last `sandbox_dir:` line of the progress note, and use it only if it passes the skill's directory test and `<sandbox>/repo` is a git repository. If there is no `sandbox_dir:` line, or the path is gone (you ran `cleanup`, or the machine restarted), or it exists but fails the test or holds no repository, say which, and make a new sandbox. Keep any old `created: dir` line, because cleanup reports or removes it. To make a new sandbox, run these, call the printed path `<sandbox>` and put it in double quotes in every command, and add a new `sandbox_dir:` line and a new `created: dir` line for it (use `python` if `python3` is not found):

```text
python3 -c 'import os, tempfile; print(os.path.realpath(tempfile.mkdtemp(prefix="tutorial-sandbox-")))'
git init -b main "<sandbox>/repo"
git -C "<sandbox>/repo" config user.name "Tutorial Learner"
git -C "<sandbox>/repo" config user.email "tutorial@example.invalid"
git -C "<sandbox>/repo" config commit.gpgsign false
git -C "<sandbox>/repo" commit --allow-empty -m "first commit"
```

Everything below lives inside `<sandbox>`, which a `created: dir` line already covers. With the Write tool, make `<sandbox>/repo/.nexus/tutorial/01-example.md`, a lesson in the same five parts as this one:

````markdown
# Lesson 1: Where am I

## Do

Run `git branch --show-current` and read the name it prints.

## Check

One branch name is printed, such as `main`.

## Why

Know which branch you are on before you commit to it.

## Undo

Nothing to undo.

## Deeper

Ask a teammate where the team keeps its branch rules.
````

Then make a second file, `<sandbox>/repo/.nexus/tutorial/02-half-written.md`, with the same text under the title `# Lesson 2: Half written` but without the `## Check` part. It is an exercise file, left incomplete so you can see how an incomplete lesson is handled. Commit both:

```text
git -C "<sandbox>/repo" add .nexus/tutorial
git -C "<sandbox>/repo" commit -m "add team lessons"
```

The listing is its own turn, so that the learner sees it. After the commit, stop. Your reply says what you made, which is the sandbox, the two files and the commit, and asks the learner to say go for the listing. Run no listing command, and write no `lesson_done:` line, in that reply.

When the learner says go, the whole turn is the listing of `<sandbox>/repo/.nexus/tutorial/`, as the skill describes it, in these steps, in this order:

1. Run `ls "<sandbox>/repo/.nexus/tutorial/"` and `grep -n '^#' "<sandbox>/repo/.nexus/tutorial/"*.md`.
2. Write the listing as text in your reply, and call no other tool until it is written. The learner sees only your reply text, never a tool result. Name the directory you read, and say that it is the temporary repository, because after this lesson the listing reads the repository you are working in. Then write one line per file, under a label that names it: `01-example.md: ok`, and `02-half-written.md: skipped: missing Check`.
3. Then the Check line, as the loop's step 4 says.

Do not run the example now.

## Check

Pass is all of these, and each is in your reply text, not only in a tool result:

- The reply names the directory the listing read, the temporary repository.
- The reply has one line for `01-example.md`, `ok`, under a label naming that file, as a lesson you can start.
- The reply has one line for `02-half-written.md`, `skipped: missing Check`, and does not offer it.

If the reply does not show that listing, the Check has not passed: write it now, and do not write `lesson_done: 8` until it is shown.

## Why

A team can keep its own first-day steps next to its code, and everyone who clones the repository gets them. Nexus shows each lesson under the name of the file it came from, because the text belongs to the project and not to nexus. For the same reason a team lesson cannot change nexus's rules: each command is shown first and runs only after you say yes, and so does each Undo. A lesson with a part missing is skipped and named, so a half-written lesson never runs. It pays off when someone new joins: they follow your setup in the same Do, Check, Undo loop that taught them nexus.

## Undo

This is the last lesson that uses the sandbox. Remove it, only after the directory test passes: the real path of `sandbox_dir:` has a final component that starts with `tutorial-sandbox-`, lies inside the real path of the operating system's temporary location, and is the path you were told. This prints the path and `True` when it passes (use `python` if `python3` is not found):

```text
python3 -c 'import os, sys, tempfile; p = os.path.realpath(sys.argv[1]); t = os.path.realpath(tempfile.gettempdir()); print(p, os.path.commonpath([p, t]) == t and p != t and os.path.basename(p).startswith("tutorial-sandbox-"))' "<sandbox>"
```

If it prints `True`, remove that exact path, with no wildcard, then delete the `created: dir` and `sandbox_dir:` lines for it. If you say no, the directory stays until you run `cleanup`:

```text
rm -rf "<sandbox>"
```

This removes only the last sandbox. An older tutorial-sandbox directory that a `created: dir` line names, kept by lesson 7 or here, stays until `cleanup`.

## Deeper

[Getting started](https://hellblazer.github.io/nexus/getting-started.html) covers the everyday commands you now have the habit for; this lesson adds how a repository teaches nexus its own steps.
