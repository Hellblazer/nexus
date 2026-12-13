# Lesson 1a: Bootstrap the practice repository

## Do

Everything here happens in a throwaway directory, not in your project. This part runs in your own session and writes no RDR record anywhere. Claude Code may ask your permission for commands there, because it lies outside the directory you work in. Where this lesson says `<rdr dir>`, it means the directory you read this lesson file from: the fixtures are in its `fixtures` folder, and the plugin root is three folders above it.

1. Check the storage service, before anything that needs it. A fresh container or a restarted machine can have it down. Run `nx daemon service status`: it prints the endpoint and exits 0 when the service runs, and exits non-zero when it finds no live lease. On a non-zero exit run `nx daemon service start`, which starts the service in the background and returns, then run `nx daemon service status` again and show that it is up. If it is still down, stop and say so: the note and the checks below need the service.
2. Make the practice repository's directory. It prints a real path in your operating system's temporary location, `rdr-tutorial-` and eight hex characters (use `python` if `python3` is not found):

   ```text
   python3 -c 'import os, secrets, tempfile; d = os.path.join(os.path.realpath(tempfile.gettempdir()), "rdr-tutorial-" + secrets.token_hex(4)); os.mkdir(d); print(d)'
   ```

   Call that path `<sandbox>` and put it in double quotes every time a command uses it. Its last part names the T2 projects `<sandbox>_rdr` and `<sandbox>`.
3. Write the note's first lines now, before the next command: `sandbox_dir: <sandbox>` and `created: dir <sandbox>`. The note is this lesson's only T2 write.
4. Make it a git repository, with a name, email and signing setting that belong to this repository only (your own git settings stay as they are):

   ```text
   git init -b main "<sandbox>"
   git -C "<sandbox>" config user.name "RDR Tutorial"
   git -C "<sandbox>" config user.email "tutorial@example.invalid"
   git -C "<sandbox>" config commit.gpgsign false
   ```

5. Take the T3 baseline. This track writes nothing to T3, and lesson 7 compares against it. Run `nx collection list`, show the output, and save it where lesson 7 can read it and git does not see it:

   ```text
   nx collection list > "<sandbox>/.git/t3-baseline.txt"
   ```

6. Run the first-use setup of `/conexus:rdr-create` by hand, not through that skill: the skill writes into the repository your session started in, and that is your own project. Make the folders, then copy three files, where `<root>` is the plugin root: `<root>/resources/rdr/TEMPLATE.md` to `<sandbox>/docs/rdr/TEMPLATE.md`, `<root>/resources/rdr/post-mortem/TEMPLATE.md` to `<sandbox>/docs/rdr/post-mortem/TEMPLATE.md`, and `<root>/resources/rdr/README-TEMPLATE.md` to `<sandbox>/docs/rdr/README.md`:

   ```text
   mkdir -p "<sandbox>/docs/rdr/post-mortem"
   cp "<root>/resources/rdr/TEMPLATE.md" "<sandbox>/docs/rdr/TEMPLATE.md"
   cp "<root>/resources/rdr/post-mortem/TEMPLATE.md" "<sandbox>/docs/rdr/post-mortem/TEMPLATE.md"
   cp "<root>/resources/rdr/README-TEMPLATE.md" "<sandbox>/docs/rdr/README.md"
   ```

7. With the Read and Write tools, copy two programs from `<rdr dir>/fixtures/` into the repository: `greet` to `<sandbox>/greet`, and `vendor/split_lines` to `<sandbox>/vendor/split_lines`. They lose their run permission in the copy, so always run them as `python3 <path>`. The `created: dir` line already covers them.

## Check

Run these:

```text
git -C "<sandbox>" rev-parse --show-toplevel
ls "<sandbox>/docs/rdr" "<sandbox>/docs/rdr/post-mortem" "<sandbox>/vendor"
python3 "<sandbox>/greet" Ada
nx memory list --project "<sandbox>_rdr"
test -s "<sandbox>/.git/t3-baseline.txt" && echo baseline-saved
```

Pass is all five: the first prints `<sandbox>`; the second lists, under their folder names, `README.md`, `TEMPLATE.md` and `post-mortem` for `docs/rdr`, `TEMPLATE.md` for `post-mortem`, and `split_lines` for `vendor` (do not rely on the order of the groups); the third prints `Hello, Ada! Welcome to the practice repo`, a greeting cut at 40 characters; the fourth prints `No entries found.`, so nothing was written to the RDR project; the fifth prints `baseline-saved`, so the T3 baseline file exists and is not empty.

After the output is shown, write `lesson_done: 1a` and `next: 1b`, then print this, with the real path in it:

```text
Restart now. Start Claude Code in the practice repository: run `cd "<sandbox>"`, then `claude`, then `/conexus:tutorial rdr`. The tutorial picks lesson 1b.
```

## Why

The RDR skills write a file, a T2 record and an index row into the repository your session started in. If this lesson ran them, those writes would land in your real project. So this lesson builds the practice repository with plain commands, and you restart inside it before the skills run. The next lesson checks that you did.

## Undo

Nothing to run by hand. `/conexus:tutorial rdr cleanup` removes the directory under its guards, after any T2 titles; `/conexus:tutorial rdr reset` also removes the note.

## Deeper

[Working with RDRs](https://hellblazer.github.io/nexus/rdr.html) explains when to write an RDR, its statuses and its lifecycle from create to close.
