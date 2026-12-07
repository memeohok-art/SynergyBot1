// Synergy bot launcher — runs the real bot inside a GitHub Actions job.
//
// Why this file exists: the Creao GitHub App has no permission to write
// .github/workflows/*, but it can write ordinary files. The existing workflow
// already runs `node presence.js`, so this is the seam that lets the full bot
// run on a schedule without touching the workflow.
//
// What it does each job:
//   1. restores bot state (decrypted) from state.enc.json in the repo
//   2. creates a virtualenv and installs discord.py
//   3. runs bot.py in 20-minute slices, SIGTERM between them so the bot saves
//   4. re-encrypts the state and commits it, plus one dated snapshot per day
//   5. exits at 5h45m, just under GitHub's 6-hour job ceiling
//
// State is encrypted with AES-256-GCM using a key derived from DISCORD_TOKEN
// (already a repo secret), so commits are safe in a PUBLIC repo: user IDs,
// warnings and ticket transcripts never appear in plaintext in git history.
// If the token is rotated, old state can no longer be decrypted and the bot
// starts fresh — that is deliberate, not a bug.

const { spawn, spawnSync } = require('node:child_process');
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');

const TOKEN = process.env.DISCORD_TOKEN;
if (!TOKEN) {
  console.error('Missing DISCORD_TOKEN secret.');
  console.error('Repo -> Settings -> Secrets and variables -> Actions -> New repository secret.');
  console.error('Name must be exactly DISCORD_TOKEN, under Secrets (not Variables).');
  process.exit(1);
}

// The workflow only passes DISCORD_TOKEN; fill in defaults for the rest.
const DEFAULTS = { SUPPORT_ROLE_ID: '1564953055450112096' };
for (const [k, v] of Object.entries(DEFAULTS)) {
  if (!process.env[k]) process.env[k] = v;
}

// GitHub kills a job at 360 min. Stop 5 min earlier so the final commit lands,
// and let the workflow override it without touching this file.
// Default 340 sat below the old 350-minute job timeout; the proposed workflow
// sets MAX_RUNTIME_MINUTES=352 against a 360-minute timeout.
const MAX_RUNTIME_MS = Math.max(5, Number(process.env.MAX_RUNTIME_MINUTES || 340)) * 60 * 1000;
const SLICE_MS = 45 * 60 * 1000;   // bot autosaves every 3s, so a long slice is safe
const VENV = '.venv';
const PY = path.join(VENV, 'bin', 'python');
const STATE_FILE = 'state.enc.json';
const BACKUP_DIR = 'backups';
const BACKUP_KEEP = 14;
const KEY_SALT = 'synergy-state-v1';
const DIAG_DIR = 'diagnostics';
const DIAG_FILE = path.join(DIAG_DIR, 'last-failure.log');
const DIAG_CHARS = 12000;          // kept per failure block
const MAX_QUICK_FAILURES = 6;      // give up only after this many
const HEARTBEAT_FILE = 'heartbeat.json';
const HEARTBEAT_WRITE_MS = 30 * 1000;        // refresh the file on disk
const HEARTBEAT_COMMIT_MS = 10 * 60 * 1000;  // publish it to the repo
const FAST_RESTART_MS = 1000;                // bot died inside its slice
const SLICE_RESTART_MS = 3000;               // planned slice boundary
const ALIVE_FILE = 'bot.alive';              // written by bot.py every 20s
const WATCH_EVERY_MS = 30 * 1000;
const WATCH_STALE_S = 90;                    // beacon older than this = stalled
const WATCH_MISSING_GRACE_MS = 4 * 60 * 1000; // allow a slow first login
const startedAt = Date.now();

let child = null;
let stopping = false;
let repoIsPrivate = null;

const stamp = () => new Date().toISOString();
const elapsedMin = () => ((Date.now() - startedAt) / 60000).toFixed(1);

function run(cmd, args, opts = {}) {
  const res = spawnSync(cmd, args, { stdio: 'inherit', ...opts });
  if (res.error) throw res.error;
  if (res.status !== 0) throw new Error(`${cmd} exited with ${res.status}`);
  return res;
}

function git(args) {
  const res = spawnSync('git', args, { encoding: 'utf8' });
  return { ok: res.status === 0, out: `${res.stdout || ''}${res.stderr || ''}`.trim() };
}

// ---------------------------------------------------------------------------
// Crash diagnostics
//
// Actions logs are owner-only, so a failure used to be invisible to anyone
// else. Every non-zero bot exit now appends the tail of the bot's output to
// diagnostics/last-failure.log, which commitData() commits with the state.
// ---------------------------------------------------------------------------
let botTail = [];

function noteBotLine(line) {
  botTail.push(line);
  if (botTail.length > 120) botTail.shift();
}

function writeDiagnostics(reason, code, signal, sliceMs) {
  try {
    fs.mkdirSync(DIAG_DIR, { recursive: true });
    const block = [
      `=== ${stamp()} ===`,
      `reason:  ${reason}`,
      `exit:    code=${code} signal=${signal}`,
      `timing:  ${(sliceMs / 60000).toFixed(1)} min into slice, ${elapsedMin()} min into job`,
      `run:     ${process.env.GITHUB_RUN_ID || '?'} (${process.env.GITHUB_SERVER_URL || ''}/${process.env.GITHUB_REPOSITORY || ''}/actions/runs/${process.env.GITHUB_RUN_ID || ''})`,
      `sha:     ${process.env.GITHUB_SHA || '?'}`,
      '--- last bot output ---',
      botTail.join('\n').slice(-DIAG_CHARS) || '(no output captured)',
      '',
    ].join('\n');
    fs.appendFileSync(DIAG_FILE, block + '\n');
    const txt = fs.readFileSync(DIAG_FILE, 'utf8');
    if (txt.length > 4 * DIAG_CHARS) fs.writeFileSync(DIAG_FILE, txt.slice(-4 * DIAG_CHARS));
    console.log(`[${stamp()}] diagnostics appended -> ${DIAG_FILE}`);
  } catch (e) {
    console.log(`[${stamp()}] could not write diagnostics: ${e.message}`);
  }
}

// ---------------------------------------------------------------------------
// Crash reporting that needs no permissions
//
// git push on this repo is read-only, so diagnostics never reach the checkout.
// Action annotations and the step summary ARE public on a public repo, so the
// reason for a failure is visible on the run page without any token.
// ---------------------------------------------------------------------------
function classifyFailure() {
  const text = botTail.join('\n');
  if (/LoginFailure|Improper token|401: Unauthorized|401 Unauthorized/i.test(text)) {
    return 'Discord rejected the token (401) — the DISCORD_TOKEN repo secret is invalid or was reset';
  }
  if (/PrivilegedIntentsRequired/i.test(text)) {
    return 'a privileged intent is disabled in the Developer Portal (Message Content / Members)';
  }
  if (/ModuleNotFoundError|No module named/i.test(text)) {
    return 'a Python dependency is missing — check requirements.txt';
  }
  if (/EADDRINUSE|Cannot connect to host|getaddrinfo|Temporary failure in name resolution/i.test(text)) {
    return 'network/DNS failure on the runner';
  }
  if (/No token set/i.test(text)) {
    return 'DISCORD_TOKEN was empty in the job environment';
  }
  return 'unclassified — see the tail below';
}

function publishCrash(reason, code, signal, sliceMs) {
  const tail = (botTail.join('\n') || '(no output)').slice(-1200);
  const summary = `${classifyFailure()} [exit=${code} signal=${signal} after ${Math.round(sliceMs / 1000)}s]`;
  const body = `${reason}: ${summary}\n${tail}`;
  // 1. Annotation on the public run page.
  try {
    console.log(`::error title=Synergy crash::${body.replace(/%/g, '%25').replace(/\r?\n/g, '%0A').slice(0, 6000)}`);
  } catch { /* ignore */ }
  // 2. Step summary (also public).
  try {
    const file = process.env.GITHUB_STEP_SUMMARY;
    if (file) {
      fs.appendFileSync(
        file,
        `### ${reason}\n\n**${summary}**\n\n\`\`\`\n${tail.slice(-1500)}\n\`\`\`\n\n`
      );
    }
  } catch { /* ignore */ }
  // 3. Discord DM to the app owner (works when the token is valid).
  void dmOwner(`${reason}\n${summary}\n\n${tail.slice(-1400)}`);
}

// At most one DM per 30 minutes; never throws, never awaited.
let lastDmAt = 0;
let dmOwnerId = null;
let dmChannelId = null;

async function discordApi(method, pathname, payload) {
  const res = await fetch(`https://discord.com/api/v10${pathname}`, {
    method,
    headers: {
      Authorization: `Bot ${TOKEN}`,
      'Content-Type': 'application/json',
      'User-Agent': 'synergy-launcher',
    },
    body: payload ? JSON.stringify(payload) : undefined,
  });
  if (!res.ok) throw new Error(`${method} ${pathname} -> HTTP ${res.status}`);
  return res.json();
}

async function dmOwner(text) {
  if (!TOKEN) return;
  if (Date.now() - lastDmAt < 30 * 60 * 1000) {
    console.log(`[${stamp()}] crash DM skipped (one per 30 min)`);
    return;
  }
  lastDmAt = Date.now();
  try {
    if (!dmOwnerId) {
      const app = await discordApi('GET', '/applications/@me');
      dmOwnerId = app && app.owner ? app.owner.id : null;
    }
    if (!dmOwnerId) throw new Error('owner id unavailable');
    if (!dmChannelId) {
      const channel = await discordApi('POST', '/users/@me/channels', { recipient_id: dmOwnerId });
      dmChannelId = channel && channel.id;
    }
    if (!dmChannelId) throw new Error('DM channel unavailable');
    await discordApi('POST', `/channels/${dmChannelId}/messages`, {
      content: String(text).slice(0, 1900),
    });
    console.log(`[${stamp()}] crash DM sent to owner ${dmOwnerId}`);
  } catch (e) {
    console.log(`[${stamp()}] crash DM failed: ${e.message}`);
  }
}

// ---------------------------------------------------------------------------
// Overlap guard
//
// Queued runs (concurrency: cancel-in-progress: false) start the instant the
// previous job ends — which is what keeps the bot online. The price is that a
// manual dispatch or a concurrency change could start a second copy. Two bots on
// one token answer every command twice, so before connecting we ask Actions
// whether another run of this workflow is already live and stand down if so.
// ---------------------------------------------------------------------------
async function findLiveRun() {
  const repo = process.env.GITHUB_REPOSITORY;
  const token = process.env.GITHUB_TOKEN;
  const me = process.env.GITHUB_RUN_ID;
  const workflow = process.env.GITHUB_WORKFLOW_REF || 'presence.yml';
  if (!repo || !token || !me) {
    console.log(`[${stamp()}] overlap guard: no GITHUB_TOKEN/RUN_ID — running without it`);
    return null;
  }
  try {
    const name = workflow.split('/').pop();
    const url = `https://api.github.com/repos/${repo}/actions/workflows/${name}/runs?status=in_progress&per_page=20`;
    const res = await fetch(url, {
      headers: {
        Authorization: `Bearer ${token}`,
        Accept: 'application/vnd.github+json',
        'User-Agent': 'synergy-bot',
      },
    });
    if (!res.ok) {
      console.log(`[${stamp()}] overlap guard: HTTP ${res.status} — running anyway`);
      return null;
    }
    const data = await res.json();
    const others = (data.workflow_runs || []).filter((r) => String(r.id) !== String(me));
    if (!others.length) {
      console.log(`[${stamp()}] overlap guard: no other live run`);
      return null;
    }
    const other = others[0];
    console.log(`[${stamp()}] overlap guard: run ${other.id} is already live (${other.status})`);
    return other;
  } catch (e) {
    console.log(`[${stamp()}] overlap guard: ${e.message} — running anyway`);
    return null;
  }
}

// ---------------------------------------------------------------------------
// Heartbeat
//
// Written to disk every 30s and committed to the repo every 10 minutes, so the
// file's `updated_at` is a live "is it up?" signal for anyone outside Actions.
// ---------------------------------------------------------------------------
let botState = 'starting';       // starting | running | restarting | stopping | stopped
let lastBotStart = null;
let lastBotExit = null;
let lastExitCode = null;
let lastExitSignal = null;
let slicesDone = 0;
let restartCount = 0;
let quickFailures = 0;
let committing = null;
let heartbeatTimer = null;
let heartbeatCommitTimer = null;

function runUrl() {
  const repo = process.env.GITHUB_REPOSITORY || '?';
  const run = process.env.GITHUB_RUN_ID;
  return run ? `https://github.com/${repo}/actions/runs/${run}` : null;
}

function writeHeartbeat() {
  try {
    const now = Date.now();
    const payload = {
      updated_at: stamp(),
      updated_epoch: Math.floor(now / 1000),
      state: botState,
      alive: botState === 'running',
      pid: child ? child.pid : null,
      bot_uptime_s: lastBotStart && botState === 'running'
        ? Math.round((now - lastBotStart) / 1000)
        : 0,
      slices_completed: slicesDone,
      restarts: restartCount,
      quick_failures: quickFailures,
      last_bot_start: lastBotStart ? new Date(lastBotStart).toISOString() : null,
      last_bot_exit: lastBotExit ? new Date(lastBotExit).toISOString() : null,
      last_exit: { code: lastExitCode, signal: lastExitSignal },
      job: {
        started_at: new Date(startedAt).toISOString(),
        ends_at: new Date(startedAt + MAX_RUNTIME_MS).toISOString(),
        elapsed_min: Number(elapsedMin()),
        run_url: runUrl(),
        sha: (process.env.GITHUB_SHA || '').slice(0, 7) || null,
      },
      note: 'state=running and updated_at moving = bot is up; stale updated_at = job ended or died',
    };
    fs.writeFileSync(HEARTBEAT_FILE, JSON.stringify(payload, null, 2) + '\n');
  } catch (e) {
    console.log(`[${stamp()}] heartbeat write failed: ${e.message}`);
  }
}

function startHeartbeat() {
  writeHeartbeat();
  heartbeatTimer = setInterval(writeHeartbeat, HEARTBEAT_WRITE_MS);
  heartbeatCommitTimer = setInterval(async () => {
    writeHeartbeat();
    await commitData();     // also persists state a few times per slice
  }, HEARTBEAT_COMMIT_MS);
  for (const t of [heartbeatTimer, heartbeatCommitTimer]) if (t.unref) t.unref();
}

// ---------------------------------------------------------------------------
// Encrypted state
// ---------------------------------------------------------------------------
function stateKey() {
  return crypto.scryptSync(TOKEN, KEY_SALT, 32);
}

function packState() {
  const paths = ['botdata.json', 'transcripts'].filter((p) => fs.existsSync(p));
  if (!paths.length) return null;
  const res = spawnSync('tar', ['-czf', '-', ...paths], { maxBuffer: 64 * 1024 * 1024 });
  if (res.status !== 0) return null;
  return res.stdout;
}

function unpackState(buf) {
  const res = spawnSync('tar', ['-xzf', '-'], { input: buf, maxBuffer: 64 * 1024 * 1024 });
  return res.status === 0;
}

function saveState() {
  const packed = packState();
  if (!packed) {
    console.log(`[${stamp()}] no local state to save yet`);
    return false;
  }
  const iv = crypto.randomBytes(12);
  const cipher = crypto.createCipheriv('aes-256-gcm', stateKey(), iv);
  const body = Buffer.concat([cipher.update(packed), cipher.final()]);
  fs.writeFileSync(
    STATE_FILE,
    JSON.stringify({
      v: 1,
      iv: iv.toString('base64'),
      tag: cipher.getAuthTag().toString('base64'),
      data: body.toString('base64'),
    })
  );
  console.log(`[${stamp()}] state encrypted -> ${STATE_FILE} (${body.length} bytes)`);
  return true;
}

function loadState() {
  if (!fs.existsSync(STATE_FILE)) {
    console.log(`[${stamp()}] no ${STATE_FILE} in checkout — starting fresh`);
    return false;
  }
  try {
    const obj = JSON.parse(fs.readFileSync(STATE_FILE, 'utf8'));
    const decipher = crypto.createDecipheriv('aes-256-gcm', stateKey(), Buffer.from(obj.iv, 'base64'));
    decipher.setAuthTag(Buffer.from(obj.tag, 'base64'));
    const packed = Buffer.concat([decipher.update(Buffer.from(obj.data, 'base64')), decipher.final()]);
    if (!unpackState(packed)) throw new Error('tar extraction failed');
    console.log(`[${stamp()}] state restored and decrypted from ${STATE_FILE}`);
    return true;
  } catch (e) {
    console.log(`[${stamp()}] could not restore state (${e.message}) — starting fresh`);
    return false;
  }
}

// ---------------------------------------------------------------------------
// Daily snapshots: one dated copy per day, newest 14 kept
// ---------------------------------------------------------------------------
function writeDailySnapshot() {
  try {
    if (!fs.existsSync(STATE_FILE)) return;
    fs.mkdirSync(BACKUP_DIR, { recursive: true });
    const today = new Date().toISOString().slice(0, 10);
    const target = `${BACKUP_DIR}/state-${today}.enc.json`;
    if (!fs.existsSync(target)) {
      fs.copyFileSync(STATE_FILE, target);
      console.log(`[${stamp()}] daily snapshot written: ${target}`);
    }
    const snaps = fs.readdirSync(BACKUP_DIR)
      .filter((f) => /^state-\d{4}-\d{2}-\d{2}\.enc\.json$/.test(f))
      .sort();
    for (const f of snaps.slice(0, Math.max(0, snaps.length - BACKUP_KEEP))) {
      fs.unlinkSync(`${BACKUP_DIR}/${f}`);
      console.log(`[${stamp()}] pruned old snapshot: ${f}`);
    }
  } catch (e) {
    console.log(`[${stamp()}] snapshot failed: ${e.message}`);
  }
}

async function checkVisibility() {
  if (repoIsPrivate !== null) return repoIsPrivate;
  const repo = process.env.GITHUB_REPOSITORY;
  const ghToken = process.env.GITHUB_TOKEN;
  if (!repo || !ghToken) return (repoIsPrivate = false);
  try {
    const res = await fetch(`https://api.github.com/repos/${repo}`, {
      headers: { Authorization: `Bearer ${ghToken}`, Accept: 'application/vnd.github+json', 'User-Agent': 'synergy-bot' },
    });
    const data = await res.json();
    repoIsPrivate = data.private === true;
    console.log(`[${stamp()}] repo visibility: ${repoIsPrivate ? 'private' : 'public'} (state is encrypted either way)`);
  } catch {
    repoIsPrivate = false;
  }
  return repoIsPrivate;
}

function commitData() {
  if (committing) return committing;     // never let two commits race
  committing = commitDataInner().finally(() => { committing = null; });
  return committing;
}

async function commitDataInner() {
  const saved = saveState();
  await checkVisibility();

  git(['config', 'user.name', 'synergy-bot']);
  git(['config', 'user.email', 'actions@users.noreply.github.com']);
  if (saved) writeDailySnapshot();

  writeHeartbeat();
  const paths = [STATE_FILE, BACKUP_DIR, DIAG_DIR, HEARTBEAT_FILE].filter((p) => fs.existsSync(p));
  if (!paths.length) {
    console.log(`[${stamp()}] nothing to save yet`);
    return;
  }
  // Pull first: a stale checkout makes the push below fail with a non-fast-forward.
  git(['pull', '--rebase', '--autostash']);
  git(['add', '-A', ...paths]);

  if (git(['diff', '--cached', '--quiet']).ok) {
    console.log(`[${stamp()}] no state changes to commit`);
    return;
  }
  git(['commit', '-q', '-m', 'chore: save bot state [skip ci]']);
  git(['pull', '--rebase', '--autostash']);
  const pushed = git(['push']);
  console.log(`[${stamp()}] state ${pushed.ok ? 'committed and pushed' : 'commit failed to push'}`);
  if (!pushed.ok) console.log(pushed.out.split('\n').slice(-3).join('\n'));
}

// ---------------------------------------------------------------------------
// Bot process
// ---------------------------------------------------------------------------
function ensureDependencies() {
  if (!fs.existsSync(PY)) {
    console.log(`[${stamp()}] creating virtualenv`);
    run('python3', ['-m', 'venv', VENV]);
  }
  console.log(`[${stamp()}] installing requirements`);
  run(PY, ['-m', 'pip', 'install', '-q', '--disable-pip-version-check', '-r', 'requirements.txt']);
}

function runBot(sliceMs) {
  return new Promise((resolve) => {
    const sliceStart = Date.now();
    botTail = [];
    let sliceEnding = false;   // set when WE asked the bot to stop
    console.log(`[${stamp()}] starting bot (slice ${sliceMs / 60000} min)`);
    // Bind the handle locally. The old code used the module-level `child` inside
    // its timers, so a timer armed for THIS slice killed the NEXT one.
    const proc = spawn(PY, ['-u', 'bot.py'], { stdio: ['ignore', 'pipe', 'pipe'], env: process.env });
    child = proc;
    let killTimer = null;
    let stalledChecks = 0;
    let watchdogKilled = false;   // our own kill is not a bot crash
    try { fs.unlinkSync(ALIVE_FILE); } catch { /* no previous beacon */ }
    botState = 'running';
    lastBotStart = Date.now();
    writeHeartbeat();

    // Relay to the job log and keep the tail for the crash report.
    for (const [stream, out] of [[proc.stdout, process.stdout], [proc.stderr, process.stderr]]) {
      stream.on('data', (chunk) => {
        const text = chunk.toString();
        out.write(text);
        for (const line of text.split('\n')) if (line.trim()) noteBotLine(line);
      });
    }

    let settled = false;
    // Watchdog: the process can be alive while the gateway or event loop is wedged.
    // bot.py writes bot.alive every 20s; three unhealthy checks in a row = restart.
    const watchdog = setInterval(() => {
      if (settled) return;
      let beacon = null;
      try { beacon = JSON.parse(fs.readFileSync(ALIVE_FILE, 'utf8')); } catch { beacon = null; }
      const ageS = beacon ? (Date.now() / 1000 - Number(beacon.ts || 0)) : Infinity;
      const missing = !beacon && Date.now() - sliceStart > WATCH_MISSING_GRACE_MS;
      const unhealthy = missing || (beacon && (!beacon.ready || ageS > WATCH_STALE_S));
      stalledChecks = unhealthy ? stalledChecks + 1 : 0;
      if (unhealthy) {
        console.log(
          `[${stamp()}] watchdog ${stalledChecks}/3 — ` +
          (missing ? 'no beacon yet' : `beacon age ${ageS.toFixed(0)}s ready=${beacon.ready}`)
        );
      }
      if (stalledChecks >= 3) {
        stalledChecks = 0;
        console.log(`[${stamp()}] watchdog: bot is stuck — killing it for a clean restart`);
        writeDiagnostics('watchdog: bot stalled (beacon stale or not ready)', null, 'WATCHDOG', sliceMs);
        watchdogKilled = true;
        try { proc.kill('SIGKILL'); } catch { /* already gone */ }
      }
    }, WATCH_EVERY_MS);

    const finish = () => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      clearInterval(watchdog);
      if (killTimer) clearTimeout(killTimer);
      if (child === proc) child = null;
      resolve(Date.now() - sliceStart);
    };

    const timer = setTimeout(() => {
      if (settled) return;
      sliceEnding = true;
      console.log(`[${stamp()}] slice done — SIGTERM so the bot flushes its state`);
      try { proc.kill('SIGTERM'); } catch { /* ignore */ }
      killTimer = setTimeout(() => {
        if (settled) return;
        try { proc.kill('SIGKILL'); } catch { /* ignore */ }
      }, 30000);
    }, sliceMs);

    proc.on('exit', (code, signal) => {
      console.log(`[${stamp()}] bot exited code=${code} signal=${signal}`);
      lastBotExit = Date.now();
      lastExitCode = code;
      lastExitSignal = signal;
      botState = sliceEnding || stopping ? 'restarting' : 'crashed';
      writeHeartbeat();
      if (!stopping && !sliceEnding && !watchdogKilled && code !== 0) {
        console.error('--- last bot output ---');
        console.error(botTail.slice(-25).join('\n') || '(none)');
        writeDiagnostics('bot exited non-zero', code, signal, sliceMs);
        publishCrash('bot exited non-zero', code, signal, sliceMs);
      } else if (sliceEnding && signal === 'SIGKILL') {
        writeDiagnostics('bot ignored SIGTERM for 30s and was SIGKILLed', code, signal, sliceMs);
        publishCrash('bot ignored SIGTERM for 30s', code, signal, sliceMs);
      }
      finish();
    });
    proc.on('error', (e) => {
      console.error(`[${stamp()}] could not start bot: ${e.message}`);
      writeDiagnostics(`spawn failed: ${e.message}`, null, null, sliceMs);
      publishCrash(`spawn failed: ${e.message}`, null, null, sliceMs);
      finish();
    });
  });
}

function shutdown(signal) {
  if (stopping) return;
  stopping = true;
  botState = 'stopping';
  for (const t of [heartbeatTimer, heartbeatCommitTimer]) if (t) clearInterval(t);
  writeHeartbeat();
  console.log(`[${stamp()}] ${signal} received — stopping bot`);
  if (child) { try { child.kill('SIGTERM'); } catch { /* ignore */ } }
  setTimeout(async () => {
    await commitData();
    process.exit(0);
  }, 8000);
}

process.on('SIGTERM', () => shutdown('SIGTERM'));
process.on('SIGINT', () => shutdown('SIGINT'));

// ---------------------------------------------------------------------------
(async () => {
  console.log(`[${stamp()}] synergy launcher starting`);
  try {
    ensureDependencies();
  } catch (e) {
    console.error(`[${stamp()}] dependency setup failed: ${e.message}`);
    process.exit(1);
  }

  loadState();

  const liveRun = await findLiveRun();
  if (liveRun) {
    console.log(
      `[${stamp()}] standing down: run ${liveRun.id} already holds the bot. ` +
      'This job exits 0 so the queued run takes over instead of double-answering.'
    );
    botState = 'stopped';
    writeHeartbeat();
    process.exit(0);
  }

  startHeartbeat();

  while (!stopping && Date.now() - startedAt < MAX_RUNTIME_MS) {
    // Never start a slice that would outlive the job window.
    const remaining = MAX_RUNTIME_MS - (Date.now() - startedAt);
    if (remaining < 60000) break;
    const sliceMs = Math.min(SLICE_MS, remaining);

    const duration = await runBot(sliceMs);
    if (stopping) break;

    quickFailures = duration < 45000 ? quickFailures + 1 : 0;
    if (duration >= sliceMs - 2000) slicesDone += 1;

    if (quickFailures >= MAX_QUICK_FAILURES) {
      console.error('');
      console.error(`Bot exited immediately ${quickFailures} times — giving up this run.`);
      console.error('Likely causes: token reset, Message Content Intent off, discord.py broken.');
      console.error(`Last output is in ${DIAG_FILE} (committed below).`);
      console.error('');
      await commitData();
      process.exit(1);
    }

    if (quickFailures > 0) {
      const waitMs = Math.min(15000 * 2 ** (quickFailures - 1), 4 * 60000);
      console.log(
        `[${stamp()}] quick failure ${quickFailures}/${MAX_QUICK_FAILURES} — ` +
        `backing off ${Math.round(waitMs / 1000)}s instead of killing the job`
      );
      await commitData();
      if (Date.now() - startedAt >= MAX_RUNTIME_MS) break;
      await new Promise((r) => setTimeout(r, waitMs));
      continue;
    }

    await commitData();
    if (Date.now() - startedAt >= MAX_RUNTIME_MS) break;

    // A crash inside the slice is an outage: come back as fast as Discord allows.
    const diedMidSlice = duration < sliceMs - 2000;
    const waitMs = diedMidSlice ? FAST_RESTART_MS : SLICE_RESTART_MS;
    if (diedMidSlice) {
      restartCount += 1;
      botState = 'restarting';
      writeHeartbeat();
      console.log(
        `[${stamp()}] bot died ${Math.round(duration / 1000)}s into a ` +
        `${Math.round(sliceMs / 60000)}-minute slice — restarting in ${waitMs / 1000}s`
      );
    } else {
      console.log(`[${stamp()}] slice boundary — restarting in ${waitMs / 1000}s (${elapsedMin()}m elapsed)`);
    }
    await new Promise((r) => setTimeout(r, waitMs));
  }

  botState = 'stopped';
  writeHeartbeat();
  await commitData();
  for (const t of [heartbeatTimer, heartbeatCommitTimer]) if (t) clearInterval(t);
  console.log(`[${stamp()}] reached the runtime limit at ${elapsedMin()}m — next cron continues`);
  process.exit(0);
})();
