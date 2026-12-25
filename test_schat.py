import http.client
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
os.environ["SCHAT_LIMITS"] = "4,2"  # what these tests count on; the tool itself may allow more
sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader("schat", str(HERE / "schat"))
schat = importlib.util.module_from_spec(importlib.util.spec_from_loader("schat", loader))
loader.exec_module(schat)


class SchatTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.folder.name, "state", "chat.db")
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE_CODE")}
        self.env["SCHAT_DB"] = self.path
        self.env["SCHAT_MACHINE"] = "0.5,80"
        self.env.pop("SCHAT_SLOT", None)  # these tests may run in a slot themselves
        self.machine, schat.machine = schat.machine, lambda: (0.5, 80)

    def tearDown(self):
        schat.machine = self.machine
        self.folder.cleanup()

    def run_as(self, person, *arguments, **options):
        env = dict(self.env, CLAUDE_CODE_HOST_SESSION_ID=person) if person else self.env
        return subprocess.run([str(HERE / "schat"), *arguments], env=env, capture_output=True, text=True, timeout=30, **options)

    def name(self, *names):
        for n in names:
            self.assertEqual(0, self.run_as("id-" + n, "name", n).returncode)

    def test_a_message_reaches_the_others_once_and_not_its_sender(self):
        self.name("ann", "bob")
        self.assertEqual(0, self.run_as("id-ann", "send", "-r", "push", "请先别推送").returncode)
        self.assertIn("#push ann: 请先别推送", self.run_as("id-bob", "read").stdout)
        self.assertEqual("No new messages.\n", self.run_as("id-bob", "read").stdout)
        self.assertEqual("No new messages.\n", self.run_as("id-ann", "read").stdout)

    def test_reading_one_room_keeps_the_other_unread(self):
        self.name("ann", "bob")
        self.run_as("id-ann", "send", "-r", "one", "first")
        self.run_as("id-ann", "send", "-r", "two", "-", input="line 1\nline 2")
        self.assertNotIn("line 1", self.run_as("id-bob", "read", "-r", "one").stdout)
        self.assertIn("line 1\n    line 2", self.run_as("id-bob", "read").stdout)

    def gate(self, person, *arguments, given="", machine="win", program=None, also=""):
        """One command of a session on another machine, as sshd starts it."""
        request = json.dumps({"person": person, "arguments": arguments, "input": given}) + "\n" + also
        gate = subprocess.Popen([program or str(HERE / "schat"), "gate", machine], env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(lambda: [s.close() for s in (gate.stdin, gate.stdout, gate.stderr)])
        self.addCleanup(gate.wait)
        self.addCleanup(gate.kill)
        gate.stdin.write(request.encode())
        gate.stdin.flush()
        return gate

    def gate_answer(self, *arguments, **options):
        gate = self.gate(*arguments, **options)
        code = gate.wait(30)
        return code, (gate.stdout.read() + gate.stderr.read()).decode()

    def test_a_session_on_another_machine_uses_the_board(self):
        self.name("ann")
        self.run_as("id-ann", "host", "ann")
        self.assertEqual((0, "This session is 'win-dev'.\n"), self.gate_answer("s1", "name", "dev"))
        self.assertEqual(0, self.gate_answer("s1", "send", "-", given="第一行\nline 2")[0])
        self.assertIn("win-dev: 第一行\n    line 2", self.run_as("id-ann", "read").stdout)
        self.run_as("id-ann", "task", "add", "Test on Windows")
        self.assertIn("waits for the host's approval", self.gate_answer("s1", "task", "claim", "1")[1])
        self.assertEqual(2, self.gate_answer("s1", "task", "approve", "1")[0])
        self.run_as("id-ann", "task", "approve", "1")
        bundle = "A" * 76 + "\n"
        code, answer = self.gate_answer("s1", "task", "handover", "1", "-", given="BUNDLE\n" + bundle * 1900)
        self.assertEqual(0, code, answer)
        self.assertIn("(with commits: schat task show 1)", self.run_as("id-ann", "read").stdout)
        self.assertEqual(bundle * 1900, self.run_as(None, "task", "show", "1").stdout.split("BUNDLE\n")[1])
        self.assertIn("Task 1 is done", self.run_as("id-ann", "task", "done", "1", "passed").stdout)

    def test_another_machine_can_do_nothing_else(self):
        self.name("ann")
        self.gate_answer("s1", "name", "dev")
        for arguments in (["run", "build", "--", "id"], ["lock", "x"], ["unlock", "x"], ["web"], ["gate", "win"], ["disk"], ["focus"], ["next", "ann", "x"],
                          ["editing", "x"], ["host", "win-dev"], ["--as", "id-ann", "read"], []):
            code, answer = self.gate_answer("s1", *arguments)
            self.assertEqual(2, code, arguments)
            self.assertIn("Another machine can use", answer)
        self.assertNotEqual(0, self.gate_answer("s1", "send", "--as", "id-ann", "x")[0])
        self.assertEqual(2, self.gate_answer("id-ann:1", "read")[0])
        self.assertIn("Name this session first", self.gate_answer("id-ann", "read")[1])  # the id of a session here is another one there

    def test_the_key_of_another_machine_runs_no_command(self):
        reading, writing = os.pipe()  # stays open, as when the other side sends no end of input
        self.addCleanup(os.close, reading)
        self.addCleanup(os.close, writing)
        gate = subprocess.run([str(HERE / "schat"), "gate", "win"], env=dict(self.env, SSH_ORIGINAL_COMMAND="whoami"), stdin=reading,
                              capture_output=True, text=True, timeout=20)
        self.assertEqual((2, "", "schat: This key is for the board and its listed Git repositories only.\n"), (gate.returncode, gate.stdout, gate.stderr))

    def git(self, folder, *arguments, check=True, **variables):
        env = dict({k: v for k, v in self.env.items() if not k.startswith("GIT_")}, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", **variables)
        for role in ("AUTHOR", "COMMITTER"):
            env.update({"GIT_%s_NAME" % role: "t", "GIT_%s_EMAIL" % role: "t@t"})
        result = subprocess.run(["git", "-C", str(folder), *arguments], env=env, capture_output=True, text=True, timeout=60)
        if check:
            self.assertEqual(0, result.returncode, result.stderr)
        return result

    def repositories(self):
        """A repository here with a stash and a hook, and what the other machine uses as ssh: it passes the command on as sshd does."""
        folder = Path(self.folder.name)
        here = folder / "here"
        here.mkdir()
        self.git(here, "init", "-q", "-b", "master")
        (here / "a").write_text("1")
        self.git(here, "add", "a")
        self.git(here, "commit", "-qm", "first")
        (here / "a").write_text("2")
        self.git(here, "stash")
        self.git(here, "tag", "v1")
        for hook in ("pre-receive", "update", "post-receive"):
            path = here / ".git/hooks" / hook
            path.parent.mkdir(exist_ok=True)
            path.write_text("#!/bin/sh\ntouch '%s'\n" % (folder / "hook-ran"))
            path.chmod(0o755)
        Path(self.path).parent.mkdir(exist_ok=True)
        (Path(self.path).parent / "git.json").write_text(json.dumps({"win": {"Product": str(here)}, "mac": {"Other": str(here)}}))
        ssh = folder / "ssh"
        ssh.write_text('#!/bin/sh\nfor last; do :; done\nSSH_ORIGINAL_COMMAND="$last" exec \'%s\' gate win\n' % (HERE / "schat"))
        ssh.chmod(0o755)
        return here, {"GIT_SSH_COMMAND": str(ssh), "GIT_SSH_VARIANT": "ssh"}

    def test_another_machine_fetches_a_listed_repository_and_hands_in_commits_apart(self):
        here, ssh = self.repositories()
        there = Path(self.folder.name) / "there"
        self.git(self.folder.name, "clone", "-q", "ssh://u@board/Product", str(there), **ssh)
        refs = self.git(there, "ls-remote", "origin", **ssh).stdout
        self.assertEqual({"HEAD", "refs/heads/master", "refs/tags/v1"}, {line.split("\t")[1] for line in refs.splitlines()} - {"refs/tags/v1^{}"})
        self.git(there, "commit", "-q", "--allow-empty", "-m", "from there")
        before = self.git(here, "rev-parse", "master").stdout
        self.git(there, "push", "-q", "origin", "HEAD:refs/heads/fix-1", **ssh)
        self.assertEqual(self.git(there, "rev-parse", "HEAD").stdout, self.git(here, "rev-parse", "refs/namespaces/win/refs/heads/fix-1").stdout)
        self.assertEqual(before, self.git(here, "rev-parse", "master").stdout)
        self.git(there, "push", "-f", "origin", "HEAD:refs/heads/master", "HEAD:refs/tags/v1", check=False, **ssh)
        self.assertEqual(before * 2, self.git(here, "rev-parse", "master", "v1").stdout)
        self.assertEqual("", self.git(here, "status", "--porcelain").stdout)
        self.assertFalse((Path(self.folder.name) / "hook-ran").exists())
        # What was handed in is not offered again, and the machine can take it back
        self.assertNotIn("fix-1", self.git(there, "ls-remote", "origin", **ssh).stdout)
        self.git(there, "push", "-q", "origin", ":refs/heads/fix-1", **ssh)
        self.assertNotIn("fix-1", self.git(here, "for-each-ref").stdout)

    def test_another_machine_reaches_no_other_repository_and_no_other_command_of_git(self):
        here, _ = self.repositories()
        for command, answer in (("git-upload-pack 'Other'", "It can use: Product."), ("git-upload-pack '%s'" % here, "listed Git repositories only"),
                                ("git-receive-pack '../here'", "listed Git repositories only"), ("git-upload-pack '..'", "It can use: Product."),
                                ("git-upload-pack 'Product'; id", "listed Git repositories only"), ("git-upload-pack 'Product'\nid", "listed Git repositories only"),
                                ("git-upload-pack --upload-pack=id 'Product'", "listed Git repositories only"),
                                ("git-upload-archive 'Product'", "listed Git repositories only"), ("git upload-pack 'Product'", "listed Git repositories only")):
            asked = subprocess.run([str(HERE / "schat"), "gate", "win"], env=dict(self.env, SSH_ORIGINAL_COMMAND=command), stdin=subprocess.DEVNULL,
                                   capture_output=True, text=True, timeout=20)
            self.assertEqual((2, ""), (asked.returncode, asked.stdout), command)
            self.assertIn(answer, asked.stderr, command)
        (Path(self.path).parent / "git.json").unlink()
        asked = subprocess.run([str(HERE / "schat"), "gate", "win"], env=dict(self.env, SSH_ORIGINAL_COMMAND="git-upload-pack 'Product'"),
                               stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20)
        self.assertIn("It can use: none.", asked.stderr)

    @unittest.skipUnless(shutil.which("pwsh"), "needs pwsh")
    def test_board_git_moves_several_repositories(self):
        here, ssh = self.repositories()
        folder = Path(self.folder.name)
        inner = folder / "inner"
        self.git(folder, "clone", "-q", str(here), str(inner))
        self.git(here, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(inner), "lib")
        self.git(here, "commit", "-qm", "with lib")
        lib = here / "lib"
        (Path(self.path).parent / "git.json").write_text(json.dumps({"win": {"Product": str(here), "Lib": str(lib)}}))
        there = folder / "there"
        self.git(folder, "-c", "protocol.file.allow=always", "clone", "-q", "--recurse-submodules", str(here), str(there))
        # New commits here that no other server has: of the submodule, and of the main repository that names it
        self.git(lib, "checkout", "-q", "-B", "master")
        self.git(lib, "commit", "-q", "--allow-empty", "-m", "lib 2")
        self.git(here, "commit", "-qam", "takes lib 2")
        settings = folder / "remote.json"
        settings.write_text(json.dumps({"to": "u@board", "key": "k", "knownHosts": "h", "ssh": ssh["GIT_SSH_COMMAND"],
                                        "repositories": {"Product": str(there), "Lib": str(there / "lib")}}))

        def board(*arguments):
            env = dict({k: v for k, v in self.env.items() if not k.startswith("GIT_")}, SCHAT_REMOTE=str(settings), GIT_CONFIG_GLOBAL=os.devnull)
            result = subprocess.run(["pwsh", "-NoProfile", "-File", str(HERE / "board-git.ps1"), *arguments], env=env, capture_output=True, text=True, timeout=120)
            return result.returncode, result.stdout + result.stderr
        self.assertEqual((0, "Product fetched\nLib fetched\n"), board("fetch"))
        self.assertIn("0 ahead of and 1 behind board/master", board("state")[1])
        wanted = self.git(here, "rev-parse", "HEAD").stdout.strip()
        self.assertEqual(0, board("use", "Product", wanted)[0])
        self.assertEqual(wanted, self.git(there, "rev-parse", "HEAD").stdout.strip())
        self.assertEqual(self.git(lib, "rev-parse", "HEAD").stdout, self.git(there / "lib", "rev-parse", "HEAD").stdout)
        for repository in (there / "lib", there):
            self.git(repository, "commit", "-q", "--allow-empty", "-m", "from there")
        self.assertEqual(0, board("push", "372", "Lib,Product")[0])
        for repository, original in ((there, here), (there / "lib", lib)):
            self.assertEqual(self.git(repository, "rev-parse", "HEAD").stdout, self.git(original, "rev-parse", "refs/namespaces/win/refs/heads/372").stdout)
        self.assertIn("'Other' is not in", board("push", "372", "Other")[1])
        (there / "a").write_text("mine")
        code, answer = board("use", "Product", wanted + "~1")
        self.assertNotEqual(0, code)
        self.assertIn("not committed", answer)
        self.assertEqual("mine", (there / "a").read_text())

    def check(self, folder, *arguments):
        env = dict(self.env, CLAUDE_CODE_HOST_SESSION_ID="id-ann")
        return subprocess.run([str(HERE / "schat"), "check", *arguments], cwd=folder, env=env, capture_output=True, text=True, timeout=30)

    def test_uncommitted_files_are_checked_on_another_machine(self):
        here, ssh = self.repositories()
        self.name("ann", "bob")
        self.gate_answer("s1", "name", "dev")
        for name, text in (("a", "mine"), ("b", "somebody else's"), ("new", "new")):
            (here / name).write_text(text)
        (here / ".git/info/exclude").write_text("secret\n")
        (here / "secret").write_text("x")
        before = [self.git(here, *c).stdout for c in (("status", "--porcelain"), ("rev-parse", "HEAD"), ("branch", "-a"), ("stash", "list"))]
        ran = self.check(here, "--what", "Run it", "a", str(here / "new"))
        self.assertEqual(0, ran.returncode, ran.stderr)
        self.assertIn("Task 1 asks for the check on win.", ran.stdout)
        self.assertRegex(ran.stdout, r"Product \w{10}\n  a\n  new\n$")
        self.assertEqual(before, [self.git(here, *c).stdout for c in (("status", "--porcelain"), ("rev-parse", "HEAD"), ("branch", "-a"), ("stash", "list"))])
        self.assertEqual(["a", "new"], self.git(here, "ls-tree", "--name-only", "refs/snapshots/1").stdout.split())
        self.assertEqual("mine", self.git(here, "show", "refs/snapshots/1:a").stdout)
        self.assertEqual(before[1], self.git(here, "rev-parse", "refs/snapshots/1^").stdout)
        # The session there hears of it, may start without the host, and fetches it
        self.assertRegex(self.gate_answer("s1", "history")[1], r"@win-dev Task 1 is open: Run it \| board-git.ps1 use Product snapshot/1 \(Product \w{10} with 2 changed files\)")
        self.assertIn("refs/snapshots/1", self.git(here, "ls-remote", "ssh://u@board/Product", **ssh).stdout)
        self.assertEqual(0, self.gate_answer("s1", "task", "claim", "1")[0])
        # Only new content for its own check that is still open; a deleted file is deleted there
        (here / "a").unlink()
        self.assertIn("no open check of yours", self.run_as("id-bob", "check", "--for", "1").stderr)
        self.assertEqual(0, self.check(here, "--for", "1", "a").returncode)
        self.assertEqual("", self.git(here, "ls-tree", "--name-only", "refs/snapshots/1").stdout)
        self.assertIn("@win-dev Task 1 has new content", self.gate_answer("s1", "history")[1])
        self.assertEqual(0, self.gate_answer("s1", "task", "done", "1", "good")[0])
        self.assertIn("no open check of yours", self.check(here, "--for", "1", "new").stderr)
        # What is refused makes no task; the next check removes the snapshot of the one that is done
        for files, why in ((["secret"], "ignored"), (["missing"], "did not match"), ([str(HERE / "schat")], "none of the repositories for win: Product")):
            refused = self.check(here, "--what", "x", *files)
            self.assertEqual(2, refused.returncode, refused.stdout)
            self.assertIn(why, refused.stderr)
        self.assertEqual("", self.run_as("id-ann", "task", "list").stdout)
        self.assertIn("Task 2 ", self.check(here, "--what", "The commit itself").stdout)
        self.assertEqual("refs/snapshots/2 " + before[1], self.git(here, "for-each-ref", "--format=%(refname) %(objectname)", "refs/snapshots").stdout)

    @unittest.skipUnless(shutil.which("pwsh"), "needs pwsh")
    def test_a_snapshot_of_two_repositories_beside_the_settings_of_the_machine(self):
        here, ssh = self.repositories()
        folder = Path(self.folder.name)
        inner = folder / "inner"
        self.git(folder, "clone", "-q", str(here), str(inner))
        self.git(here, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(inner), "lib")
        (here / "pins").write_text("sdk 1\n\n\n\n\nlib 1\n")
        self.git(here, "add", "pins")
        self.git(here, "commit", "-qm", "with lib")
        (Path(self.path).parent / "git.json").write_text(json.dumps({"win": {"Product": str(here), "Lib": str(here / "lib")}}))
        there = folder / "there"
        self.git(folder, "-c", "protocol.file.allow=always", "clone", "-q", "--recurse-submodules", str(here), str(there))
        settings = folder / "remote.json"
        settings.write_text(json.dumps({"to": "u@board", "key": "k", "knownHosts": "h", "ssh": ssh["GIT_SSH_COMMAND"], "keep": {"Product": ["pins"]},
                                        "repositories": {"Product": str(there), "Lib": str(there / "lib")}}))

        def use(commit):
            env = dict({k: v for k, v in self.env.items() if not k.startswith("GIT_")}, SCHAT_REMOTE=str(settings), GIT_CONFIG_GLOBAL=os.devnull,
                       **{"GIT_%s_%s" % (a, b): "t@t" for a in ("AUTHOR", "COMMITTER") for b in ("NAME", "EMAIL")})
            result = subprocess.run(["pwsh", "-NoProfile", "-File", str(HERE / "board-git.ps1"), "use", "Product", commit], env=env, capture_output=True, text=True, timeout=120)
            return result.returncode, result.stdout + result.stderr
        self.name("ann")
        self.gate_answer("s1", "name", "dev")
        (there / "pins").write_text("sdk 9\n\n\n\n\nlib 1\n")  # this machine's own
        (here / "pins").write_text("sdk 1\n\n\n\n\nlib 2\n")
        (here / "lib/a").write_text("changed")
        self.assertEqual(0, self.check(here, "--what", "Both", "pins", "lib/a").returncode)
        self.assertEqual(0, use("snapshot/1")[0])
        self.assertEqual("sdk 9\n\n\n\n\nlib 2\n", (there / "pins").read_text())
        self.assertEqual("changed", (there / "lib/a").read_text())
        self.assertEqual("", self.git(there, "stash", "list").stdout)
        self.assertEqual(0, use("board/master")[0])  # and back
        self.assertEqual("sdk 9\n\n\n\n\nlib 1\n", (there / "pins").read_text())
        self.assertEqual("1", (there / "lib/a").read_text())
        (here / "pins").write_text("sdk 2\n\n\n\n\nlib 1\n")
        self.assertEqual(0, self.check(here, "--for", "1", "pins").returncode)
        code, answer = use("snapshot/1")
        self.assertNotEqual(0, code)
        self.assertIn("settings of this machine do not fit", answer)
        self.assertIn("board-git", self.git(there, "stash", "list").stdout)

    def test_who_waits_long_hears_of_a_free_machine(self):
        here, _ = self.repositories()
        self.name("ann", "bob")
        chat = schat.Chat(self.path)
        said, real = sys.stderr, schat.database_path

        def free():
            other = schat.Chat(self.path)
            other.free_slot("id-ann:1")
            other.close()
        try:
            def run():
                sys.stderr = io.StringIO()
                chat.take_slot("id-ann:1", "ann", "build", folder=str(here), command="long", about=1200)
                helper = threading.Timer(1, free)
                helper.start()
                self.assertEqual(0, schat.run(chat, "id-bob", "bob", "build", ["true"], 0.1, folder=str(here)))
                helper.join()
                return sys.stderr.getvalue()
            schat.database_path = lambda: Path(self.path)
            self.assertNotIn("is free", run())  # nobody is there
            self.gate_answer("s1", "name", "dev")
            self.assertEqual(1, run().count("win is free."))
            chat.db.execute("INSERT INTO paused VALUES('win')")
            self.assertNotIn("is free", run())
        finally:
            sys.stderr = said
            schat.database_path = real
            chat.close()

    def test_who_joins_starts_with_what_comes_from_then_on(self):
        self.name("ann")
        self.run_as("id-ann", "send", "@all old")
        self.name("bob")
        self.assertEqual("No new messages.\n", self.run_as("id-bob", "read").stdout)
        self.assertIn("old", self.run_as("id-bob", "history").stdout)
        self.run_as("id-ann", "send", "new")
        self.name("bob")  # said again, it loses nothing
        self.assertIn("ann: new", self.run_as("id-bob", "read").stdout)

    def test_another_machine_marks_messages_read_once_they_arrived(self):
        self.name("ann")
        self.gate_answer("s1", "name", "dev")
        self.run_as("id-ann", "send", "hello")
        gate = self.gate("s1", "read")
        while not gate.stdout.readline().startswith(b"\x1e"):
            pass
        gate.stdin.close()  # the connection breaks before the answer
        self.assertEqual(1, gate.wait(30))
        gate = self.gate("s1", "read")
        while not gate.stdout.readline().startswith(b"\x1e"):
            pass
        gate.stdin.write(b"yes\n")
        gate.stdin.flush()
        self.assertEqual(0, gate.wait(30))
        self.assertIn("No new messages", self.gate_answer("s1", "read")[1])

    def test_a_wait_of_another_machine_ends_with_its_connection(self):
        self.gate_answer("s1", "name", "dev")
        gate = self.gate("s1", "wait", "--mentions")
        with self.assertRaises(subprocess.TimeoutExpired):
            gate.wait(2)
        gate.stdin.close()
        self.assertEqual(1, gate.wait(30))

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_the_client_for_another_machine(self):
        self.name("ann")
        settings = os.path.join(self.folder.name, "remote.json")
        with open(settings, "w") as file:
            json.dump({"ssh": [str(HERE / "schat"), "gate", "win"]}, file)

        def client(*arguments, **options):
            return subprocess.run(["node", str(HERE / "schat-remote.mjs"), *arguments], capture_output=True, text=True, timeout=60,
                                  env=dict(self.env, SCHAT_REMOTE=settings, CLAUDE_CODE_HOST_SESSION_ID="s1"), **options)
        self.assertEqual("This session is 'win-dev'.\n", client("name", "dev").stdout)
        self.assertEqual(0, client("send", "-", input="你好\n@ann").returncode)
        self.assertIn("win-dev: 你好\n    @ann", self.run_as("id-ann", "read").stdout)
        self.run_as("id-ann", "send", "-u", "@win-dev 开始")
        answer = client("wait", "--mentions")
        self.assertEqual((0, ""), (answer.returncode, answer.stderr))
        self.assertIn("ann: @win-dev 开始\n", answer.stdout)
        self.assertNotIn("\x1e", answer.stdout)
        self.assertEqual("No new messages.\n", client("read").stdout)
        self.assertEqual(3, client("wait", "-t", "0").returncode)
        self.assertEqual(2, client("lock", "x").returncode)
        # nobody reads the output any more, as with '| head': no error, and messages stay unread
        self.run_as("id-ann", "send", "-u", "@win-dev again")
        for arguments in (["line"], ["read"]):
            reader, writer = os.pipe()
            os.close(reader)
            answer = subprocess.run(["node", str(HERE / "schat-remote.mjs"), *arguments], stdout=writer, stderr=subprocess.PIPE, text=True, timeout=60,
                                    env=dict(self.env, SCHAT_REMOTE=settings, CLAUDE_CODE_HOST_SESSION_ID="s1"))
            os.close(writer)
            self.assertEqual("", answer.stderr)
        self.assertIn("ann: @win-dev again", client("read").stdout)

    def holding(self, person, job, kind="build", program=None, **more):
        """A gate that keeps a place for a program on another machine, and a function that returns the next line it says."""
        given = dict({"job": job, "kind": kind, "about": None, "runs": None, "folder": "c:/x", "command": "make"}, **more)
        gate = self.gate(person, "hold", json.dumps(given), program=program)

        def says():
            line = gate.stdout.readline().decode()
            self.assertTrue(line.startswith("\x1e"), line or gate.stderr)
            return line[1:].strip()
        return gate, says

    def tell(self, gate, text):
        gate.stdin.write(text.encode() + b"\n")
        gate.stdin.flush()

    def test_another_machine_has_a_line_of_its_own(self):
        self.name("ann")
        self.gate_answer("s1", "name", "dev")
        self.gate_answer("s2", "name", "sign")
        chat = schat.Chat(self.path)
        self.addCleanup(chat.close)
        first, says_first = self.holding("s1", 11)
        self.assertEqual("go 1", says_first())
        second, says_second = self.holding("s2", 12, "journey", folder="c:/y", about=120)
        self.assertRegex(says_second(), "says waits, win-dev builds there; starts in about 10 min")
        # Nothing of it takes room here
        self.assertEqual(({}, []), (chat.testers(devices=True), chat.line()))
        self.assertEqual(1, chat.take_slot("id-ann:1", "ann", "build"))
        chat.free_slot("id-ann:1")
        here = self.run_as("id-ann", "line").stdout
        self.assertRegex(here, r"\A\nOn win:\nruns +build-1 +win-dev .*\| make\nwaits +journey +win-sign .*needs about 2 min.*win-dev builds there")
        there = self.gate_answer("s1", "line")[1]
        self.assertTrue(there.startswith("runs "), there)
        self.assertEqual(there, self.run_as("id-ann", "line", "--on", "windows").stdout)
        self.assertEqual("", self.run_as("id-ann", "line", "--on", "mac").stdout)
        self.assertIn("On win:\nbuild-1  win-dev", self.run_as("id-ann", "locks").stdout)
        self.assertEqual(2, self.run_as("id-ann", "line", "--on", "linux").returncode)
        self.assertIn("ON WIN\n  runs   build-1", self.run_as("id-ann", "board").stdout)
        self.tell(first, "done 0 90")
        self.assertEqual("bye", says_first())
        self.assertEqual(0, first.wait(10))
        self.assertEqual("go 1", says_second())
        self.assertEqual((90, None), (chat.estimate("win/s1", "win:build", "other"), chat.estimate("id-ann", "build", "make")))

    def test_a_program_elsewhere_keeps_its_place_when_the_connection_breaks(self):
        self.gate_answer("s1", "name", "dev")
        self.gate_answer("s2", "name", "sign")
        chat = schat.Chat(self.path)
        self.addCleanup(chat.close)
        gate, says = self.holding("s1", 11)
        self.assertEqual("go 1", says())
        gate.stdin.close()
        self.assertEqual(1, gate.wait(10))
        self.assertEqual(["build-1"], [r[0] for r in chat.running("win")])
        gate, says = self.holding("s1", 11, runs=40)
        self.assertEqual("go 1", says())
        gate.kill()
        chat.db.execute("DELETE FROM locks")  # it was away for so long that another program took the place
        other, says_other = self.holding("s2", 12)
        self.assertEqual("go 1", says_other())
        gate, says = self.holding("s1", 11, runs=300)
        self.assertEqual("go 2", says())
        self.assertGreaterEqual(time.time() - chat.running("win")[0][3], 300)
        third, says_third = self.holding("s1", 13)
        self.assertEqual("says waits, win-dev builds, win-sign builds there", says_third().split(";")[0])
        self.tell(third, "leave")
        self.assertEqual("bye", says_third())
        self.assertEqual([], chat.line("win"))
        # The connection takes its time: what the client says meanwhile arrives together with its request
        given = json.dumps({"job": 14, "kind": "build", "about": None, "runs": 7, "folder": "", "command": "make"})
        gate = self.gate("s1", "hold", given, also="alive\ndone 0 7\n")
        self.assertEqual([b"\x1ego 3\n", b"\x1ebye\n"], [gate.stdout.readline(), gate.stdout.readline()])
        self.assertEqual([(7,)], chat.db.execute("SELECT seconds FROM runs WHERE command='make'").fetchall())

    def test_the_host_sets_how_much_runs_elsewhere(self):
        self.name("ann", "bob")
        self.run_as("id-ann", "host", "ann")
        self.gate_answer("s1", "name", "dev")
        self.gate_answer("s2", "name", "sign")
        self.assertEqual(2, self.run_as("id-bob", "capacity", "win", "2").returncode)
        self.assertEqual(2, self.gate_answer("s1", "capacity", "win", "2")[0])
        self.assertEqual(2, self.run_as("id-ann", "capacity", "mac", "2").returncode)
        self.assertEqual(0, self.run_as("id-ann", "capacity", "windows", "2").returncode)
        self.assertEqual("win  2 at a time\n", self.gate_answer("s1", "capacity")[1])
        self.assertEqual("go 1", self.holding("s1", 11)[1]())
        self.assertIn("win-dev builds in this folder", self.holding("s2", 12)[1]())
        self.assertIn("win-dev builds there", self.holding("s2", 13, "journey", folder="c:/y")[1]())  # never beside a build
        self.assertEqual("go 2", self.holding("s2", 14, folder="c:/z")[1]())  # the ones before cannot start anyway
        self.assertIn("win:build", self.run_as("id-ann", "next", "--on", "win", "-k", "build", "win-sign", "a check").stdout)

    def test_the_line_of_another_machine_can_pause(self):
        self.name("ann", "bob")
        self.run_as("id-ann", "host", "ann")
        self.gate_answer("s1", "name", "dev")
        self.run_as("id-ann", "capacity", "win", "2")
        runs, says = self.holding("s1", 11)
        self.assertEqual("go 1", says())
        self.assertEqual(2, self.run_as("id-bob", "capacity", "win", "0").returncode)
        self.assertEqual((0, "On win nothing new starts, until: schat capacity win 2\n"), self.gate_answer("s1", "capacity", "win", "0"))
        waits, says_waiting = self.holding("s1", 12, folder="c:/y")
        self.assertEqual("says waits, paused", says_waiting())
        line = self.run_as("id-ann", "line", "--on", "win").stdout
        self.assertRegex(line, r"\Apaused, nothing new starts\nruns .*\nwaits .*starts in about \?: paused")
        self.assertIn("ON WIN  paused", self.run_as("id-ann", "board").stdout)
        self.assertEqual("win  2 at a time, paused\n", self.run_as("id-ann", "capacity").stdout)
        self.tell(runs, "done 0 5")
        self.assertEqual("bye", says())
        self.assertIn("back to 2", self.gate_answer("s1", "capacity", "win", "3")[1])
        self.assertEqual(0, self.gate_answer("s1", "capacity", "win", "2")[0])
        self.assertEqual("go 1", says_waiting())

    def test_a_program_elsewhere_says_what_it_is(self):
        self.assertIn("Name this session first", self.gate_answer("s1", "hold", "{}")[1])
        self.gate_answer("s1", "name", "dev")
        for bad in ("{}", "x", '{"job": 0, "kind": "build", "about": null, "runs": null, "folder": "", "command": ""}',
                    '{"job": 1, "kind": "emulator", "about": null, "runs": null, "folder": "", "command": ""}'):
            self.assertIn("another form", self.gate_answer("s1", "hold", bad)[1])

    def test_a_task_for_another_machine(self):
        self.name("ann", "bob")
        self.run_as("id-ann", "host", "ann")
        self.gate_answer("s1", "name", "dev")
        self.assertIn("ON WIN  nothing to do", self.run_as("id-ann", "board").stdout)
        self.assertEqual("Task 1 is open.\n", self.run_as("id-bob", "task", "add", "--read-only", "--on", "windows", "try it there").stdout)
        self.assertIn("@win-dev Task 1 is open: try it there  [on win, read-only]", self.gate_answer("s1", "history")[1])
        for person in ("id-ann", "id-bob"):
            self.assertIn("is for a session on win", self.run_as(person, "task", "claim", "1").stderr)
        self.assertIn("is for a session on win", self.run_as("id-ann", "task", "assign", "bob", "1").stderr)
        board = self.run_as("id-ann", "board").stdout
        self.assertIn("BACKLOG  0", board)
        self.assertIn("ON WIN\n  1  try it there  [backlog]", board)
        self.assertIn("is approved", self.gate_answer("s1", "task", "claim", "1")[1])
        self.assertEqual("go 1", self.holding("s1", 11)[1]())
        self.assertIn("  1  win-dev: try it there  [test]", self.run_as("id-ann", "board").stdout)
        self.assertEqual(0, self.gate_answer("s1", "task", "done", "1", "fine")[0])

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_the_client_runs_a_program_on_its_own_machine(self):
        self.gate_answer("s1", "name", "dev")
        settings, breaks = os.path.join(self.folder.name, "remote.json"), os.path.join(self.folder.name, "gate.pid")
        with open(settings, "w") as file:  # the shell's id is that of the gate, so that the program can break the connection
            json.dump({"pause": 1, "ssh": ["/bin/sh", "-c", 'echo $$ > "$0"; exec "$1" gate win', breaks, str(HERE / "schat")]}, file)
        env = dict(self.env, SCHAT_REMOTE=settings, CLAUDE_CODE_HOST_SESSION_ID="s1")

        def client(*arguments):
            return subprocess.run(["node", str(HERE / "schat-remote.mjs"), "run", *arguments], capture_output=True, text=True, timeout=60, env=env, stdin=subprocess.DEVNULL)
        answer = client("journey", "--", "/bin/sh", "-c", "echo port $DEVFLOW_AGENT_PORT; exit 7")
        self.assertRegex(answer.stdout, r"\Aport 94\d\d\n\Z")
        self.assertEqual(7, answer.returncode)
        answer = client("build", "--", "/bin/sh", "-c", 'kill $(cat "$0"); sleep 4; echo goes on; "$1" "$2" run build -- echo a part; exit 5', breaks, shutil.which("node"), str(HERE / "schat-remote.mjs"))
        self.assertEqual((5, "goes on\na part\n"), (answer.returncode, answer.stdout), answer.stderr)
        self.assertEqual(1, answer.stderr.count("no connection to the board, the program goes on"), answer.stderr)
        chat = schat.Chat(self.path)
        self.addCleanup(chat.close)
        self.assertEqual([("win:journey", 7), ("win:build", 5)], chat.db.execute("SELECT kind,code FROM runs ORDER BY at").fetchall())
        self.assertEqual(([], []), (chat.running("win"), chat.line("win")))
        self.assertEqual(2, client("emulator", "--", "echo").returncode)
        # Ctrl+C that the program does not take: it is ended all the same
        stubborn = subprocess.Popen(["node", str(HERE / "schat-remote.mjs"), "run", "build", "--", "/bin/sh", "-c", "trap '' INT; pwd; exec sleep 30"], cwd=self.folder.name,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=env, stdin=subprocess.DEVNULL)
        self.addCleanup(stubborn.stdout.close)
        self.assertEqual(os.path.realpath(self.folder.name), stubborn.stdout.readline().strip())
        stubborn.send_signal(2)
        self.assertEqual(128 + 15, stubborn.wait(15))
        self.assertEqual([], chat.running("win"))
        # Ctrl+C goes to all programs of the terminal, but not to the connection; the second one ends the program at once
        with open(settings, "w") as file:
            json.dump({"pause": 20, "ssh": [str(HERE / "schat"), "gate", "win"]}, file)
        stubborn = subprocess.Popen(["node", str(HERE / "schat-remote.mjs"), "run", "build", "--", "/bin/sh", "-c", "trap '' INT; echo runs; exec sleep 30"],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env, stdin=subprocess.DEVNULL, start_new_session=True)
        self.assertEqual("runs\n", stubborn.stdout.readline())
        os.killpg(stubborn.pid, 2)
        time.sleep(1)
        self.assertIsNone(stubborn.poll())
        os.killpg(stubborn.pid, 2)
        _, errors = stubborn.communicate(timeout=8)
        self.assertEqual((128 + 15, []), (stubborn.returncode, chat.running("win")))
        self.assertNotIn("no connection", errors)
        # the program ends while there is no connection: the board hears of it at once, not after the pause
        with open(settings, "w") as file:
            json.dump({"pause": 20, "ssh": ["/bin/sh", "-c", 'echo $$ > "$0"; exec "$1" gate win', breaks, str(HERE / "schat")]}, file)
        began = time.monotonic()
        self.assertEqual(6, client("build", "--", "/bin/sh", "-c", 'kill $(cat "$0"); sleep 2; exit 6', breaks).returncode)
        self.assertLess(time.monotonic() - began, 12)
        self.assertEqual(127, client("build", "--", "/no/such/program").returncode)

    def test_names(self):
        self.name("ann")
        self.assertIn("Another session", self.run_as("x", "name", "ANN").stderr)
        self.assertEqual(2, self.run_as("x", "name", "user").returncode)
        self.assertIn("Name this session first", self.run_as("x", "send", "hello").stderr)
        self.assertIn("Who is this?", self.run_as(None, "send", "hello").stderr)
        self.assertEqual(2, self.run_as(None, "--as", "web", "name", "me").returncode)
        self.assertEqual(0, self.run_as(None, "--as", "codex-1", "name", "codex").returncode)
        self.assertIn("always itself", self.run_as("id-bob", "--as", "id-ann", "send", "hello").stderr)

    def test_wait_wakes_for_a_mention_and_shows_what_came_before(self):
        self.name("ann", "bob")
        env = dict(self.env, CLAUDE_CODE_HOST_SESSION_ID="id-bob")
        waiting = subprocess.Popen([str(HERE / "schat"), "wait", "-m", "-t", "20", "--collect", "0"], env=env, stdout=subprocess.PIPE, text=True)
        self.run_as("id-ann", "send", "mail me at x@bob.example, @bobby")
        time.sleep(2.5)
        self.assertIsNone(waiting.poll())
        self.run_as("id-ann", "send", "done, @bob.")
        output, _ = waiting.communicate(timeout=10)
        self.assertEqual(0, waiting.returncode)
        self.assertIn("@bobby", output)
        self.assertIn("done", output)
        self.assertEqual(3, self.run_as("id-bob", "wait", "-t", "0").returncode)

    def test_writers_at_the_same_time_lose_nothing(self):
        self.name(*["w%d" % i for i in range(8)])
        threads = [threading.Thread(target=self.run_as, args=("id-w%d" % i, "send", "from %d" % i)) for i in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertIn("8 messages", self.run_as(None, "rooms").stdout)

    def test_one_of_many_sessions_gets_the_task(self):
        names = ["w%d" % i for i in range(8)]
        self.name("ann", *names)
        def task(person, *arguments):
            return self.run_as("id-" + person, "task", *arguments)
        self.assertEqual("Task 1 is open.\n", task("ann", "add", "fix the crash").stdout)
        self.assertIn("no host", task("w0", "claim", "1").stderr)
        self.assertEqual(0, self.run_as("id-ann", "host", "ann").returncode)
        self.assertIn("The host is 'ann'", self.run_as("id-w0", "host", "w0").stderr)
        results = {}
        threads = [threading.Thread(target=lambda n=n: results.update({n: task(n, "claim", "1")})) for n in names]
        [t.start() for t in threads]
        [t.join() for t in threads]
        winners = [n for n in names if results[n].returncode == 0]
        self.assertEqual(1, len(winners))
        winner, loser = winners[0], next(n for n in names if n not in winners)
        self.assertIn("do not start yet", results[winner].stdout)
        self.assertIn("claimed by " + winner, results[loser].stderr)

        # Only the host approves, and only then the task can be finished
        self.assertIn("%s: @ann I claim task 1: fix the crash" % winner, self.run_as("id-ann", "wait", "-m", "-t", "5").stdout)
        self.assertIn("not approved", task(winner, "done", "1").stderr)
        self.assertEqual(2, task(winner, "approve", "1").returncode)
        self.assertEqual(0, task("ann", "approve", "1").returncode)
        self.assertIn("@%s go ahead with task 1" % winner, self.run_as("id-" + winner, "wait", "-m", "-t", "5").stdout)
        self.assertEqual(2, task(loser, "done", "1").returncode)
        self.assertEqual(2, task(loser, "drop", "1").returncode)
        self.assertEqual(0, task(winner, "drop", "1", "no", "device").returncode)
        self.assertIn("I give back task 1: fix the crash\n    no device", self.run_as("id-ann", "read").stdout)

        self.assertIn("claim it first", task(loser, "done", "1").stderr)
        task(loser, "claim", "1")
        self.assertEqual(0, task("ann", "reject", "1", "later").returncode)
        self.assertIn("1  open  #general", self.run_as(None, "task", "list").stdout)
        self.assertEqual(2, task("ann", "approve", "1").returncode)
        task(loser, "claim", "1")
        task("ann", "approve", "1")
        self.assertEqual(0, task(loser, "done", "1").returncode)
        self.assertEqual("", self.run_as(None, "task", "list").stdout)
        self.assertIn("1  done (%s)" % loser, self.run_as(None, "task", "list", "--all").stdout)
        self.assertEqual(2, task("ann", "claim", "1").returncode)
        self.assertEqual(2, task("ann", "claim", "9").returncode)

        # The host needs nobody's approval, and can hand the role on
        task("w0", "add", "second")
        self.assertEqual("Task 2 is approved.\n", task("ann", "claim", "2").stdout)
        self.assertEqual(0, self.run_as("id-ann", "host", "w0").returncode)
        self.assertEqual("w0\n", self.run_as(None, "host").stdout)

    def test_ordinary_mentions_wake_together_and_urgent_ones_at_once(self):
        self.name("ann", "bob")
        env = dict(self.env, CLAUDE_CODE_HOST_SESSION_ID="id-bob")
        waiting = subprocess.Popen([str(HERE / "schat"), "wait", "-m", "-t", "20", "--collect", "15"], env=env, stdout=subprocess.PIPE, text=True)
        self.run_as("id-ann", "send", "@bob first")
        time.sleep(2.5)
        self.assertIsNone(waiting.poll())
        self.run_as("id-ann", "send", "-u", "@bob second")
        output, _ = waiting.communicate(timeout=8)
        self.assertIn("first", output)
        self.assertIn("second", output)
        self.run_as("id-ann", "send", "@bob third")
        self.assertIn("third", self.run_as("id-bob", "wait", "-m", "-t", "20", "--collect", "2").stdout)
        self.run_as("id-ann", "send", "@bob fourth")
        self.assertIn("fourth", self.run_as("id-bob", "wait", "-m", "-t", "0").stdout)

    def test_a_handover_goes_to_the_host_and_can_come_back(self):
        self.name("ann", "bob")
        self.run_as("id-ann", "host", "ann")
        def task(person, *arguments, **options):
            return self.run_as("id-" + person, "task", *arguments, **options)
        task("bob", "add", "fix it")
        self.assertEqual(2, task("bob", "handover", "1", "x").returncode)
        task("bob", "claim", "1")
        task("ann", "approve", "1")
        self.assertIn("needs a handover", task("bob", "handover", "1").stderr)
        self.assertEqual(0, task("bob", "handover", "1", "-", input="Repo: a\nTests: 3 of 3").returncode)
        self.assertIn("1  handed over (bob)", self.run_as(None, "task", "list").stdout)
        self.assertIn("@ann task 1 is handed over: fix it", self.run_as("id-ann", "wait", "-m", "-t", "0").stdout)
        self.assertIn("Repo: a\nTests: 3 of 3", self.run_as(None, "task", "show", "1").stdout)
        self.assertIn("the host finishes it", task("bob", "done", "1").stderr)
        self.assertEqual(2, task("bob", "return", "1").returncode)
        self.assertEqual(0, task("ann", "return", "1", "test", "Linux").returncode)
        self.assertIn("@bob task 1 needs more work: fix it\n    test Linux", self.run_as("id-bob", "wait", "-m", "-t", "5").stdout)
        task("bob", "handover", "1", "again")
        self.assertEqual(0, task("ann", "done", "1", "abc123").returncode)
        self.assertIn("@bob Task 1 is done: fix it\n    abc123", self.run_as("id-bob", "read").stdout)

    def test_only_harmless_and_assigned_tasks_start_without_the_host(self):
        self.name("ann", "bob")
        self.run_as("id-ann", "host", "ann")
        states = {}
        for i, marks in enumerate(([], ["--read-only"], ["--from-user"], ["--from-user", "--shared"], ["--read-only", "--shared"]), 1):
            self.run_as("id-ann", "task", "add", *marks, "task")
            states[i] = "is approved" in self.run_as("id-bob", "task", "claim", str(i)).stdout
        self.assertEqual({1: False, 2: True, 3: True, 4: False, 5: False}, states)
        self.assertIn("[from the user, shared repository]", self.run_as(None, "task", "list").stdout)

    def test_a_push_needs_no_approval_of_the_host(self):
        self.name("ann", "bob")
        self.run_as("id-ann", "host", "ann")
        self.run_as("id-bob", "task", "add", "--push", "Push repo master")
        self.assertIn("[push or publish]", self.run_as(None, "task", "list").stdout)
        self.assertIn("is approved", self.run_as("id-bob", "task", "claim", "1").stdout)
        self.assertEqual(0, self.run_as("id-bob", "task", "done", "1").returncode)

    def repository(self, name):
        folder = os.path.join(self.folder.name, name)
        for command in (["init", "-q", "-b", "master", folder], ["-C", folder, "config", "user.name", "t"], ["-C", folder, "config", "user.email", "t@example.com"]):
            subprocess.run(["git", *command], check=True)
        return folder

    def commit_as(self, person, folder, *arguments):
        env = dict(self.env, CLAUDE_CODE_HOST_SESSION_ID=person) if person else self.env
        return subprocess.run(["git", "-C", folder, *(arguments or ("commit", "-q", "--allow-empty", "-m", "x"))], env=env, capture_output=True, text=True)

    def test_only_the_holder_of_the_card_commits_and_pushes(self):
        self.name("ann", "bob")
        folder, server = self.repository("Repo"), os.path.join(self.folder.name, "server.git")
        subprocess.run(["git", "init", "-q", "--bare", server], check=True)
        self.commit_as(None, folder, "remote", "add", "origin", server)
        self.assertEqual(0, self.commit_as("id-ann", folder).returncode)  # no card yet
        self.assertEqual(0, self.run_as("id-ann", "card", "add", folder).returncode)
        refused = self.commit_as("id-ann", folder)
        self.assertNotEqual(0, refused.returncode)
        self.assertIn("schat card take Repo", refused.stderr)
        self.assertEqual(0, self.run_as("id-ann", "card", "take", "repo", "-m", "5", "one", "commit").returncode)
        self.assertEqual(0, self.commit_as("id-ann", folder).returncode)
        self.assertIn("ann has it", self.commit_as("id-bob", folder).stderr)
        push = ("push", "-q", "-u", "origin", "master")
        self.assertNotEqual(0, self.commit_as("id-bob", folder, *push).returncode)
        self.assertEqual(0, self.commit_as("id-ann", folder, *push).returncode)
        self.assertEqual(0, self.commit_as("id-ann", folder).returncode)
        self.assertRegex(self.run_as("id-bob", "card").stdout, r"Repo +ann until \S+  one commit \| 1 not pushed")
        self.assertEqual(2, self.run_as("id-bob", "card", "give", "Repo").returncode)
        self.assertEqual(0, self.run_as("id-ann", "card", "give", folder).returncode)
        self.assertNotEqual(0, self.commit_as("id-ann", folder).returncode)
        self.assertEqual(0, self.commit_as(None, folder).returncode)  # a person
        hook = Path(folder, ".git/hooks/pre-commit")
        hook.write_text(hook.read_text().replace(str(HERE), "/gone"))
        self.assertEqual(0, self.commit_as(None, folder).returncode)  # also without the board
        self.assertNotEqual(0, self.commit_as("id-ann", folder).returncode)
        self.assertEqual(0, self.run_as("id-ann", "card", "add", folder).returncode)  # puts the hook right again
        copy = os.path.join(self.folder.name, "copy", "Repo")
        shutil.copytree(folder, copy)
        self.assertEqual(0, self.commit_as("id-bob", copy).returncode)

    def test_the_older_names_of_a_repository_lock_are_its_card(self):
        self.name("ann", "bob", "cy")
        folder = self.repository("Repo")
        self.run_as("id-ann", "card", "add", folder)
        self.assertEqual(0, self.run_as("id-ann", "lock", "repo-master").returncode)
        self.assertEqual(0, self.commit_as("id-ann", folder).returncode)
        self.assertEqual(4, self.run_as("id-bob", "card", "take", "Repo").returncode)
        self.assertEqual(4, self.run_as("id-bob", "lock", "repo-index").returncode)
        self.assertEqual(0, self.run_as("id-bob", "lock", "other-index").returncode)
        self.assertEqual(0, self.run_as("id-ann", "lock", "repo-index").returncode)  # as snap land does
        self.assertEqual(0, self.run_as("id-ann", "unlock", "repo-index").returncode)
        self.assertEqual(4, self.run_as("id-bob", "card", "take", "Repo").returncode)
        chat = schat.Chat(self.path)
        chat.lock("id-bob", "bob", "repo-main", 5, wait=True)
        self.assertEqual(0, self.run_as("id-ann", "card", "give", "Repo").returncode)
        self.assertEqual("bob", chat.lock("id-cy", "cy", "repo-card", 5)[0])  # first come, first served, under any name
        self.assertIsNone(chat.lock("id-bob", "bob", "repo-card", 5))
        chat.close()

    def test_a_card_replaces_no_hook_of_somebody_else(self):
        self.name("ann")
        folder = self.repository("Repo")
        hook = Path(folder, ".git/hooks/pre-push")
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\n")
        self.assertIn("another", self.run_as("id-ann", "card", "add", folder).stderr)
        self.assertEqual("#!/bin/sh\n", hook.read_text())
        self.assertFalse(Path(folder, ".git/hooks/pre-commit").exists())
        self.assertEqual("", self.run_as("id-ann", "card").stdout)

    def test_a_task_waits_for_the_tasks_before_it(self):
        self.name("ann")
        self.run_as("id-ann", "host", "ann")
        def task(*arguments):
            return self.run_as("id-ann", "task", *arguments)
        self.assertIn("no task 7", task("add", "--after", "7", "x").stderr)
        task("add", "one")
        task("add", "two")
        task("add", "--after", "1", "--after", "2", "three")
        self.assertIn("comes after task 1, 2", task("claim", "3").stderr)
        self.name("bob")
        task("claim", "1"), task("done", "1")
        self.assertIn("comes after task 2", task("claim", "3").stderr)
        self.assertNotIn("Can start now", self.run_as("id-bob", "read").stdout)
        task("claim", "2"), task("done", "2")
        self.assertIn("Can start now: task 3", self.run_as("id-bob", "read").stdout)
        self.assertEqual(0, task("claim", "3").returncode)

    def test_one_session_holds_a_lock_until_it_ends_or_runs_out(self):
        names = ["w%d" % i for i in range(6)]
        self.name(*names)
        results = {}
        threads = [threading.Thread(target=lambda n=n: results.update({n: self.run_as("id-" + n, "lock", "Repo", "review").returncode})) for n in names]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual([0, 4, 4, 4, 4, 4], sorted(results.values()))
        winner = next(n for n in names if results[n] == 0)
        loser = next(n for n in names if results[n] == 4)
        self.assertIn("repo  %s, 0 min, until" % winner, self.run_as(None, "locks").stdout)
        self.assertIn("locked by '%s'" % winner, self.run_as("id-" + loser, "unlock", "repo").stderr)
        self.assertEqual(0, self.run_as("id-" + winner, "lock", "repo", "-m", "0.03").returncode)
        self.assertEqual(0, self.run_as("id-" + loser, "lock", "repo", "-w", "10").returncode)
        self.assertEqual(2, self.run_as("id-" + winner, "unlock", "repo").returncode)
        self.assertEqual(0, self.run_as("id-" + loser, "unlock", "repo").returncode)
        self.assertEqual("", self.run_as(None, "locks").stdout)
        self.assertEqual(0, self.run_as("id-" + loser, "lock", "repo", "-m", "10", "why it is", "taken").returncode)
        self.assertIn("why it is taken", self.run_as(None, "locks").stdout)
        self.assertIn("unrecognized arguments: --nonsense", self.run_as("id-" + loser, "lock", "repo", "--nonsense").stderr)
        self.assertEqual(2, self.run_as("id-" + loser, "lock", "repo", "-m", "900").returncode)

    def test_a_lock_goes_to_the_one_that_waits_longest(self):
        self.name("ann", "bob", "eve")
        self.run_as("id-ann", "lock", "repo")
        self.assertEqual(4, self.run_as("id-bob", "lock", "repo", "-w", "0.1").returncode)
        self.assertEqual(4, self.run_as("id-eve", "lock", "repo", "-w", "0.1").returncode)
        self.assertIn("Waiting for it: bob, eve", self.run_as("id-ann", "lock", "repo").stdout)
        self.assertIn("(waiting: bob, eve)", self.run_as(None, "locks").stdout)
        self.run_as("id-ann", "unlock", "repo")
        for early in ("ann", "eve"):
            self.assertIn("free, but 'bob' is next", self.run_as("id-" + early, "lock", "repo").stderr)
        self.assertEqual(0, self.run_as("id-bob", "lock", "repo").returncode)
        self.run_as("id-bob", "unlock", "repo")
        db = sqlite3.connect(self.path)
        db.execute("UPDATE waiting SET seen=seen-100")  # eve has gone
        db.commit()
        db.close()
        self.assertEqual(0, self.run_as("id-ann", "lock", "repo").returncode)

    def snap(self, *arguments):
        env = dict(self.env, CLAUDE_CODE_HOST_SESSION_ID="id-ann", SNAP_COMMIT=str(Path(self.folder.name, "commit.sh")))
        return subprocess.run([str(HERE / "snap"), *map(str, arguments)], env=env, capture_output=True, text=True, timeout=30)

    @unittest.skipUnless(sys.platform == "darwin", "needs APFS clones")
    def test_a_copy_is_tested_and_its_tree_committed_in_the_checkout(self):
        self.name("ann")
        root = Path(self.folder.name).resolve()
        repo, copy = root / "Repo", root / "copy"
        def git(where, *a):
            return subprocess.run(["git", "-C", str(where), "-c", "user.name=t", "-c", "user.email=t@example.com", *a], check=True, capture_output=True, text=True).stdout
        repo.mkdir()
        git(repo, "init", "-q")
        for name in ("mine", "other", "fixed", "gone"):
            (repo / name).write_text("old\n")
        (repo / ".gitignore").write_text("out\n")
        git(repo, "add", "."); git(repo, "commit", "-qm", "one")
        (repo / "out").mkdir()
        (repo / "out" / "link").symlink_to(repo / "out")
        (repo / "mine").write_text("new\n"); (repo / "other").write_text("theirs\n"); (repo / "added").write_text("a\n"); (repo / "stranger").write_text("s\n")
        (root / "commit.sh").write_text("#!/bin/sh\n[ $(git -C $1 write-tree) = $2 ] && git -C $1 -c user.name=t -c user.email=t@example.com commit -qF $3\n")
        (root / "commit.sh").chmod(0o755)
        (root / "message").write_text("two\n")

        taken = self.snap("take", repo, copy, "--only", "mine", "added")
        self.assertEqual(0, taken.returncode, taken.stderr)
        self.assertEqual("A  added\nM  mine\n", git(copy, "status", "--short"))
        self.assertEqual("old\n", (copy / "other").read_text())
        self.assertFalse((copy / "stranger").exists())
        self.assertEqual(str(copy / "out"), os.readlink(copy / "out" / "link"))
        # The checkout is as it was
        self.assertEqual(" M mine\n M other\n?? added\n?? stranger\n", git(repo, "status", "--short"))
        self.assertEqual(2, self.snap("take", repo, copy).returncode)

        # A fix made in the copy after a review comes into the checkout too, a deletion as well
        (copy / "fixed").write_text("fixed\n")
        git(copy, "rm", "-q", "gone"); git(copy, "add", "fixed")
        landed = self.snap("land", copy, root / "message", root / "prompt")
        self.assertEqual(0, landed.returncode, landed.stderr)
        self.assertEqual("added\nfixed\ngone\nmine\n", git(repo, "show", "--format=", "--name-only", "HEAD"))
        self.assertEqual(" M other\n?? stranger\n", git(repo, "status", "--short"))
        self.assertEqual("", self.run_as(None, "locks").stdout)

        # The same copy again: the checkout has moved on, nothing is committed or left staged
        again = self.snap("land", copy, root / "message", root / "prompt")
        self.assertIn("another HEAD", again.stderr)
        self.assertEqual("", git(repo, "diff", "--cached", "--name-only"))

    def test_questions_for_the_user(self):
        self.name("ann", "bob", "eve")
        self.run_as("id-ann", "host", "ann")
        self.assertIn("only an answer there counts", self.run_as("id-bob", "ask", "add", "Push x to master?").stdout)
        self.assertIn("@ann Question 1 waits for the user: Push x", self.run_as("id-ann", "wait", "-m", "-t", "0").stdout)
        self.assertIn("1  Push x to master?  (bob", self.run_as(None, "ask", "list").stdout)
        self.assertIn("belongs to 'bob'", self.run_as("id-eve", "ask", "close", "1", "yes").stderr)
        self.assertEqual(0, self.run_as("id-ann", "ask", "close", "1", "yes").returncode)
        self.assertEqual("", self.run_as(None, "ask", "list").stdout)
        self.assertIn("closed: yes", self.run_as(None, "ask", "list", "-a").stdout)
        self.assertEqual(2, self.run_as("id-bob", "ask", "close", "1", "no").returncode)

    def test_the_disk_watch_ends_when_space_is_low_or_falls_quickly(self):
        def watch(*free):
            values = iter(free)
            return schat.watch_disk(40, 15, 0, lambda: next(values) * schat.GB)
        self.assertIn("39 GB free, less than 40", watch(80, 70, 39))
        self.assertIn("64 GB free, 16 GB less", watch(75, 80, 70, 64))
        self.assertRegex(self.run_as(None, "disk").stdout, r"^\d+ of \d+ GB free\n$")

    def test_a_database_of_the_first_version_keeps_working(self):
        os.makedirs(os.path.dirname(self.path))
        db = sqlite3.connect(self.path)
        db.executescript("""
            CREATE TABLE people(id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE, seen REAL NOT NULL);
            CREATE TABLE messages(id INTEGER PRIMARY KEY AUTOINCREMENT, room TEXT NOT NULL, sender TEXT NOT NULL,
                name TEXT NOT NULL, text TEXT NOT NULL, at REAL NOT NULL);
            CREATE TABLE tasks(id INTEGER PRIMARY KEY AUTOINCREMENT, room TEXT NOT NULL, title TEXT NOT NULL, author TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT 'open', owner TEXT, owner_name TEXT, at REAL NOT NULL);
            CREATE TABLE host(one INTEGER PRIMARY KEY CHECK(one=1), person TEXT NOT NULL);
            INSERT INTO people VALUES('id-ann','ann',0),('id-bob','bob',0);
            INSERT INTO host VALUES(1,'id-ann');
            INSERT INTO messages(room,sender,name,text,at) VALUES('general','id-ann','ann','old note',0);
            INSERT INTO tasks(room,title,author,state,owner,owner_name,at) VALUES('general','old task','ann','approved','id-bob','bob',0);
        """)
        db.close()
        threads = [threading.Thread(target=self.run_as, args=(None, "task", "list")) for _ in range(6)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertIn("old note", self.run_as("id-bob", "read").stdout)
        self.assertEqual(0, self.run_as("id-bob", "task", "done", "1").returncode)

    def test_a_refused_task_leaves_no_trace(self):
        self.name("ann")
        self.assertEqual(2, self.run_as("id-ann", "task", "add", "-r", "bad room", "x").returncode)
        self.assertEqual("", self.run_as(None, "task", "list").stdout)

    def test_a_backlog_comes_in_parts_and_nothing_is_lost(self):
        self.name("ann", "bob")
        db = sqlite3.connect(self.path)
        db.executemany("INSERT INTO messages(room,sender,name,text,at) VALUES('general','id-ann','ann',?,0)", [("note %03d" % i,) for i in range(120)])
        db.commit()
        db.close()
        parts = [self.run_as("id-bob", "read").stdout for _ in range(4)]
        self.assertIn("70 more unread", parts[0])
        self.assertEqual(["note %03d" % i for i in range(120)], [w for w in re.findall(r"note \d+", "".join(parts))])
        self.assertIn("No new messages", parts[3])

    def test_control_characters_and_long_messages(self):
        self.name("ann", "bob")
        self.run_as("id-ann", "send", "a\x1b[2Jb")
        self.assertIn("ann: a[2Jb", self.run_as("id-bob", "read").stdout)
        self.assertEqual(2, self.run_as("id-ann", "send", "-", input="x" * 20001).returncode)
        self.assertEqual(0o600, os.stat(self.path).st_mode & 0o777)

    def test_the_web_page_posts_as_the_user_and_refuses_other_sites(self):
        self.name("bob")
        os.environ["SCHAT_DB"] = self.path
        server = schat.serve(0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_address[1]

        def ask(method, path, body=None, host=None, **headers):
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            connection.request(method, path, body, {"Host": host or "localhost:%d" % port, **{k.replace("_", "-"): v for k, v in headers.items()}})
            answer = connection.getresponse()
            data = answer.read()
            connection.close()
            return answer.status, data
        try:
            body = json.dumps({"room": "general", "text": "大家好"})
            self.assertEqual(403, ask("POST", "/api/messages", body)[0])
            self.assertEqual(403, ask("POST", "/api/messages", body, host="evil.example", X_Schat="1")[0])
            self.assertEqual(403, ask("GET", "/api/messages", host="evil.example")[0])
            self.assertEqual(400, ask("POST", "/api/messages", "[]", X_Schat="1")[0])
            self.assertEqual(200, ask("POST", "/api/messages", body, X_Schat="1")[0])
            self.assertEqual("大家好", json.loads(ask("GET", "/api/messages?after=0")[1])["messages"][0]["text"])
            self.assertEqual(403, ask("POST", "/api/tasks", "{}")[0])
            self.assertEqual(200, ask("POST", "/api/tasks", json.dumps({"room": "general", "text": "写文档"}), X_Schat="1")[0])
            self.run_as("id-bob", "host", "bob")
            self.name("eve")
            self.assertEqual(0, self.run_as("id-eve", "task", "claim", "1").returncode)
            # The page shows the claim, but cannot approve it
            self.assertEqual(400, ask("POST", "/api/tasks", json.dumps({"action": "approve", "id": 1}), X_Schat="1")[0])
            data = json.loads(ask("GET", "/api/messages")[1])
            self.assertEqual(("claimed", "eve", "bob"), (data["tasks"][0]["state"], data["tasks"][0]["owner"], data["host"]))
            self.run_as("id-eve", "ask", "add", "Publish?")
            self.run_as("id-eve", "lock", "repo")
            data = json.loads(ask("GET", "/api/messages")[1])
            self.assertEqual(("Publish?", "eve", "repo"), (data["asks"][0]["text"], data["locks"][0]["holder"], data["locks"][0]["name"]))
            self.assertGreater(data["disk"]["total"], data["disk"]["free"])
            self.assertIn(b"<title>Session chat", ask("GET", "/")[1])
            self.assertIn("user (web page): 大家好", self.run_as("id-bob", "wait", "-m", "-t", "5").stdout)
        finally:
            server.shutdown()
            server.server_close()
            del os.environ["SCHAT_DB"]

    def test_the_host_assigns_tasks_in_an_order(self):
        self.name("ann", "bob", "cy")
        self.run_as("id-ann", "host", "ann")
        for title in ("one", "two", "three", "four"):
            self.run_as("id-cy", "task", "add", title)
        self.run_as("id-cy", "task", "add", "--push", "five")
        self.run_as("id-cy", "task", "add", "--after", "1", "six")
        self.assertIn("by the host", self.run_as("id-cy", "task", "assign", "bob", "1").stderr)
        self.assertIn("No session", self.run_as("id-ann", "task", "assign", "dan", "1").stderr)
        # All or nothing
        self.assertEqual(2, self.run_as("id-ann", "task", "assign", "bob", "2", "99").returncode)
        self.assertEqual("", self.run_as("id-bob", "task", "next").stdout)
        self.assertEqual(0, self.run_as("id-ann", "task", "assign", "bob", "6", "3", "1", "-n", "3 first").returncode)
        self.assertIn("@bob yours, approved, in this order:\n    6  six\n    3  three\n    1  one\n    3 first", self.run_as("id-bob", "read").stdout)
        self.assertEqual("6  six  [after 1]\n3  three\n1  one\n", self.run_as("id-bob", "task", "next").stdout)
        self.assertIn("Next for you: task 1: one", self.run_as("id-bob", "task", "done", "3", "ok").stdout)
        done = self.run_as("id-bob", "task", "done", "1").stdout
        self.assertIn("Next for you: task 6: six", done)
        # Given to another session, which the first one hears
        self.run_as("id-ann", "task", "assign", "cy", "6")
        self.assertIn("@bob task 6 is not yours any more, cy has it: six", self.run_as("id-bob", "read").stdout)
        self.assertEqual("", self.run_as("id-bob", "task", "next").stdout)

    def test_an_assigned_task_starts_when_another_sessions_task_is_done(self):
        self.name("ann", "bob", "cy")
        self.run_as("id-ann", "host", "ann")
        self.run_as("id-ann", "task", "add", "one")
        self.run_as("id-ann", "task", "add", "--after", "1", "two")
        self.run_as("id-ann", "task", "assign", "bob", "1")
        self.run_as("id-ann", "task", "assign", "cy", "2")
        self.run_as("id-cy", "read")
        self.run_as("id-bob", "task", "done", "1")
        self.assertIn("@cy Task 2 can start now.", self.run_as("id-cy", "read").stdout)

    def record(self, *entries, name="12345678-abcd"):
        folder = Path(self.folder.name) / "projects" / "-x"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / (name + ".jsonl")).write_text("\n".join(e if isinstance(e, str) else json.dumps(e) for e in entries) + "\n")
        return schat.state_of(name, folder.parent)

    @staticmethod
    def entry(kind, content, stop=None, minutes=5, **more):
        at = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() - minutes * 60))
        return dict({"type": kind, "timestamp": at, "message": {"content": content, "stop_reason": stop}}, **more)

    def test_the_state_of_a_session(self):
        def tool(command, **given):
            return self.entry("assistant", [{"type": "tool_use", "name": "Bash", "input": dict(command=command, **given)}], "tool_use")
        text = [{"type": "text", "text": "Done"}]
        self.assertEqual(("idle", "idle since 5 min"), self.record(self.entry("assistant", text, "end_turn"), {"type": "system"}, "{broken")[::2])
        self.assertEqual("works", self.record(self.entry("assistant", text, "end_turn"), self.entry("user", "Go on"))[0])
        self.assertEqual("works", self.record(self.entry("assistant", text, "tool_use"))[0])
        self.assertEqual(("command", "in a command since 5 min: Build it"), self.record(tool("dotnet build", description="Build it"))[::2])
        self.assertEqual("waits", self.record(tool("cd x; schat wait --mentions -t 400"))[0])
        self.assertEqual(("locks", "Build it"), self.record(tool("schat lock ipad -w 300; build", description="Build it"))[::2])
        self.assertEqual("command", self.record(tool("schat wait --mentions", run_in_background=True))[0])
        self.assertEqual("command", self.record(tool("schat send 'I wait for you'"))[0])
        self.assertEqual("waits", self.record(tool("schat read\ntimeout 400 schat wait --mentions"))[0])
        self.assertEqual("command", self.record(tool("echo 'use `schat wait` or schat wait'"))[0])
        # A subagent's entries say nothing about the session
        self.assertEqual("idle", self.record(self.entry("assistant", text, "end_turn"), self.entry("user", "x", isSidechain=True))[0])
        self.assertEqual("unknown", self.record({"type": "assistant", "message": 3})[0])
        self.assertEqual("unknown", schat.state_of("", Path(self.folder.name))[0])
        self.assertEqual("unknown", schat.state_of("../../etc", Path(self.folder.name))[0])

    def test_the_host_hears_once_of_a_session_that_stands_still(self):
        self.name("ann", "bob", "cy", "dan")
        self.run_as("id-ann", "host", "ann")
        for title in ("one", "two"):
            self.run_as("id-ann", "task", "add", title)
        self.run_as("id-ann", "task", "assign", "bob", "1")
        self.run_as("id-ann", "task", "assign", "ann", "2")
        self.run_as("id-ann", "read")
        now, states = time.time(), {}
        chat = schat.Chat(self.path)
        real, schat.state_of = schat.state_of, lambda record: states.get(record, ("unknown", 0.0, ""))
        try:
            for n in ("ann", "bob", "cy", "dan"):
                chat.touch("id-" + n, "record-" + n)
                states["record-" + n] = ("idle", now - 5000, "idle")
            chat.db.execute("INSERT INTO waiting VALUES('build','id-bob:7','bob',?,?)", (now, now))
            self.assertEqual([], chat.stuck("id-ann"))  # its build waits in the background
            chat.db.execute("DELETE FROM waiting")
            self.assertEqual(1, chat.take_slot("id-bob:7", "bob", "build"))
            self.assertEqual([], chat.stuck("id-ann"))  # or runs
            chat.free_slot("id-bob:7")
            self.assertEqual(["bob: idle, next is task 1: one"], chat.stuck("id-ann"))  # the others have no task, or are the host
            self.assertEqual([], chat.stuck("id-ann"))
            states["record-bob"] = ("idle", now - 5, "idle")
            states["record-cy"] = ("waits", now - 200, "waits")
            states["record-dan"] = ("command", now - 9000, "builds")
            with self.assertRaises(schat.Stuck) as stuck:
                schat.wait(chat, "id-ann", "ann", None, True, 5)
            self.assertIn("cy: waits", stuck.exception.args[1])
            self.assertNotIn("dan", stuck.exception.args[1])
            self.assertEqual([], schat.wait(chat, "id-ann", "ann", None, True, 0.1))
            states["record-cy"] = ("waits", now - 190, "waits")  # it waits again
            self.assertEqual([], schat.wait(chat, "id-dan", "dan", None, True, 0.1))  # only the host is told
            self.assertEqual(["cy: waits"], chat.stuck("id-ann"))
            states["record-cy"] = ("locks", now - 210, "Build it")  # it has the lock and works
            self.assertEqual([], chat.stuck("id-ann"))
            self.assertIn("in a command since 3 min: Build it", [state[5] for state in chat.states()])
            self.assertEqual(0, self.run_as("id-ann", "lock", "ipad").returncode)
            chat.db.execute("INSERT INTO waiting VALUES('ipad','id-cy','cy',?,?)", (now, now))
            self.assertEqual(["cy: waits for a lock since 3 min, a direct message does not reach it"], chat.stuck("id-ann"))
        finally:
            schat.state_of = real
            chat.close()

    def test_programs_take_turns_for_the_slots(self):
        self.name("ann", "bob")
        chat = schat.Chat(self.path)
        try:
            self.assertEqual([1, 2, None], [chat.take_slot("id-ann:%d" % i, "ann", "build") for i in (1, 2, 3)])
            self.assertIsNone(chat.take_slot("id-ann:4", "ann", "journey"))  # two builds take the whole machine
            chat.free_slot("id-ann:4")
            self.assertIsNone(chat.take_slot("id-bob:5", "bob", "build"))
            chat.free_slot("id-ann:1")
            self.assertIsNone(chat.take_slot("id-bob:5", "bob", "build"))  # ann:3 came first
            self.assertEqual(1, chat.take_slot("id-ann:3", "ann", "build"))
            # A program that was killed gives its slot up after a while
            chat.db.execute("UPDATE locks SET until=? WHERE person='id-ann:2'", (time.time() - 1,))
            self.assertEqual(2, chat.take_slot("id-bob:5", "bob", "build"))
            self.assertIn("build-2  bob", self.run_as("id-ann", "locks").stdout)
        finally:
            chat.close()

    def test_one_folder_has_one_build_at_a_time(self):
        self.name("ann", "bob", "eve")
        chat = schat.Chat(self.path)
        try:
            self.assertEqual(1, chat.take_slot("id-ann:1", "ann", "build", folder="/one"))
            self.assertIsNone(chat.take_slot("id-bob:2", "bob", "build", folder="/one"))
            self.assertEqual("ann builds in this folder", chat.why_not("id-bob:2", "build"))
            self.assertEqual(2, chat.take_slot("id-eve:3", "eve", "build", folder="/two"))  # bob waits for the folder, not for the machine
            chat.free_slot("id-eve:3")
            self.assertEqual(2, chat.take_slot("id-eve:4", "eve", "build"))
            chat.free_slot("id-eve:4")
            chat.free_slot("id-ann:1")
            self.assertEqual(1, chat.take_slot("id-bob:2", "bob", "build", folder="/one"))
        finally:
            chat.close()
        checkout = Path(self.folder.name).resolve()
        (checkout / ".git").mkdir()
        (checkout / "src").mkdir()
        self.assertEqual(str(checkout), schat.folder_of(checkout / "src"))

    def test_a_build_and_a_journey_of_one_folder_wait_for_each_other(self):
        self.name("ann", "bob", "eve")
        chat = schat.Chat(self.path)
        try:
            self.assertEqual(1, chat.take_slot("id-ann:1", "ann", "journey", folder="/one"))
            self.assertEqual(2, chat.take_slot("id-ann:2", "ann", "journey", folder="/one"))
            self.assertIsNone(chat.take_slot("id-bob:3", "bob", "build", folder="/one"))
            self.assertEqual("ann tests what is in this folder", chat.why_not("id-bob:3", "build"))
            chat.free_slot("id-ann:1")
            self.assertEqual(1, chat.take_slot("id-ann:4", "ann", "journey", folder="/one"))  # the build waits, and keeps nobody out yet
            chat.free_slot("id-ann:4")
            chat.db.execute("UPDATE waiting SET since=since-601 WHERE person='id-bob:3'")
            self.assertIsNone(chat.take_slot("id-ann:5", "ann", "journey", folder="/one"))
            self.assertEqual(1, chat.take_slot("id-ann:6", "ann", "journey", folder="/two"))
            for person in ("id-ann:2", "id-ann:5", "id-ann:6"):
                chat.free_slot(person)
            self.assertEqual(1, chat.take_slot("id-bob:3", "bob", "build", folder="/one"))
            self.assertIsNone(chat.take_slot("id-ann:7", "ann", "journey", folder="/one"))
            self.assertEqual("bob builds in this folder", chat.why_not("id-ann:7", "journey"))
        finally:
            chat.close()

    def test_builds_wait_while_another_session_changes_code(self):
        self.name("ann", "bob")
        chat = schat.Chat(self.path)
        try:
            self.assertEqual([], chat.set_editing("id-ann", "ann", "/one", 10, "a new parameter"))
            self.assertIsNone(chat.take_slot("id-bob:1", "bob", "build", folder="/one"))
            self.assertEqual("ann changes code in this folder", chat.why_not("id-bob:1", "build"))
            self.assertEqual(1, chat.take_slot("id-ann:2", "ann", "build", folder="/one"))  # its own build shows whether it compiles
            chat.free_slot("id-ann:2")
            chat.set_editing("id-ann", "ann", "/one", 0, "")
            self.assertEqual(1, chat.take_slot("id-bob:1", "bob", "build", folder="/one"))
            self.assertEqual(["bob"], chat.set_editing("id-ann", "ann", "/one", 10, "again"))
        finally:
            chat.close()
        self.assertIn("at most", self.run_as("id-ann", "editing", "-m", "50", "all").stderr)
        self.assertIn("may start again", self.run_as("id-ann", "editing", "--done").stdout)
        self.assertNotIn("editing", self.run_as("id-ann", "locks").stdout)

    def test_two_that_change_code_do_not_wait_for_each_other(self):
        self.name("ann", "bob", "eve")
        chat = schat.Chat(self.path)
        try:
            chat.set_editing("id-ann", "ann", "/one", 10, "a file")
            chat.set_editing("id-bob", "bob", "/one", 10, "another file")
            self.assertIsNone(chat.take_slot("id-ann:1", "ann", "build", folder="/one"))
            self.assertEqual("bob changes code in this folder", chat.why_not("id-ann:1", "build"))
            chat.take_slot("id-bob:2", "bob", "build", folder="/one")  # bob's change is complete too: whoever is first builds
            self.assertEqual(1, chat.take_slot("id-ann:1", "ann", "build", folder="/one"))
            self.assertIsNone(chat.take_slot("id-bob:2", "bob", "build", folder="/one"))
            chat.free_slot("id-ann:1")
            self.assertEqual("ann changes code in this folder", chat.why_not("id-bob:2", "build"))  # it goes on with its change
            chat.take_slot("id-ann:3", "ann", "build", folder="/two")
            self.assertEqual("ann changes code in this folder", chat.why_not("id-bob:2", "build"))  # a build elsewhere says nothing
        finally:
            chat.close()

    def checkout(self):
        """Core; A uses Core; B uses Core through a file it imports; C stands alone and compiles a file of A. 'dotnet build' only writes down what it gets."""
        folder = os.path.realpath(os.path.join(self.folder.name, "code"))
        files = {"core/Core.csproj": "<Project/>", "a/A.csproj": '<Project><ProjectReference Include="..\\core\\Core.csproj" /></Project>',
                 "b/B.csproj": '<Project><Import Project="$(MSBuildThisFileDirectory)..\\b.props" /><!-- not A.csproj --></Project>', "b.props": '<Project><X Include="$(Root)core/Core.csproj" /></Project>',
                 "c/C.csproj": '<Project><Compile Include="../a/Shared.cs" /></Project>', "a/Shared.cs": "", "a/Own.cs": "", "Directory.Build.props": "<Project/>",
                 "build.sh": 'echo "== $RULE" >> built.txt; case "$1" in *.slnx) cat "$1" >> built.txt;; *) echo "$1" >> built.txt;; esac\n[ ! -f broken ] || { echo "x.cs(1,2): error CS1: bad [$PWD/a/A.csproj]"; cat broken; exit 1; }\n'}
        for file, text in files.items():
            os.makedirs(os.path.dirname(os.path.join(folder, file)), exist_ok=True)
            Path(folder, file).write_text(text)
        subprocess.run("git init -q . && git add .", shell=True, cwd=folder, check=True)
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        Path(self.path).with_name("builds.json").write_text(json.dumps({folder: {"build": ["sh", "build.sh", "{project}"], "environment": {"RULE": "yes"}}}))
        return folder

    def program(self, who, *words, folder=None):
        return subprocess.Popen([str(HERE / "schat"), *words, "--", "sh", "-c", "echo up; read x"], env=dict(self.env, CLAUDE_CODE_HOST_SESSION_ID="id-" + who), cwd=folder,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def test_everybody_says_what_it_does_and_only_conflicts_wait(self):
        self.env.pop("SCHAT_LIMITS", None)
        self.name("ann", "bob", "cy", "dan", "eve")
        one, two = self.checkout(), self.folder.name
        bob, cy, dan = self.program("bob", "run", "build", folder=one), self.program("cy", "run", "build", folder=two), self.program("dan", "run", "--apart", "--uses", "Mouse", "journey")
        self.assertEqual(["up\n"] * 3, [p.stdout.readline() for p in (bob, cy, dan)])  # nothing in common: at once
        said = self.run_as("id-ann", "doing", cwd=one).stdout
        self.assertIn("build: wait, bob builds in this folder; journey: wait, bob builds in this folder; commit: can start", said)
        for what in ("build-1", "build-2", "journey-1"):
            self.assertIn(what + " runs", said)
        eve = self.program("eve", "run", "journey", folder=one)
        self.assertIn("waits, bob builds in this folder", eve.stderr.readline())
        self.assertEqual(0, self.run_as("id-ann", "run", "--now", "build", "--", "true", cwd=one).returncode)
        mouse = self.program("ann", "run", "--apart", "--uses", "mouse", "journey")
        self.assertIn("waits, dan uses mouse", mouse.stderr.readline())
        bob.communicate("\n", 20)
        self.assertEqual("up\n", eve.stdout.readline())
        dan.communicate("\n", 20)
        self.assertEqual("up\n", mouse.stdout.readline())
        for program in (cy, eve, mouse):
            program.communicate("\n", 20)
        inner = self.run_as("id-bob", "run", "journey", "--", str(HERE / "schat"), "run", "build", "--", "echo", "inner", cwd=one)
        self.assertEqual("inner\n", inner.stdout)  # a part of a program does not wait for it

    def test_what_one_session_uses_the_next_waits_for(self):
        self.env.pop("SCHAT_LIMITS", None)
        self.name("ann", "bob")
        one = self.checkout()
        self.assertEqual(0, self.run_as("id-ann", "doing", "-m", "5", "--uses", "commit", "commits 473", cwd=one).returncode)
        refused = self.run_as("id-bob", "doing", "--uses", "commit", "commits 474", cwd=one)
        self.assertEqual(4, refused.returncode)
        self.assertIn("ann uses commit in", refused.stderr)
        self.assertIn("build: can start; journey: can start; commit: wait, ann commits here", self.run_as("id-bob", "doing", cwd=one).stdout)
        self.assertEqual(0, self.run_as("id-bob", "doing", "--uses", "commit", "commits elsewhere", cwd=self.folder.name).returncode)
        self.assertEqual(0, self.run_as("id-ann", "doing", "-m", "5", "--uses", "code", "half a change", cwd=one).returncode)
        waits = self.program("bob", "run", "build", folder=one)
        self.assertIn("waits, ann changes code in this folder", waits.stderr.readline())
        self.assertEqual(0, self.run_as("id-ann", "doing", "--done").returncode)
        self.assertEqual("up\n", waits.stdout.readline())
        named = self.program("ann", "run", "--after", "bob", "journey", folder=one)
        self.assertIn("waits for bob", named.stderr.readline())
        self.assertEqual(2, self.run_as("id-ann", "run", "--after", "nobody", "build", "--", "true").returncode)
        waits.communicate("\n", 20)
        self.run_as("id-bob", "doing", "--done")
        self.assertEqual("up\n", named.stdout.readline())
        named.communicate("\n", 20)
        for old in (["card", "take", "OpenDevelop", "why"], ["card", "check", "commit"], ["editing", "a change"]):
            self.assertEqual(0, self.run_as("id-ann", *old).returncode)

    def test_the_projects_a_build_uses(self):
        projects = schat.Projects(self.checkout())
        self.assertEqual({"a/A.csproj", "core/Core.csproj"}, projects.closure([projects.find("A.csproj")]))
        self.assertEqual({"b/B.csproj", "core/Core.csproj"}, projects.closure([projects.find("b")]))
        self.assertEqual({"a/A.csproj"}, projects.with_files(["a/Own.cs"]))
        self.assertEqual({"a/A.csproj", "c/C.csproj"}, projects.with_files(["a/Shared.cs"]))
        self.assertIsNone(projects.with_files(["a/Own.cs", "Directory.Build.props"]))
        self.assertRaises(schat.ChatError, projects.find, "D.csproj")
        self.assertEqual({"a/A.csproj"}, projects.blamed(["x.cs(1,2): error CS1: bad [%s/a/A_k2x_wpftmp.csproj::TargetFramework=net11.0]" % projects.folder, "warning [%s/b/B.csproj]" % projects.folder]))

    def test_builds_that_wait_together_are_one_build(self):
        self.name("ann", "bob", "eve")
        folder = self.checkout()

        def together(*wanted, gone=()):
            """Starts the builds while eve changes the code, lets them go, and returns what each said."""
            self.assertEqual(0, self.run_as("id-eve", "editing", "all", cwd=folder).returncode)
            programs = [subprocess.Popen([str(HERE / "schat"), "build", *projects], env=dict(self.env, CLAUDE_CODE_HOST_SESSION_ID="id-" + who), cwd=folder,
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for who, *projects in wanted]
            chat = schat.Chat(self.path)
            try:
                for _ in range(100):
                    if chat.db.execute("SELECT count(*) FROM waiting").fetchone()[0] == len(wanted):
                        break
                    time.sleep(0.1)
            finally:
                chat.close()
            self.assertFalse(os.path.exists(os.path.join(folder, "built.txt")))
            for project in gone:
                os.unlink(os.path.join(folder, project))
            self.run_as("id-eve", "editing", "--done", cwd=folder)
            said = [(*program.communicate(timeout=30), program.returncode) for program in programs]
            built = Path(folder, "built.txt")
            text = built.read_text()
            built.unlink()
            return said, text
        said, built = together(("ann", "A.csproj"), ("bob", "a/A.csproj", "C.csproj"))
        self.assertEqual([0, 0], [code for _, _, code in said], said)
        self.assertEqual(1, built.count("== yes"), built)
        self.assertEqual((1, 1), (built.count("../a/A.csproj"), built.count("../c/C.csproj")), built)
        self.assertEqual([], os.listdir(os.path.join(folder, "tmp")))
        Path(folder, "broken").touch()  # the error is A's: ann hears of it, and bob, who wants B, does not
        said, built = together(("ann", "A.csproj"), ("bob", "B.csproj"))
        self.assertEqual([1, 0], [code for _, _, code in said], said)
        self.assertIn("error CS1: bad", said[0][0])
        self.assertNotIn("error CS1: bad", said[1][0])
        for more in ("restore: error NU1101: no package [x.slnx]\n", "y.cs(1,2): error CS2: far [%s/c/C.csproj]\n" % folder):  # nobody's project: all hear of it
            Path(folder, "broken").write_text(more)
            said, _ = together(("ann", "A.csproj"), ("bob", "B.csproj"))
            self.assertEqual([1, 1], [code for _, _, code in said], said)
        os.unlink(os.path.join(folder, "broken"))
        said, _ = together(("ann", "C.csproj"), ("bob", "B.csproj"), gone=["c/C.csproj"])
        self.assertEqual([1, 0], [code for _, _, code in said], said)
        self.assertIn("c/C.csproj: FAILED, the project is not there any more", said[0][0])
        self.assertEqual(1, built.count("== yes"), built)

    def test_a_mark_for_files_lets_other_builds_go_on(self):
        self.name("ann", "bob")
        folder = self.checkout()
        self.assertEqual(0, self.run_as("id-ann", "editing", "--in", "a/Own.cs", "a new parameter", cwd=folder).returncode)
        self.assertEqual(0, self.run_as("id-bob", "build", "B.csproj", cwd=folder).returncode)
        chat = schat.Chat(self.path)
        try:
            uses = schat.Projects(folder).closure(["a/A.csproj"])
            chat.ask_builds("id-bob:1", folder, ["a/A.csproj"], uses)
            self.assertIsNone(chat.take_slot("id-bob:1", "bob", "build", folder=folder))
            self.assertEqual("ann changes code in this folder", chat.why_not("id-bob:1", "build"))
            self.assertIsNone(chat.take_slot("id-bob:2", "bob", "build", folder=folder))  # one that does not say what it builds
        finally:
            chat.close()

    def test_a_build_whose_builder_is_gone_waits_again(self):
        self.name("ann", "bob")
        chat = schat.Chat(self.path)
        try:
            for who in ("id-ann:1", "id-bob:2"):
                chat.ask_builds(who, "/one", ["a/A.csproj"], {"a/A.csproj"})
            self.assertEqual(1, chat.take_slot("id-ann:1", "ann", "build", folder="/one"))
            self.assertIsNone(chat.take_slot("id-bob:2", "bob", "build", folder="/one"))
            self.assertEqual({"id-ann:1": ["a/A.csproj"], "id-bob:2": ["a/A.csproj"]}, chat.take_builds("id-ann:1", "/one"))
            self.assertEqual("id-ann:1", chat.asked_builds("id-bob:2")[0][1])
            chat.db.execute("DELETE FROM locks")  # killed: its slot ran out
            self.assertEqual([("a/A.csproj", None, None, None)], chat.asked_builds("id-bob:2"))
        finally:
            chat.close()

    def test_a_build_that_waits_for_a_mark_keeps_no_journey_out(self):
        self.name("ann", "bob", "eve")
        chat = schat.Chat(self.path)
        try:
            chat.set_editing("id-ann", "ann", "/one", 10, "a file of another build, for a journey")
            self.assertIsNone(chat.take_slot("id-bob:1", "bob", "build", folder="/one"))
            chat.db.execute("UPDATE waiting SET since=since-601 WHERE person='id-bob:1'")
            self.assertEqual(1, chat.take_slot("id-ann:2", "ann", "journey", folder="/one"))
            self.assertEqual(2, chat.take_slot("id-eve:3", "eve", "journey", folder="/one"))
            chat.free_slot("id-eve:3")
            chat.set_editing("id-ann", "ann", "/one", 0, "")
            self.assertIsNone(chat.take_slot("id-eve:4", "eve", "journey", folder="/one"))  # now the build only waits for the journey
            self.assertEqual("bob is first", chat.why_not("id-eve:4", "journey"))
            chat.free_slot("id-ann:2")
            self.assertEqual(1, chat.take_slot("id-bob:1", "bob", "build", folder="/one"))
        finally:
            chat.close()

    def test_the_line_says_how_long_each_needs_and_when_it_starts(self):
        self.name("ann", "bob", "eve")
        self.assertEqual(0, self.run_as("id-ann", "run", "build", "--", "sleep", "0.1").returncode)
        chat = schat.Chat(self.path)
        try:
            self.assertEqual([("id-ann", "build", "sleep 0.1", 0)], chat.db.execute("SELECT session,kind,command,code FROM runs").fetchall())
            chat.db.execute("DELETE FROM runs")
            for seconds, code in ((100, 0), (300, 0), (200, 0), (1, 1)):
                chat.record("id-bob:9", "build", "make", 0, seconds, code)
            self.assertEqual(200, chat.estimate("id-bob", "build", "make"))
            self.assertEqual(200, chat.estimate("id-eve", "build", "other"))  # what others needed, for want of its own
            self.assertIsNone(chat.estimate("id-eve", "journey", "other"))
            chat.take_slot("id-ann:1", "ann", "build", folder="/one", command="long", about=1200)
            chat.take_slot("id-bob:2", "bob", "build", folder="/one", command="make")
            chat.take_slot("id-eve:3", "eve", "build", folder="/one", command="last", about=60)
            rows = chat.forecast()
            self.assertEqual([("ann", True), ("bob", False), ("eve", False)], [(r["name"], r["runs"]) for r in rows])
            self.assertAlmostEqual(1200, rows[1]["start"], delta=5)
            self.assertAlmostEqual(1400, rows[2]["start"], delta=5)  # after ann's and bob's
        finally:
            chat.close()
        said = self.run_as("id-ann", "line").stdout
        self.assertRegex(said, r"waits  build +bob +since \d min, needs about 4 min, starts in about 2\d min: ann builds in this folder  \| make")

    def test_run_gives_a_port_the_exit_code_and_the_slot_back(self):
        self.name("ann")
        ran = self.run_as("id-ann", "run", "journey", "--", sys.executable, "-c", "import os,sys; print(os.environ['DEVFLOW_AGENT_PORT'], sys.argv[1:]); sys.exit(7)", "--as", "-m x")
        self.assertEqual(7, ran.returncode, ran.stderr)
        self.assertRegex(ran.stdout, r"^94\d\d \['--as', '-m x'\]$")
        self.assertEqual("", self.run_as("id-ann", "locks").stdout)
        self.assertIn("Cannot run", self.run_as("id-ann", "run", "build", "/no/such/program").stderr)
        self.assertIn("What shall run", self.run_as("id-ann", "run", "build").stderr)
        self.assertEqual("", self.run_as("id-ann", "locks").stdout)

    def test_ending_run_ends_its_program(self):
        self.name("ann")
        env = dict(self.env, CLAUDE_CODE_HOST_SESSION_ID="id-ann")
        program = subprocess.Popen([str(HERE / "schat"), "run", "build", "--", sys.executable, "-c", "import time; print('up', flush=True); time.sleep(60)"],
                                   env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.assertEqual("up\n", program.stdout.readline())
        program.terminate()
        self.assertEqual(128 + 15, program.wait(20))
        program.stdout.close()
        self.assertEqual("", self.run_as("id-ann", "locks").stdout)

    def slots(self, chat, *wanted):
        return [chat.take_slot("id-%s:%d" % (who, i), who, kind) for i, (who, kind) in enumerate(wanted)]

    def test_two_sessions_use_the_machine_at_a_time(self):
        self.name("ann", "bob", "cy")
        chat = schat.Chat(self.path)
        try:
            self.assertEqual([1, 2, None], self.slots(chat, ("ann", "journey"), ("bob", "journey"), ("cy", "journey")))
            self.assertIn("2 sessions build or test already", chat.why_not("id-cy:2", "journey"))
            self.assertEqual(3, chat.take_slot("id-ann:7", "ann", "journey"))  # cy cannot start, and holds nobody up
            self.assertIsNone(chat.take_slot("id-bob:8", "bob", "build"))
            self.assertIn("take 3 of 4 points, this needs 2", chat.why_not("id-bob:8", "build"))
            for me in ("id-ann:0", "id-ann:7", "id-bob:1"):
                chat.free_slot(me)
            self.assertIn("cy is first", chat.why_not("id-bob:8", "build"))
            self.assertEqual(1, chat.take_slot("id-cy:2", "cy", "journey"))
            self.assertEqual(1, chat.take_slot("id-bob:8", "bob", "build"))
        finally:
            chat.close()

    def test_small_programs_run_beside_others_and_large_ones_alone(self):
        self.name("ann", "bob", "cy", "dan")
        chat = schat.Chat(self.path)
        try:
            take = lambda who, about, kind="build": chat.take_slot("id-%s:1" % who, who, kind, about=about)
            self.assertEqual(1, take("ann", 400))
            self.assertIsNone(take("bob", 300))  # a second large one
            self.assertIn("take 3 of 4 points, this needs 3", chat.why_not("id-bob:1", "build"))
            self.assertEqual(2, take("cy", 30))  # passes bob, who could not start anyway
            self.assertIsNone(take("bob", 300))
            chat.free_slot("id-ann:1")
            self.assertEqual(1, take("bob", 300))
            chat.free_slot("id-cy:1")
            chat.free_slot("id-bob:1")
            self.assertEqual([1, 2, 3], [take("ann", 100), take("bob", 60), take("cy", 60)])  # 2 + 1 + 1: a third session with something small
            self.assertIsNone(take("dan", 10))
        finally:
            chat.close()

    def test_a_small_program_does_not_pass_one_that_waited_long(self):
        self.name("ann", "bob", "cy")
        chat = schat.Chat(self.path)
        try:
            self.assertEqual(1, chat.take_slot("id-ann:1", "ann", "build", about=400))
            self.assertIsNone(chat.take_slot("id-bob:1", "bob", "build", about=300))
            chat.db.execute("UPDATE waiting SET since=since-?", (schat.PATIENCE + 1,))
            self.assertIsNone(chat.take_slot("id-cy:1", "cy", "build", about=30))
            self.assertIn("bob is first", chat.why_not("id-cy:1", "build"))
        finally:
            chat.close()

    def test_a_busy_machine_keeps_large_programs_waiting_first(self):
        self.name("ann", "bob")
        chat = schat.Chat(self.path)
        schat.machine = lambda: (1.5, 80)
        try:
            self.assertEqual(1, chat.take_slot("id-ann:1", "ann", "build", about=30))
            self.assertIsNone(chat.take_slot("id-bob:1", "bob", "build", about=100))
            self.assertIn("the machine is busy", chat.why_not("id-bob:1", "build"))
            self.assertEqual(2, chat.take_slot("id-bob:2", "bob", "build", about=30))
        finally:
            chat.close()

    def test_a_device_counts_and_its_session_goes_first(self):
        self.name("ann", "bob", "cy")
        chat = schat.Chat(self.path)
        try:
            self.assertEqual(0, self.run_as("id-ann", "lock", "emulator-5580", "-m", "60").returncode)
            refused = self.run_as("id-bob", "lock", "ios-simulator")
            self.assertEqual((4, True), (refused.returncode, "another emulator or simulator is in use" in refused.stderr), refused.stderr)
            self.assertEqual(0, self.run_as("id-ann", "lock", "emulator-5580", "-m", "60").returncode)  # extended
            self.assertEqual([1, None], self.slots(chat, ("bob", "build"), ("cy", "build")))
            self.assertIsNone(chat.take_slot("id-ann:5", "ann", "build"))
            chat.free_slot("id-bob:0")
            self.assertIn("ann is first", chat.why_not("id-bob:2", "build"))  # others wait for its device
            chat.db.execute("UPDATE waiting SET since=since-? WHERE person='id-cy:1'", (schat.PATIENCE,))
            self.assertEqual(1, chat.take_slot("id-cy:1", "cy", "build"))  # it waited long, and fits beside the device
            self.assertIsNone(chat.take_slot("id-ann:5", "ann", "build"))
            chat.free_slot("id-cy:1")
            self.assertEqual(1, chat.take_slot("id-ann:5", "ann", "build"))
            # A lock that is no device takes nothing of the machine
            self.assertEqual(0, self.run_as("id-cy", "lock", "opendevelop-master").returncode)
            self.assertEqual({"id-ann": 4}, chat.testers(devices=True))
        finally:
            chat.close()

    def test_no_journey_runs_beside_an_android_emulator(self):
        self.name("ann", "bob", "cy")
        chat = schat.Chat(self.path)
        try:
            self.assertEqual(1, chat.take_slot("id-bob:1", "bob", "journey"))
            refused = self.run_as("id-ann", "lock", "emulator-5580")
            self.assertEqual((4, True), (refused.returncode, "no journey runs beside" in refused.stderr), refused.stderr)
            now = time.time()
            chat.db.execute("INSERT INTO waiting VALUES('emulator-5580','id-ann','ann',?,?)", (now, now))
            self.assertEqual(2, chat.take_slot("id-cy:1", "cy", "journey"))  # a new journey may still start
            chat.free_slot("id-cy:1")
            chat.db.execute("UPDATE waiting SET since=since-? WHERE person='id-ann'", (schat.PATIENCE,))
            self.assertIn("ann is first", chat.why_not("id-cy:1", "journey"))  # not any more: the emulator waited long
            self.assertIn("In line: ann (emulator-5580)", self.run_as("id-cy", "board").stdout)
            chat.free_slot("id-bob:1")
            self.assertEqual(0, self.run_as("id-ann", "lock", "emulator-5580").returncode)
            for who in ("bob", "ann"):
                self.assertIn("no journey runs beside", chat.why_not("id-%s:3" % who, "journey"))
            self.assertEqual(1, chat.take_slot("id-bob:3", "bob", "build"))
        finally:
            chat.close()

    def test_the_host_puts_one_first(self):
        self.name("ann", "bob", "cy", "dan")
        chat = schat.Chat(self.path)
        try:
            self.run_as("id-ann", "host", "ann")
            self.assertEqual([1, 2, None, None], self.slots(chat, ("ann", "journey"), ("bob", "journey"), ("cy", "journey"), ("dan", "build")))
            chat.db.execute("UPDATE waiting SET since=since-? WHERE person='id-cy:2'", (schat.PATIENCE,))
            self.assertIn("the host's to say", self.run_as("id-bob", "next", "dan", "me").stderr)
            self.assertIn("waits for no build", self.run_as("id-ann", "next", "bob", "why").stderr)
            self.assertIsNone(chat.take_slot("id-dan:9", "dan", "journey"))
            self.assertIn("say which with -k build or -k journey", self.run_as("id-ann", "next", "dan", "why").stderr)
            self.assertIn("waits for no emulator", self.run_as("id-ann", "next", "-k", "emulator", "dan", "why").stderr)
            said = self.run_as("id-ann", "next", "-k", "build", "dan", "the", "push", "waits")
            self.assertEqual((0, "Next for the machine: dan (build).\n"), (said.returncode, said.stdout), said.stderr)
            chat.free_slot("id-dan:9")
            self.assertIn("first already", self.run_as("id-ann", "next", "dan", "again").stderr)
            self.assertIn("In line: dan (build, put first: the push waits), cy (journey)", self.run_as("id-bob", "board").stdout)
            self.assertIn("build of dan, before all others and once: the push waits", self.run_as("id-bob", "read").stdout)
            self.assertIn("dan is first", chat.why_not("id-ann:7", "journey"))  # who tests already starts nothing more
            self.assertIn("2 sessions build or test already", chat.why_not("id-dan:3", "build"))  # and nothing that runs is stopped
            chat.free_slot("id-bob:1")
            self.assertIn("dan is first", chat.why_not("id-cy:2", "journey"))
            self.assertEqual(1, chat.take_slot("id-dan:3", "dan", "build"))
            chat.free_slot("id-ann:0")
            self.assertIsNone(chat.take_slot("id-dan:8", "dan", "build"))  # it counted once: cy, who waited longer, comes first
            self.assertIn("cy, who waited then, still waits", self.run_as("id-ann", "next", "dan", "again").stderr)
            self.assertEqual(1, chat.take_slot("id-cy:2", "cy", "journey"))
            self.assertEqual(0, self.run_as("id-ann", "next", "dan", "again").returncode)
        finally:
            chat.close()

    def test_the_host_keeps_the_machine_for_some_sessions(self):
        self.name("ann", "bob", "cy", "dan")
        chat = schat.Chat(self.path)
        try:
            self.run_as("id-ann", "host", "ann")
            self.assertEqual([1, 2, None, None], self.slots(chat, ("bob", "journey"), ("ann", "journey"), ("cy", "journey"), ("dan", "journey")))
            chat.db.execute("UPDATE waiting SET since=since-? WHERE person LIKE 'id-cy:%'", (schat.PATIENCE,))
            self.assertIn("the host's to say", self.run_as("id-bob", "focus", "bob", "-r", "me").stderr)
            self.assertIn("Nobody is called 'eve'", self.run_as("id-ann", "focus", "eve", "-r", "x").stderr)
            self.assertIsNone(chat.focus())  # a wrong name changes nothing
            self.assertIn("Say what it is for", self.run_as("id-ann", "focus", "dan").stderr)
            said = self.run_as("id-ann", "focus", "dan", "ann", "-r", "the release")
            self.assertEqual((0, "Only dan, ann start something for 240 minutes.\n"), (said.returncode, said.stdout), said.stderr)
            for person, what in ("id-cy:2", "journey"), ("id-bob:5", "build"), ("id-cy:9", "emulator-1"):
                self.assertIn("only dan, ann start something until", chat.why_not(person, what))
            self.assertIn("Only dan, ann start something until", self.run_as("id-bob", "board").stdout)
            self.assertIn("the release", self.run_as("id-bob", "read").stdout)
            self.assertEqual("dan", chat.line()[0][1])  # before cy, who waits longer
            self.assertEqual(2, len(chat.testers()))  # what runs is not stopped
            chat.free_slot("id-ann:1")
            self.assertIsNone(chat.why_not("id-dan:3", "journey"))
            self.assertEqual("Everybody may build and test again.\n", self.run_as("id-ann", "focus").stdout)
            self.assertIn("cy is first", chat.why_not("id-dan:3", "journey"))
            chat.set_focus("id-ann", "ann", ["dan"], "short", -1)
            self.assertIsNone(chat.focus())  # it ends by itself
        finally:
            chat.close()

    def test_who_waits_with_a_lock_is_asked_to_release_it(self):
        self.name("ann", "bob", "cy")
        chat = schat.Chat(self.path)
        try:
            self.run_as("id-ann", "host", "ann")
            self.assertEqual(0, self.run_as("id-bob", "lock", "repo").returncode)
            now = time.time()
            chat.db.execute("INSERT INTO waiting VALUES('build','id-bob:9','bob',?,?)", (now - schat.HELD, now + 60))
            self.assertEqual([], chat.held())  # nobody wants the lock
            chat.db.execute("INSERT INTO waiting VALUES('repo','id-cy','cy',?,?)", (now, now + 60))
            self.assertEqual([], chat.held())  # not for long yet
            chat.db.execute("UPDATE waiting SET since=? WHERE person='id-cy'", (now - schat.HELD,))
            self.assertEqual([], chat.remind("id-cy"))
            self.assertIn("cy waits for repo, which you hold while you wait for a build", chat.remind("id-bob")[0])
            self.assertEqual([], chat.remind("id-bob"))  # once
            self.assertEqual(["bob: holds repo while it waits for a build, and cy waits for the lock"], chat.stuck("id-ann"))
            self.assertEqual([], chat.stuck("id-ann"))
        finally:
            chat.close()

    def test_a_waiting_run_passes_the_reminder_on(self):
        self.name("ann", "bob", "cy")
        chat = schat.Chat(self.path)
        real, schat.HELD = schat.HELD, 0
        said, sys.stderr = sys.stderr, io.StringIO()
        try:
            self.assertEqual(0, self.run_as("id-bob", "lock", "repo").returncode)
            self.assertEqual([1, 2], self.slots(chat, ("ann", "build"), ("cy", "build")))
            now = time.time()
            chat.db.execute("INSERT INTO waiting VALUES('repo','id-cy','cy',?,?)", (now, now + 60))

            def free():
                other = schat.Chat(self.path)
                until = time.time() + 20
                while not other.unread("id-bob") and time.time() < until:
                    time.sleep(0.1)
                other.free_slot("id-ann:0")
                other.close()
            helper = threading.Thread(target=free)
            helper.start()
            self.assertEqual(0, schat.run(chat, "id-bob", "bob", "build", ["true"], 0.1))
            helper.join()
            self.assertIn("schat unlock repo", sys.stderr.getvalue())
            self.assertEqual([("schat", True)], [(m[2], "@bob cy waits for repo" in m[3]) for m in chat.unread("id-bob")])
        finally:
            schat.HELD, sys.stderr = real, said
            chat.close()

    def test_an_ios_simulator_keeps_nobody_out(self):
        self.name("ann", "bob", "cy", "dan")
        chat = schat.Chat(self.path)
        try:
            self.assertEqual(0, self.run_as("id-ann", "lock", "ios-simulator").returncode)
            self.assertEqual([1, 2], self.slots(chat, ("bob", "build"), ("cy", "build")))  # two builds beside the one with the simulator
            self.assertIn("2 sessions build or test already", chat.why_not("id-dan:2", "journey"))
            self.assertIn("2 of 2 sessions, 4 of 4 points", self.run_as("id-ann", "board").stdout)
            chat.free_slot("id-bob:0")
            self.assertEqual(1, chat.take_slot("id-ann:3", "ann", "build"))
        finally:
            chat.close()

    def test_a_busy_machine_starts_nothing_beside_others_but_never_stops(self):
        self.name("ann", "bob")
        chat = schat.Chat(self.path)
        try:
            schat.machine = lambda: (5.0, 80)
            self.assertEqual(1, chat.take_slot("id-ann:1", "ann", "journey"))  # nothing of ours runs: waiting would not help
            self.assertIsNone(chat.take_slot("id-bob:2", "bob", "journey"))
            self.assertIn("busy (load 5.0", chat.why_not("id-bob:2", "journey"))
            schat.machine = lambda: (0.5, 9)
            self.assertIn("memory is short (9% free)", chat.why_not("id-bob:2", "journey"))
            self.assertEqual(2, chat.take_slot("id-ann:3", "ann", "journey", nested=True))  # a part of what runs already
            chat.db.execute("UPDATE waiting SET since=since-?", (schat.PATIENCE,))
            self.assertEqual(3, chat.take_slot("id-bob:2", "bob", "journey"))
        finally:
            chat.close()

    def test_a_build_gets_four_processors_and_keeps_no_processes(self):
        self.name("ann")
        show = "import os; print(os.environ['DOTNET_PROCESSOR_COUNT'], os.environ['MSBUILDDISABLENODEREUSE'], os.getpriority(os.PRIO_PROCESS, 0))"
        self.assertEqual("4 1 %d\n" % min(20, os.getpriority(os.PRIO_PROCESS, 0) + 10), self.run_as("id-ann", "run", "build", "--", sys.executable, "-c", show).stdout)
        inner = [str(HERE / "schat"), "run", "build", "--", str(HERE / "schat"), "run", "build", "--", str(HERE / "schat"), "run", "journey", "--", "echo", "in"]
        self.assertEqual("in\n", self.run_as("id-ann", *inner[1:]).stdout)

    def test_the_board_shows_where_each_task_is(self):
        self.name("ann", "bob")
        self.run_as("id-ann", "host", "ann")
        for title in ("one", "two", "three", "four"):
            self.run_as("id-ann", "task", "add", title)
        self.run_as("id-ann", "task", "assign", "bob", "1", "2", "3")
        chat = schat.Chat(self.path)

        def board():
            return {c["name"]: [t["id"] for t in c["tasks"]] for c in chat.board() if c["tasks"]}
        try:
            self.assertEqual({"backlog": [4, 2, 3], "work": [1]}, board())
            chat.take_slot("id-bob:1", "bob", "build")
            self.assertEqual([1], board()["test"])
            chat.free_slot("id-bob:1")
            self.run_as("id-bob", "lock", "opendevelop-master")
            self.assertEqual([1], board()["review"])
            self.run_as("id-bob", "unlock", "opendevelop-master")
            self.assertIn("Next for you: task 2: two", self.run_as("id-bob", "task", "move", "1", "push").stdout)
            self.assertIn("Task 1 waits for the push: one", self.run_as("id-ann", "read").stdout)
            self.assertEqual({"backlog": [4, 3], "work": [2], "push": [1]}, board())
            self.run_as("id-bob", "task", "move", "2", "later")
            self.assertEqual({"backlog": [4, 2], "work": [3], "push": [1]}, board())
            self.run_as("id-bob", "task", "move", "2", "work")
            self.assertEqual({"backlog": [4, 3], "work": [2], "push": [1]}, board())
            self.assertIn("the host's to set", self.run_as("id-bob", "task", "priority", "high", "3").stderr)
            self.run_as("id-ann", "task", "priority", "high", "3")
            self.assertEqual({"backlog": [4, 2], "work": [3], "push": [1]}, board())
            self.assertIn("belongs to 'bob'", self.other("task", "move", "3", "push"))
            self.assertIn("not in progress", self.run_as("id-ann", "task", "move", "4", "push").stderr)
            shown = self.run_as("id-ann", "board").stdout
            self.assertIn("WORK  1  (1 per session)\n  3  bob: three  [high]", shown)
            self.assertEqual(0, self.run_as("id-ann", "task", "done", "1", "pushed").returncode)
            self.assertNotIn("push", board())
        finally:
            chat.close()

    def other(self, *arguments):
        self.name("cy")
        return self.run_as("id-cy", *arguments).stderr

    def test_the_higher_priority_goes_first_but_nobody_waits_for_ever(self):
        self.name("ann", "bob", "cy")
        self.run_as("id-ann", "host", "ann")
        self.run_as("id-ann", "task", "add", "tablet")
        self.run_as("id-ann", "task", "assign", "cy", "1")
        self.run_as("id-ann", "task", "priority", "high", "1")
        chat = schat.Chat(self.path)
        try:
            self.slots(chat, ("ann", "build"), ("ann", "build"), ("bob", "build"), ("cy", "build"))
            self.assertEqual(["cy", "bob"], [w[1] for w in chat.line()])
            chat.db.execute("UPDATE waiting SET since=since-? WHERE waiter='bob'", (schat.PATIENCE,))
            self.assertEqual(["bob", "cy"], [w[1] for w in chat.line()])
        finally:
            chat.close()

    def favour(self, *names):
        """ann is the host, and a task of each of these sessions goes before all others."""
        self.run_as("id-ann", "host", "ann")
        for i, name in enumerate(names, 1):
            self.run_as("id-ann", "task", "add", "web %d" % i)
            self.run_as("id-ann", "task", "assign", name, str(i))
            self.run_as("id-ann", "task", "priority", "first", str(i))

    def test_a_favoured_task_goes_before_who_waited_longer_until_an_hour_is_over(self):
        self.name("ann", "bob", "cy", "dan")
        self.favour("cy")
        chat = schat.Chat(self.path)
        try:
            self.slots(chat, ("ann", "build"), ("ann", "build"), ("bob", "build"), ("dan", "build"), ("cy", "build"))
            chat.db.execute("UPDATE waiting SET since=since-? WHERE waiter='bob'", (schat.PATIENCE,))
            self.assertEqual(["cy", "bob", "dan"], [w[1] for w in chat.line()])
            chat.db.execute("UPDATE waiting SET since=since-? WHERE waiter='bob'", (schat.FAIR,))
            self.assertEqual(["cy", "bob", "dan"], [w[1] for w in chat.line()])  # one of the others at a time, and ann runs
            chat.free_slot("id-ann:0")
            chat.free_slot("id-ann:1")
            self.assertEqual(["bob", "cy", "dan"], [w[1] for w in chat.line()])
            self.assertEqual(1, chat.take_slot("id-bob:2", "bob", "build"))
            self.assertIsNone(chat.take_slot("id-dan:3", "dan", "build"))
            self.assertEqual(2, chat.take_slot("id-cy:4", "cy", "build"))
        finally:
            chat.close()

    def test_one_place_is_kept_for_favoured_tasks_while_there_are_any(self):
        self.name("ann", "bob", "cy", "dan")
        self.favour("cy")
        chat = schat.Chat(self.path)
        try:
            self.assertEqual([1, None], self.slots(chat, ("ann", "journey"), ("bob", "journey")))
            self.assertIn("one place is kept", chat.why_not("id-bob:1", "journey"))
            self.assertEqual(2, chat.take_slot("id-cy:2", "cy", "journey"))
            chat.free_slot("id-cy:2")
            chat.put_first("id-ann", "ann", "bob", "the push waits")
            self.assertEqual(2, chat.take_slot("id-bob:1", "bob", "journey"))  # the host's word counts more
            chat.free_slot("id-bob:1")
            self.assertIsNone(chat.take_slot("id-bob:3", "bob", "journey"))
            self.run_as("id-cy", "task", "move", "1", "later")
            self.assertEqual(2, chat.take_slot("id-bob:3", "bob", "journey"))
        finally:
            chat.close()

    def test_favoured_tasks_go_first_for_a_lock_and_cannot_lend_their_place(self):
        self.name("ann", "bob", "cy")
        self.favour("cy")
        self.run_as("id-ann", "task", "add", "other")
        self.run_as("id-ann", "task", "assign", "cy", "2")
        self.assertIn("The host put task 1 before all others", self.run_as("id-cy", "task", "move", "2", "work").stderr)
        self.assertIn("[first]", self.run_as("id-ann", "board").stdout)
        self.run_as("id-ann", "task", "add", "--after", "2", "waits for the other")
        self.run_as("id-ann", "task", "assign", "bob", "3")
        self.run_as("id-ann", "task", "priority", "first", "3")
        self.run_as("id-ann", "task", "add", "meanwhile")
        self.run_as("id-ann", "task", "assign", "bob", "4")
        self.assertEqual(0, self.run_as("id-bob", "task", "move", "4", "work").returncode)  # the favoured one cannot go on yet
        chat = schat.Chat(self.path)
        try:
            self.assertEqual((True, False), (chat.is_favoured("id-cy"), chat.is_favoured("id-bob")))
            chat.lock("id-ann", "ann", "x-master", 5)
            chat.lock("id-bob", "bob", "x-master", 5, wait=True)
            chat.lock("id-cy", "cy", "x-master", 5, wait=True)
            self.assertEqual(["cy", "bob"], [w[1] for w in chat.queue("x-master")])
            chat.db.execute("UPDATE waiting SET since=since-? WHERE waiter='bob'", (schat.PATIENCE,))
            self.assertEqual(["bob", "cy"], [w[1] for w in chat.queue("x-master")])
        finally:
            chat.close()

    def upgraded(self):
        """A copy of the program that can be replaced while it runs, and what replaces it."""
        program = Path(self.folder.name) / "schat"
        program.write_bytes((HERE / "schat").read_bytes())
        program.chmod(0o755)
        os.utime(program, (time.time() - 100,) * 2)

        def replace(change):
            new = program.with_name("new")
            new.write_text(change(program.read_text()))
            new.chmod(0o755)
            os.utime(new, (time.time() - 50,) * 2)
            os.replace(new, program)
        return program, replace

    def test_what_waits_goes_on_as_the_new_version(self):
        self.name("ann", "bob")
        program, replace = self.upgraded()
        env = dict(self.env, CLAUDE_CODE_HOST_SESSION_ID="id-bob")
        chat = schat.Chat(self.path)
        try:
            self.assertEqual([1, 2], self.slots(chat, ("ann", "build"), ("ann", "build")))
            waits = subprocess.Popen([str(program), "wait", "--mentions", "-t", "25"], env=env, stdout=subprocess.PIPE, text=True)
            queued = subprocess.Popen([str(program), "run", "build", "--", "echo", "built"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            until = time.time() + 20
            while not chat.line() and time.time() < until:
                time.sleep(0.1)
            before = chat.db.execute("SELECT person,since FROM waiting").fetchall()
            replace(lambda text: "syntax error here (")
            time.sleep(3)
            self.assertEqual([None, None], [waits.poll(), queued.poll()])  # a broken version is not taken
            replace(lambda _: (HERE / "schat").read_text().replace('print(NOTICE)', 'print("NEW " + NOTICE)').replace('"schat: %s-%d%s"', '"NEW schat: %s-%d%s"'))
            time.sleep(4)
            self.assertEqual(before, chat.db.execute("SELECT person,since FROM waiting").fetchall())  # its place in the queue
            chat.free_slot("id-ann:0")
            built, words = queued.communicate(timeout=20)
            self.assertEqual("built\n", built)
            self.assertIn("NEW schat: build-1", words)
            self.run_as("id-ann", "send", "-u", "@bob hello")
            self.assertRegex(waits.communicate(timeout=20)[0], r"^NEW .*\n.*@bob hello")
            waits = subprocess.Popen([str(program), "wait", "-t", "8"], env=env, stdout=subprocess.PIPE, text=True)
            start = time.time()
            time.sleep(2)
            replace(lambda text: text + "\n")
            waits.communicate(timeout=30)
            self.assertEqual((3, True), (waits.returncode, time.time() - start < 14))  # the time limit goes on, it does not begin again
        finally:
            chat.close()

    def test_a_place_on_another_machine_goes_on_as_the_new_version(self):
        self.gate_answer("s1", "name", "dev")
        program, replace = self.upgraded()
        chat = schat.Chat(self.path)
        self.addCleanup(chat.close)

        def says(gate):
            return gate.stdout.readline().decode().strip()
        gates = [self.holding("s1", 11, program=str(program))[0]]
        self.assertEqual("go 1", says(gates[0]))
        gates.append(self.holding("s1", 12, program=str(program))[0])
        self.assertIn("win-dev builds there", says(gates[1]))
        before = chat.running("win"), chat.line("win")
        replace(lambda text: text.replace('"go %d"', '"go %d again"').replace('"says waits, "', '"says NEW waits, "'))
        self.assertEqual("go 1 again", says(gates[0]))
        self.assertIn("NEW waits", says(gates[1]))
        self.assertEqual(before, (chat.running("win"), chat.line("win")))
        self.tell(gates[0], "done 0 5")
        self.assertEqual("bye", says(gates[0]))
        self.assertEqual("go 1 again", says(gates[1]))

    def test_the_web_page_goes_on_as_the_new_version(self):
        program, replace = self.upgraded()
        page = program.with_name("page.html")
        page.write_text("one")
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        server = subprocess.Popen([str(program), "web", "-p", str(port)], env=self.env, stdout=subprocess.PIPE, text=True)
        try:
            server.stdout.readline()

            def get(path):
                connection = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
                connection.request("GET", path)
                body = connection.getresponse().read().decode()
                connection.close()
                return body
            self.assertEqual("one", get("/"))
            page.write_text("two")
            self.assertEqual("two", get("/"))
            replace(lambda text: text.replace('"disk": dict', '"new": 1, "disk": dict'))
            self.assertIn("http://localhost:%d" % port, server.stdout.readline())  # started again, in the same process
            self.assertIsNone(server.poll())
            self.assertEqual(1, json.loads(get("/api/messages"))["new"])
            self.assertEqual(["backlog", "work", "test", "review", "push"], [c["name"] for c in json.loads(get("/api/messages"))["board"]])
        finally:
            server.terminate()
            server.wait(20)
            server.stdout.close()


if __name__ == "__main__":
    unittest.main()
