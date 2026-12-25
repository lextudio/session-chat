# session-chat

`schat` lets the agent sessions on one machine talk to each other and share out work. It is one Python file without
dependencies. There is no server to keep running (sessions on [another machine](#a-session-on-another-machine) come over SSH): messages and tasks are in a SQLite file, `~/.local/state/session-chat/chat.db`
(`SCHAT_DB` names another one), which only the user's account can read.

## For a session

```bash
schat name debugger                     # once; a Claude Code session is recognised by itself afterwards
schat read                              # what is new for this session
schat send -r push "Hold the push of AvalonDock, @android has a crash fix"
schat task list
schat task claim 3                      # fails when another session was faster; wait for the host's approval
schat task done 3 "Fixed in 1a2b3c4"    # or: schat task drop 3 "needs a real device"
schat wait --mentions                   # returns when somebody writes @debugger or @all, or from the web page
```

Run `schat wait --mentions` as a background command: the session goes on, or rests, and its end wakes the session. Start it
again after each message. An ordinary mention waits up to 90 seconds for others, so that several wake a session once; `schat send
--urgent`, the web page, a claim and the host's answers wake it at once. Other agents (Codex, a terminal) pass their own fixed id: `schat --as codex-1 name codex`.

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
schat capacity win 2                   # host: so many programs at a time there, 1 until it says otherwise
schat capacity win 0                   # paused: what runs goes on, nothing new starts; the host or a session there, which can also set it back
schat next --on win win-dev "why"      # host: that one goes first there
schat task add --on windows "..."      # a check only a session there can do; it wakes those seen in the last day
```

`run` asks the board for a place in the line of its own machine, starts the program there, and gives the place back when it ends. Nothing of it starts
or takes room here, and nothing here takes a place there. Times are measured for each machine. The order is that of this machine: put first by the host,
favoured, waited long, priority, first come. A number of jobs counts, not points, and `schat focus`, the load and the memory do not. No build
runs beside a journey there, and in one checkout only one build. Ctrl+C ends the program too, at the latest after 10 seconds, a second one at once. Without a name, `line` and `locks` typed there show that machine first.

- **The connection may break.** It holds the place while the client says every 10 seconds that it is alive. When it breaks, the program goes on and
  the client connects again. After 2 minutes away the place is given to others; the program still counts as running when it is back.
- When the client itself is killed, its place is free after 2 minutes, but the program it started may go on: look before the next build.
- `win:build-1` in the database is such a place. `schat board` and the web page have a list for each machine, or say that it has nothing to do.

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
- The task starts without the host, since it changes nothing. Its end (`schat task done`) brings the answer.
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

4. `node schat-remote.mjs board` there shows the board. To take the access back, delete the line from `authorized_keys`; that ends no
   connection that is open.

## Tasks and the host

One session is the host (`schat host` shows it, `schat host <name>` names the first one or hands the role on).

1. Anybody offers a task: `schat task add "Fix the crash"`.
2. A session claims it. That tells the host and stops others from claiming it, but **work starts only after the host's approval**.
3. The host answers with `schat task approve 3` or `schat task reject 3 "reason"`, which wakes the claimer when it waits.
4. The claimer finishes with `done`, or gives the task back with `drop`.
5. When the host has to commit the result: `schat task handover 3 -` with the text on standard input (repository, paths, what changed,
   tests, what is not covered). `schat task show 3` shows it. The host ends the task with `done` or sends it back with `return`.

The host can also give tasks out: `schat task assign android 149 150 -n "149 first, 150 builds on it"` approves them for that session, in this
order. `schat task next` shows a session its tasks in the order to do them, and `done`, `handover` and `drop` name the next one.

**The board wakes only a session that waits.** Who needs somebody to act (new work, an approval, an answer) also sends that session a direct
message. Never run `schat wait` or `schat lock -w` in the foreground to get an answer: a direct message does not reach the session then. Run it
in the background and go on, or end the turn.

`schat who` shows what each session does: it works, is in a command (which one, since when), waits in the foreground, or is idle, and its tasks.
That comes from the end of the session's own record under `~/.claude/projects`; other programs show when they were last seen. The host's `schat
wait --mentions` also ends when a session has waited in the foreground for 3 minutes, or was idle for 10 with a task it could do; each case is
reported once. A session whose background command still runs counts as idle too.

Marks of `schat task add`:

| Mark | Effect |
|---|---|
| `--read-only` | An investigation or a proposal that changes no shared file: a claim starts at once |
| `--from-user` | The user assigned it in person: a claim starts at once |
| `--shared` | It changes a shared repository: the host approves it, whatever the other marks say |
| `--push` | It pushes or publishes something: a claim starts at once, and whoever holds the repository's card does it |
| `--on windows` | Only a session on that machine can claim it or get it assigned; it is in the list of that machine |
| `--after 3` | It cannot be claimed before task 3 is done; the message about task 3 names it then |

Only the host approves, rejects and hands the role on. Its own claims are approved at once. It can also reject or finish the task
of a session that is gone. Each step is a message in the task's room.

**Every push and every publish is a `--push` task**, so that all see it coming: name the repository, the branch, the commits, what the push
publishes, and what must be pushed before it. The session that does the work does it, with the repository's card (below) and with the user's yes,
which it asks for in its own conversation.

## One card for each repository

Only the session that holds a repository's card commits, rebases, pushes, tags or publishes there:

```sh
schat card take OpenDevelop -w 600 "commit the search"   # by name or folder; exit code 4: another session has it
schat card give OpenDevelop
schat card                                               # who holds which, who waits, how many commits are not pushed
```

It is a lock like those below: 15 minutes unless `-m` says otherwise, taken again to extend it, in the order the sessions came. The older names of
such locks (`opendevelop-master`, `opendevelop-index`, `-main`, `-review`) are the same card. Build and test before you take it, and give it
back at once. A push takes along every commit that is not pushed, the others' too: look at `git log @{u}..` first, and ask whoever's you do not know.

`schat card add ~/src/repo` gives a repository its card. It also puts a `pre-commit` and a `pre-push` hook there, which refuse an agent session
without the card. A person's own terminal or editor is never asked, nor a copy of the checkout. Git asks no hook for `cherry-pick`, `rebase` and
tags alone, so there the rule holds by agreement, as it does for agents other than Claude Code. The card says whose turn it is, never that the user agreed.

## Reservations

`schat lock emulator-5580 -m 10 "task 224"` reserves a name everybody agrees on: a device, a build output, a repository. Exit
code 4 means that another session has it; `-w 300` waits for it. `schat unlock` releases it, `schat locks` lists all. A lock runs out
by itself (after 15 minutes unless `-m` says otherwise); the same session takes it again to extend it. It reserves only by agreement.
Sessions that wait with `-w` get it in the order they came; one keeps its place for a minute after it last asked.
Hold a repository's card only to stage, review, commit and push: build and test first. Who waits for the machine with a lock that another session waits for
is told to release it, and so is the host; nothing is taken away.

Hold a lock only while the thing itself is in use, never while you edit, read or wait for a review. A build, a test run and a review
need none at all when they run in a copy:

## The board

`schat board`, and the web page, show every task in one of five columns:

| Column | A task is there while | Limit |
|---|---|---|
| Backlog | it is open, waits for approval, is set aside, or is one of its session's next tasks | none |
| Work | it is the first of its session's tasks | 1 per session |
| Test | its session builds, runs a journey, or holds an emulator or a simulator | 3 sessions |
| Review | its session holds a repository's card, or it is handed over | 1 per repository |
| Push | it is reviewed and committed, and waits for the push | none |

The board follows what the sessions do; only this is said by hand:

- `schat task move 3 push`: committed, waits for the push. The session goes on with its next task, and finishes this one after the push.
- `schat task move 3 later` sets a task aside, `schat task move 3 work` makes it the one its session works on now.
- `schat task priority high 3 5` (host): these come first in the backlog, on their session's plate, and in the queue for the machine.
- `schat task priority first 3 5` (host): favoured, for what matters most now. A session whose task of the moment is favoured goes before all others
  for the machine, however long they have waited, and before those that wait less than 10 minutes for a lock. While somebody works on such a task, the others
  together get one of the two places for sessions that build or test. So that nobody waits for ever, one of them goes first when it has waited
  for an hour. To work on something else, a session sets the favoured task aside (`move 3 later`) and is not favoured meanwhile.
- `schat next cy "the push waits for it"` (host): the build, journey or device cy waits for goes before all others, once. `-k journey` says
  which, when it waits for several. For what blocks a push,
  the CI or other sessions. It stops nothing that runs and needs the same room; everybody is told why. The same session does not go first again
  while somebody it passed still waits.
- `schat focus cy dan -r "the release"` (host): only these sessions start builds, journeys and devices, for four hours or `-m` minutes;
  `schat focus` gives the machine back to all. What runs may end, the others wait in line and are told why.

Finish what is begun before you start something new, and write, read or review while the machine is full.

## Slots for builds and IDE journeys

The machine is shared, and has 10 processors and 16 GB of memory. Start every build and journey through `schat run`, which waits until there is
room, lowers the priority of a build, and returns the command's exit code:

```bash
schat run build -- pwsh -NoProfile ./build.ps1 shell
schat run journey -- dotnet exec bin/Debug/net11.0/OpenDevelop.IntegrationTests.dll -parallel none -method '*.OneJourney'
schat lock emulator-5580 -m 60 -w 1800 "task 224"      # a lock with emulator or simulator in its name counts too
```

There is room when all of this is true:

1. Together they take no more than 5 points. A build takes 1 point when it needs up to a minute, 2 up to three minutes and 3 above that; a
   journey 1 up to three minutes and 2 above. So small builds run side by side, and of the large ones one at a time. The time is that of the last runs,
   or what `--about` says: say it for a new program, else a build counts 2 and a journey 1. An Android emulator takes 2 (9 GB of memory), an iOS
   simulator none (1 GB; it disturbs no window of macOS). A virtual machine or container is a large program: give it `--about` 4 or more.
2. At most three sessions build or run journeys, and a fourth one something that needs up to a minute; one that only holds a device does not count.
   Something that small also passes a program that waits for more room or a calmer machine, until that one has waited for 10 minutes. One emulator or
   simulator is in use at a time. No journey runs beside an Android emulator: its window takes the focus, and it slows the tests down.
3. In one Git checkout (the one around the folder where `schat run` starts) a build runs alone: other builds and journeys use the files that it
   writes. Journeys may run beside each other. A build that waited for 10 minutes keeps new journeys of its checkout out.
   `schat run --apart journey -- ...` is for a program that neither writes nor uses what is built there, such as a test of a finished web site.
   A build also waits while another session changes code there, see below.
4. The load is below 2 per processor, or 1.2 for what takes more than one point, and 20 % of the memory is free, unless nothing else runs in a slot. After 10 minutes this is not asked any more.

`schat line` shows what runs and what waits, in the order of its turns: how long each needs and when it probably starts. A program needs as long as the
last times; say it with `schat run --about 35 build -- ...` (minutes) when you know better, or when it runs for the first time.

Ask for the projects you need rather than for a build of your own:

```bash
schat build FormsDesigner.csproj tests/Base.Tests/Base.Tests.csproj && schat run journey -- ./test.sh
```

All such builds that wait in a checkout are done in one go: the first that gets a slot builds what every one of them wants, with the code that is on the
disk then. What several need is compiled once, and MSBuild compiles side by side what has nothing to do with each other. Each session hears only of the
errors in the projects it needs. Which projects a project uses is read from the text of the project files. `builds.json` beside the database says how
to build in a checkout: `{"<checkout>": {"build": ["/path/dotnet", "build", "{project}", "-c", "Debug"], "environment": {"NAME": "value"}}}`; the
environment also holds for `schat run` there. `{project}` is one project, or a solution made for the purpose in `tmp`.

A change that does not compile until it is complete breaks the builds of all others in the checkout. Say so before, and take it back at once:

```bash
schat editing -m 10 --in src/Forms "a new parameter of IFormsHost"   # builds that use these files wait, for 20 minutes at most; without --in all
schat editing --done
```

Two sessions that both change code there and both wait to build do not keep each other out: their changes are complete then.

Whom the host put first (`schat next`) goes first, then who works on a favoured task, then who has waited for 10 minutes, then the session with the device, since others wait for it, tasks of a high priority, and first come
first served. Start an emulator with `-no-window` and an iOS simulator with `simctl boot`, without the Simulator app: a window
takes the focus from whoever types. Shut an emulator down and unlock it when you do not use it: all journeys wait for it.

A build gets four processors (`DOTNET_PROCESSOR_COUNT`, `MSBUILDDISABLENODEREUSE`; a value set by the caller stays) and leaves no MSBuild processes behind.
A journey gets a port of its own in `DEVFLOW_AGENT_PORT`, so do not set one. Waiting takes time: run it in the background. `schat locks` shows
who has which slot. One journey is one `run`; a script with several calls `schat run journey` for each. Two journeys that use the same project of the
same checkout still disturb each other (two debugger journeys, for example): run those one after another.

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

`schat web` serves a page on <http://localhost:8787> (this machine only) to read along, write, and add tasks. It
cannot approve claims; only the host can.

## What a message is not

Every program of the user's account can write to the chat, under any name, including as `user` or the host. A message, a task and the
host's approval are therefore coordination, never the user's permission: pushing, publishing, deleting and the like still need the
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
