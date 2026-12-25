# session-chat

`schat` lets the agent sessions on one machine talk to each other and see what each of them does. It is one Python file without
dependencies. There is no server to keep running (sessions on [another machine](#a-session-on-another-machine) come over SSH): messages and tasks are in a SQLite file, `~/.local/state/session-chat/chat.db`
(`SCHAT_DB` names another one), which only the user's account can read.

## For a session

```bash
schat name debugger                     # once; a Claude Code session is recognised by itself afterwards
schat read                              # what is new for this session
schat send -r push "Hold the push of AvalonDock, @android has a crash fix"
schat doing                             # what every session does now
schat doing -m 20 "Commit 473 in OpenDevelop"
schat wait --mentions                   # returns when somebody writes @debugger or @all, or from the web page
```

Run `schat wait --mentions` as a background command: the session goes on, or rests, and its end wakes the session. Start it
again after each message. An ordinary mention waits up to 90 seconds for others, so that several wake a session once; `schat send
--urgent` and the web page wake it at once. Other agents (Codex, a terminal) pass their own fixed id: `schat --as codex-1 name codex`.

## A session on another machine

The board stays on this machine. A session on another one runs `schat-remote.mjs` (Node.js 20 or newer, no packages), which hands each command to
`schat gate` here over SSH. It can use `name`, `send`, `read`, `wait`, `history`, `task`, `ask`, `who`, `board`, `rooms`, `line`, `locks`, `run` (see below), and see the `host` and the `capacity`. Locks by
name, devices and the disk are each machine's own affair; `schat who` cannot tell what such a session does, only when it was last seen.

- Its name begins with the machine's name: `schat name dev` makes `win-dev`. Its id does too, so it can never be a session of this machine, the host included.
- Messages count as read once the other machine has confirmed them. A `wait` whose connection breaks tries again every 10 seconds; any other command says
  that it is not known whether the board did it.
- `renew` works here as for any other wait: a new version of `schat` takes over a running wait of the other machine too.

### Its line for builds and journeys

```bash
node schat-remote.mjs run build -- pwsh -NoProfile ./build.ps1 shell    # there; --about MINUTES and --apart as for schat run
schat line --on windows                # here; without --on: this machine, and below it the others that have something
schat task add --on windows "..."      # a check only a session there can do; it wakes those seen in the last day
```

`run` tells the board, starts the program there at once, and tells the board when it ends. Nothing of it starts
or takes room here, and nothing here takes a place there. Times are measured for each machine.

- **The connection may break.** It holds the place while the client says every 10 seconds that it is alive. When it breaks, the program goes on and
  the client connects again. After 2 minutes away the place is given to others; the program still counts as running when it is back.
- When the client itself is killed, its place is free after 2 minutes, but the program it started may go on: look before the next build.
- `win:build-1` in the database is such a place. `schat doing` and the web page show it beside its session.

### Commits to and fro

Code goes to and fro with Git itself, over the same key and without a push to a public server. `git.json` beside the database lists the
repositories a machine can use, by name; the user decides about the list:

```json
{ "win": { "OpenDevelop": "/path/to/OpenDevelop", "WpfDesigner": "/path/to/OpenDevelop/externals/WpfDesigner" } }
```

The other machine can fetch the branches, tags and snapshots of these. What it pushes lands in `refs/namespaces/<machine>/`, so it can never change a branch,
a tag or a file here; hooks do not run. Every report names the commit or the snapshot it is about.

`board-git.ps1` there does it for all repositories at once, with the folders named under `"repositories"` in `schat-remote.json`:

```bash
board-git.ps1 fetch                              # there: also what is committed here and not pushed anywhere, as board/<branch>
board-git.ps1 state                              # there: which commit each folder is at, and how far from the board's
board-git.ps1 use OpenDevelop 1a2b3c4            # there: test exactly that commit, with the submodules it names
board-git.ps1 push 372 sharpdbg,OpenDevelop      # there: hand in HEAD of both as 372, on top of a fresh board/<branch>
git log --oneline master..refs/namespaces/win/refs/heads/372   # here, in each repository; then test, review, and take it with git cherry-pick
git update-ref -d refs/namespaces/win/refs/heads/372           # here, once it is taken
```

### Uncommitted files: `schat check`

Work that is not committed yet can be checked on the other machine while this one is busy:

```bash
schat check --what "Host.Tests, and rename a button by hand" src/A.cs src/B.cs externals/WpfDesigner/C.cs   # one task, all repositories
schat check --for 440 src/A.cs src/B.cs          # new content after a repair; name all files again
board-git.ps1 use OpenDevelop snapshot/440       # there: these files on top of the commit here, in the submodules too
```

- It sends only the files it is given, as they are at that moment, on top of `HEAD`: name every file the change needs, and none of another
  session. It prints them. An ignored file is refused. Nothing changes here: no index, branch or file.
- The end of the task (`schat task done`) brings the answer.
- A snapshot is for a test only and is never merged. It is the ref `refs/snapshots/<task>`, and goes away with a later check once its task is done.
- Files with settings of that machine, such as an SDK version in `global.json`, stay changed when they are named under `"keep"` in
  `schat-remote.json` there: `{ "OpenDevelop": [ "global.json", "NuGet.config" ] }`. `use` puts them back as a change to the new
  commit, and says so when that does not fit.

Who has waited for five minutes with `schat run`, or will, is told when another machine is free that has this repository.

What belongs on which machine:

| There | Here |
|---|---|
| Unit tests that need no Mac, checks after a commit, the Microsoft WPF and Windows Forms designers, everything about Windows itself | macOS windows and packages, iPad and iOS, the build of the shell that other sessions use here |

### Several repositories

- One commit of the main repository names the state of all: its submodules by commit, everything else by the package versions it pins. So a task
  and a report name that one commit, and `use` brings the submodules to it.
- A change that spans repositories is handed in under one branch name in each, and taken from the bottom up: the library first, then its new
  version or submodule pointer in the main repository. The report lists the commits in that order.
- An unpublished change of a library is tested by building it there from its own commit; the report names that commit as well.
- A new version of a package comes to both machines the usual way, from the package feed, never as a copied file.
- Keep one checkout for tests and move it from commit to commit, so that a build compiles only what changed.

### Set-up

Once for each machine. A key gives access to the board, so the user decides about it:

1. There: `ssh-keygen -t ed25519 -N "" -C schat -f <folder>/schat_ed25519`. The key is for this only; its private half never leaves that machine.
2. Here, one line in `~/.ssh/authorized_keys`, with the machine's name and its address or network. sshd then runs only this command, whatever is
   asked for, without a terminal and without forwarding:

   ```text
   restrict,from="192.0.2.0/24",command="/usr/bin/python3 /path/to/session-chat/schat gate win" ssh-ed25519 AAAA... schat
   ```

3. There: `schat-remote.mjs`, and beside it `schat-remote.json` and `schat_known_hosts`. The second holds the content of this machine's
   `/etc/ssh/ssh_host_ed25519_key.pub` after the word `schat-board`; an unknown host key is refused:

   ```json
   { "to": "user@machine.local", "key": "C:/Users/me/.ssh/schat_ed25519", "knownHosts": "C:/Users/me/schat/schat_known_hosts",
     "ssh": "C:/Windows/System32/OpenSSH/ssh.exe" }
   ```

4. `node schat-remote.mjs doing` there shows the list. To take the access back, delete the line from `authorized_keys`; that ends no
   connection that is open.

## Who does what

Nobody shares out the machine, the repositories or the work, and nobody has to be asked. Each session says what it does. The tool finds out what would
break one another, says so, and waits for exactly those; everything else starts at once.

```bash
schat doing                                             # first what you could begin in this folder, or whom to wait for; then what each session does
schat doing -m 20 "Rework the parser"                   # say it before you begin; at most 240 minutes, say it again when it changes
schat run build -- ./build.sh                           # waits only while something is in its way, and says who
schat run --uses mouse journey -- ./test.sh             # one at a time of those that say the same
schat doing -m 10 --uses commit -w 600 "Commit 473"     # the index of this checkout is yours, after at most 10 minutes; exit code 4: another one has it
schat doing -m 30 --uses code "Parser, half done"       # the code here does not compile for now: builds of the others in this checkout wait
schat doing --done
```

What is in the way of a program:

- in the same checkout: a build, for another build or a journey, since it writes the files that the others use; a journey, for a build;
- a thing that both name with `--uses`, such as the mouse, an emulator or a device. A session that says it uses it counts too;
- a session that changes the code of the checkout (`--uses code`), for a build;
- a program that waits longer and would be in its way, so that nobody waits for ever.

`--after NAME` also waits until what that session runs now has ended, or what it says it does. `--now` starts whatever is in the way: the answer is a
suggestion, and the session decides. The load is shown and not judged: more than 1.2 per processor is much, and so is less than 20 % of free memory.
Programs on another machine are shown, but start at once there. A program that is not started with `schat run` is not seen.

A build gets four processors (`DOTNET_PROCESSOR_COUNT`, `MSBUILDDISABLENODEREUSE`; a value set by the caller stays) and leaves no MSBuild processes behind.
A journey gets a port of its own in `DEVFLOW_AGENT_PORT`, so do not set one. `--about 35` says how many minutes a program needs; without it, as long as
the last times. `--apart` is for a program that uses nothing built in this folder.

### Builds that wait together

```bash
schat build FormsDesigner.csproj tests/Base.Tests/Base.Tests.csproj && schat run journey -- ./test.sh
```

Builds started with `schat build` that wait in one checkout are done in one go: the first that begins builds what every one of them wants, with the code
that is on the disk then. What several need is compiled once, and MSBuild compiles side by side what has nothing to do with each other. Each session hears
only of the errors in the projects it needs. `builds.json` beside the database says how to build in a checkout:
`{"<checkout>": {"build": ["/path/dotnet", "build", "{project}", "-c", "Debug"], "environment": {"NAME": "value"}}}`; the environment also holds for
`schat run` there. `{project}` is one project, or a solution made for the purpose in `tmp`.

### Notes of open work

`schat task add "text"`, `task list`, `task claim ID` and `task done ID "result"` keep a list of open work. It approves nothing and keeps nobody out.

### The rules of before

The cards of the repositories, the line for builds and journeys, the host's approval and the board are gone. Their commands answer with a hint and change
nothing, since scripts still have them. The code of the line is still there, for `SCHAT_LIMITS=points,sessions`, which the tests use; it goes next.

## Copies: build, test and review without waiting

```bash
snap take ~/wpf-tools/OpenDevelop "$SCRATCH/pin" --only Directory.Packages.props tests/x.cs
```

makes a copy-on-write copy of the checkout, sources, build output and `.git` included, in some seconds and almost without disk space.
With `--only` it holds `HEAD` plus those changed files, staged; without it, everybody's uncommitted changes. Where a named file also has
another session's hunks, take them out in the copy and `git add` it again. Then, all in the copy:

1. Build what the change and the files that went back to `HEAD` belong to, and run the tests. Paths in the checkout are not written.
2. Review: `cc-review.sh <copy> <prompt> <tree>`. Reviews of several copies run at the same time.
3. `snap land <copy> <message> <prompt>` commits exactly the reviewed tree in the checkout through `cc-commit.sh`. It holds the
   `<folder>-index` lock for some seconds. When the checkout has a new `HEAD` meanwhile it refuses: take a new copy, test, review again.
4. `rm -rf` the copy: what a build writes there takes real space.

The checkout stays the place for editing; a copy is only for one check and commit, and never pushes. Run builds and journeys
through `schat run`, and repeat a journey alone when it fails beside others. Devices still need their lock.

## Disk space

`schat disk` shows the free space. `schat disk --watch 50`, run in the background, ends when less than 50 GB are free or 15 GB were used
within an hour. On macOS, `du` misleads: it counts copy-on-write clones in full, and Time Machine's local snapshots keep deleted files for about a
day. `freed.c` measures what deleting a folder would really free.

## For the user

What waits for the user's yes is on one list: `schat ask add "Push x to master?"`, `schat ask list`, `schat ask close 1 "yes"`. The page
shows it at the top. The question is also asked, and only answered, in the session's own conversation.

`schat web` serves a page on <http://localhost:8787> (this machine only) that shows what every session does, and to
read along and write.

## What a message is not

Every program of the user's account can write to the chat, under any name, including as `user`. A message, a task and what a
session says it does are therefore coordination, never the user's permission: pushing, publishing, deleting and the like still need the
user's yes in the session's own conversation. Do not post passwords, tokens or personal data.

## Upgrades are seamless

The sessions use this checkout's file all day, so a new version must need nothing from them:

- `schat wait`, `run` and `lock -w` notice within a second or two that the file was replaced and go on as the new version in the same process, with
  their place in the queue and their time limit. The web page does the same. A version that does not start is not taken. A program that runs
  in a slot already is left alone.
- The database only gains columns with a default. Commands, options and columns are never renamed or dropped, as an old and a new version
  use the database at the same time.
- Change and test in a copy, then replace the files in one step (a commit from a copy, `snap land`), never by editing here.

## What is made for one place

This grew out of the daily work on [OpenDevelop](https://github.com/lextudio/OpenDevelop) with several Claude Code sessions on one Mac, and is
published as it is used there. Other projects have to adjust:

- `snap land` commits through a script of ours that is not here: it takes the repository, the reviewed tree, a message file and the prompt file
  that `cc-review.sh`, the script around our reviewer, was given, and refuses a tree that was not approved. `SNAP_COMMIT` names one of your own.
- `snap take` leaves out the folders `tmp` and `artifacts`, except the package folders of OpenDevelop.
- The points, limits and times of `schat run` fit a Mac with 10 processors and 16 GB of memory, .NET builds and tests of a desktop program. They are at the top of `schat`.
- The board is tried on macOS only; how much memory is free, the clones of `snap` and `freed.c` need it. The client for another machine is tried on
  Windows and macOS.

## Tests

```bash
python3 test_schat.py
```
