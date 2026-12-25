#!/usr/bin/env node
// schat for a session on another machine than the one with the board. It hands the command to 'schat gate' there over SSH and shows the
// answer. Only 'run' starts another program, the one its caller names, here and when this machine has room for it. It writes no file. Settings are in schat-remote.json beside this file (or SCHAT_REMOTE), see README.md.
import { spawn } from 'node:child_process';
import { existsSync, readFileSync } from 'node:fs';
import { connect as dial } from 'node:net';
import { constants, setPriority } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

let unread = false; // the reader of the output has gone, as 'head' does after its lines
process.stdout.on('error', () => { });
const show = part => process.stdout.write(part, error => { if (error) unread = true; });
process.stderr.on('error', () => { });

const MARK = 0x1e; // begins a line that is for this program: the board asks whether its messages arrived
const PAUSE = 10; // seconds between two attempts to reach the board again, and between two signs of life of a program that runs

function fail(text) {
  process.stderr.write(`schat: ${text}\n`);
  process.exit(2);
}

function sshCommand(settings) {
  // 'ssh' is the path of the ssh program; in the tests it is a whole command
  if (Array.isArray(settings.ssh)) return settings.ssh;
  const options = ['IdentitiesOnly=yes', 'BatchMode=yes', 'StrictHostKeyChecking=yes', 'HostKeyAlias=schat-board',
    `UserKnownHostsFile="${settings.knownHosts}"`, 'ConnectTimeout=10', 'ServerAliveInterval=15', 'ServerAliveCountMax=3'];
  return [settings.ssh ?? 'ssh', '-T', '-i', settings.key, ...options.flatMap(o => ['-o', o]), settings.to, 'schat'];
}

/** Sends one request and writes the answer as it comes. Returns the exit code of schat there; 255: no connection. */
function ask(command, request) {
  return new Promise(done => {
    const there = spawn(command[0], command.slice(1), { stdio: ['pipe', 'pipe', 'inherit'], windowsHide: true });
    let rest = Buffer.alloc(0);
    there.on('error', () => done(255));
    there.stdin.on('error', () => { }); // the connection broke: 'close' follows
    there.stdout.on('data', part => {
      rest = Buffer.concat([rest, part]);
      for (let end; (end = rest.indexOf(10)) >= 0; rest = rest.subarray(end + 1)) {
        if (rest[0] === MARK) process.stdout.write('', error => { // called after what was written before it
          if (error || unread) process.exit(1); // nobody reads the messages any more: they stay unread
          there.stdin.write('yes\n');
        });
        else show(rest.subarray(0, end + 1));
      }
    });
    there.on('close', code => {
      show(rest);
      done(code ?? 255);
    });
    there.stdin.write(request); // and stays open: its end would tell the board that this session is gone
  });
}

const seconds = since => (Date.now() - since) / 1000;
const pause = s => new Promise(r => setTimeout(r, s * 1000));
const note = text => process.stderr.write(`schat: ${text}\n`);

/** The Git checkout around the current folder, or the folder itself: builds in one checkout write the same files. */
function checkout() {
  let folder = process.cwd();
  for (let up = folder; ; up = dirname(up)) {
    if (existsSync(join(up, '.git'))) { folder = up; break; }
    if (up === dirname(up)) break;
  }
  return process.platform === 'win32' ? resolve(folder).toLowerCase() : folder;
}

/** A port nobody listens on, of the 20 of this place, as 'schat run' gives one to a journey. */
async function freePort(place) {
  const first = 9400 + 20 * (place - 1);
  for (let port = first; port < first + 10; port++) {
    const used = await new Promise(done => {
      const probe = dial(port, '127.0.0.1');
      probe.on('connect', () => { probe.destroy(); done(true); });
      probe.on('error', () => done(false));
    });
    if (!used) return port;
  }
  fail(`the ports ${first} to ${first + 9} are all in use.`);
}

/**
 * run [--about MINUTES] [--apart] build|journey -- <command>: waits for a place in the line of this machine, which the board keeps, and runs the
 * command here. One connection holds the place. When it breaks, the program goes on and a new connection says since when it runs.
 */
async function run(command, person, args) {
  let about = null, folder = checkout();
  while (args[0]?.startsWith('--') && args[0] !== '--') {
    const option = args.shift();
    if (option === '--apart') folder = '';
    else if (option === '--about' && Number(args[0]) > 0) about = Number(args.shift()) * 60;
    else fail('run [--about MINUTES] [--apart] build|journey -- <command>');
  }
  const kind = args.shift();
  if (args[0] === '--') args.shift();
  if (!['build', 'journey'].includes(kind) || !args.length) fail('run [--about MINUTES] [--apart] build|journey -- <command>');
  const start = extra => {
    const child = spawn(args[0], args.slice(1), { stdio: 'inherit', env: { ...process.env, SCHAT_SLOT: person, ...extra } });
    if (kind === 'build' && child.pid) try { setPriority(child.pid, constants.priority.PRIORITY_BELOW_NORMAL); } catch { /* it has ended */ }
    return child;
  };
  const end = child => new Promise(done => {
    child.on('error', error => { note(`cannot run ${args[0]}: ${error.message}. A .cmd or .bat file needs: cmd /c`); done(127); });
    child.on('close', (code, signal) => done(code ?? 128 + (constants.signals[signal] ?? 0)));
  });
  if (process.env.SCHAT_SLOT === person) return end(start({})); // a part of a program that has its place

  const job = Date.now() * 1000 + Math.floor(Math.random() * 1000), wait = settings.pause ?? PAUSE;
  let child, began, result, there, left = false, over = false, told = false, wake = () => { };
  const say = text => { if (there?.stdin.writable) there.stdin.write(text + '\n'); };
  const report = () => say(result ? `done ${result.code} ${result.seconds}` : left ? 'leave' : 'alive');
  let asked = false;
  /** Ends the program; on Windows with all that it started, as that system ends only the one process. */
  const stop = signal => {
    if (process.platform === 'win32') spawn('taskkill', ['/T', '/F', '/PID', String(child.pid)], { stdio: 'ignore', windowsHide: true }).on('error', () => child.kill());
    else child.kill(signal);
  };
  for (const signal of ['SIGINT', 'SIGTERM', 'SIGHUP']) {
    process.on(signal, () => {
      if (!child) { left = true; report(); setTimeout(() => process.exit(130), 2000); return; }
      if (result) { setTimeout(() => process.exit(result.code), 2000); return; } // only the board does not know it yet
      // Ctrl+C reaches the program too, from the terminal, and it may end in its own way; when it does not, or for a second Ctrl+C, it is ended
      if (signal === 'SIGINT' && !asked) setTimeout(() => { if (!result) stop('SIGTERM'); }, wait * 1000).unref();
      else stop(signal === 'SIGINT' ? 'SIGTERM' : signal);
      asked = true;
    });
  }
  const beat = setInterval(report, wait * 1000);

  function launch(place, port) {
    note(`${kind}-${place}${port ? `, port ${port}` : ''}`);
    began = Date.now();
    child = start({ ...(kind === 'build' && { MSBUILDDISABLENODEREUSE: process.env.MSBUILDDISABLENODEREUSE ?? '1' }), ...(port && { DEVFLOW_AGENT_PORT: String(port) }) });
    ended = end(child).then(code => { result = { code, seconds: seconds(began) }; report(); wake(); });
  }
  let ended, starting = false;
  /**
   * One connection; returns its exit code. Ctrl+C in the terminal must not reach ssh, which has to tell the board how the program ended: it gets
   * a session of its own, and on Windows a console of its own, which 'windowsHide' gives only to a program that inherits no stream.
   */
  const connection = () => new Promise(done => {
    there = spawn(command[0], command.slice(1), { stdio: 'pipe', windowsHide: true, detached: process.platform !== 'win32' });
    there.stderr.on('data', part => process.stderr.write(part));
    let rest = '';
    there.on('error', () => done(255));
    there.stdin.on('error', () => { });
    there.stdout.setEncoding('utf8').on('data', part => {
      const lines = (rest + part).split('\n');
      rest = lines.pop();
      for (const line of lines) {
        const [word, ...more] = line.replace(/^\x1e/, '').split(' ');
        if (word === 'says') note(more.join(' '));
        else if (word === 'bye') over = true;
        else if (word === 'go') {
          told = false;
          if (starting || left) continue;
          starting = true;
          if (kind === 'journey') freePort(Number(more[0])).then(port => launch(more[0], port));
          else launch(more[0]);
        }
      }
    });
    there.on('close', code => done(code ?? 255));
    const hold = { job, kind, about, runs: began ? seconds(began) : null, folder, command: args.join(' ').slice(0, 200) };
    there.stdin.write(JSON.stringify({ person, arguments: ['hold', JSON.stringify(hold)], input: '' }) + '\n');
    if (result || left) report();
  });
  let lost;
  while (!over) {
    const code = await connection();
    if (over || left) break;
    if (code === 2) { // the board said why
      if (!starting) { clearInterval(beat); return 2; }
      note('the board keeps no place for this program any more; it goes on');
      break;
    }
    if (result && seconds(lost ??= Date.now()) > 60) break; // it has ended; the board frees its place by itself
    if (!told) note(`no connection to the board, ${result ? 'the program has ended; ' : starting ? 'the program goes on; ' : ''}tries again every ${wait} seconds`);
    told = true;
    await Promise.race([pause(wait), new Promise(ready => { wake = ready; })]); // the end of the program is told at once
  }
  clearInterval(beat);
  if (left) return 130;
  await ended;
  return result.code;
}

let settings;
const file = process.env.SCHAT_REMOTE ?? join(dirname(fileURLToPath(import.meta.url)), 'schat-remote.json');
try {
  settings = JSON.parse(readFileSync(file, 'utf8'));
} catch (error) {
  fail(`cannot read ${file}: ${error.message}`);
}
const person = process.env.CLAUDE_CODE_HOST_SESSION_ID || process.env.CLAUDE_CODE_SESSION_ID;
if (!person) fail('only a Claude Code session can use this.');
const args = process.argv.slice(2);
if (args[0] === 'run') process.exit(await run(sshCommand(settings), person, args.slice(1)));
const request = JSON.stringify({ person, arguments: args, input: args.includes('-') ? readFileSync(0, 'utf8') : '' }) + '\n';

let code = await ask(sshCommand(settings), request);
if (code === 255 && args[0] === 'wait') {
  process.stderr.write(`schat: no connection to the board, tries again every ${PAUSE} seconds\n`);
  while (code === 255) {
    await new Promise(r => setTimeout(r, PAUSE * 1000));
    code = await ask(sshCommand(settings), request);
  }
} else if (code === 255) {
  process.stderr.write('schat: the board does not answer; whether it did the command is not known\n');
}
process.exitCode = code;
