import * as assert from 'node:assert/strict';
import * as fs from 'node:fs';
import * as os from 'node:os';
import * as path from 'node:path';
import test from 'node:test';
import {
  findFreePort,
  parseWorkbenchUrl,
  redactLogLine,
  resolvePythonExecutable,
} from './backend';
import {
  clampRectToDisplays,
  computeGlobalGaze,
  computePetWindowSize,
  loadWindowState,
  resizeAnchoredBottomRight,
  saveWindowState,
} from './window-state';

test('parseWorkbenchUrl extracts port, baseUrl, adminUrl, petUrl and decoded token', () => {
  const line = 'personai web: http://127.0.0.1:8765/app/#token=abc_123%2Bxyz';
  const parsed = parseWorkbenchUrl(line);
  assert.ok(parsed);
  assert.equal(parsed.port, 8765);
  assert.equal(parsed.baseUrl, 'http://127.0.0.1:8765');
  assert.equal(parsed.token, 'abc_123+xyz');
  assert.equal(parsed.workbenchUrl, 'http://127.0.0.1:8765/app/#token=abc_123%2Bxyz');
  assert.equal(parsed.adminUrl, 'http://127.0.0.1:8765/admin/#token=abc_123%2Bxyz');
  assert.equal(parsed.petUrl, 'http://127.0.0.1:8765/pet/#token=abc_123%2Bxyz');
  assert.equal(parseWorkbenchUrl('unrelated log line'), null);
});

test('redactLogLine strips token fragments and Bearer credentials', () => {
  const raw = 'personai web: http://127.0.0.1:8765/app/#token=super_secret_token_123 Authorization: Bearer tok_98765';
  const safe = redactLogLine(raw);
  assert.ok(!safe.includes('super_secret_token_123'));
  assert.ok(!safe.includes('tok_98765'));
  assert.ok(safe.includes('#token=[REDACTED]'));
  assert.ok(safe.includes('Bearer [REDACTED]'));
});

test('resolvePythonExecutable prefers env override then repo .venv', () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'personai-electron-test-'));
  try {
    const venvPy = process.platform === 'win32'
      ? path.join(tmp, '.venv', 'Scripts', 'python.exe')
      : path.join(tmp, '.venv', 'bin', 'python');
    fs.mkdirSync(path.dirname(venvPy), { recursive: true });
    fs.writeFileSync(venvPy, '');

    assert.equal(resolvePythonExecutable(tmp, {}), venvPy);
    assert.equal(
      resolvePythonExecutable(tmp, { PERSONAI_PYTHON: 'C:\\custom\\python.exe' }),
      'C:\\custom\\python.exe',
    );
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('findFreePort allocates a valid ephemeral loopback port', async () => {
  const port = await findFreePort(0);
  assert.ok(Number.isInteger(port) && port > 0 && port < 65536);
});

test('clampRectToDisplays keeps window on secondary display and recovers when monitor is unplugged', () => {
  const primary = { x: 0, y: 0, width: 1920, height: 1040 };
  const secondary150 = { x: 1920, y: 0, width: 1280, height: 720 };

  // Window dragged onto the 150% secondary monitor stays there cleanly
  const onSecond = clampRectToDisplays({ x: 2400, y: 200, width: 300, height: 420 }, [primary, secondary150]);
  assert.equal(onSecond.x, 2400);
  assert.equal(onSecond.y, 200);

  // After secondary monitor is unplugged, window clamps back inside primary workArea
  const recovered = clampRectToDisplays({ x: 2400, y: 200, width: 300, height: 420 }, [primary]);
  assert.equal(recovered.x, 1920 - 300);
  assert.equal(recovered.y, 200);
});

test('window state persists and restores pet position and scale cleanly', () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'personai-winstate-'));
  try {
    const stateFile = path.join(tmp, 'electron-window-state.json');
    const compact = computePetWindowSize(1.25, false);
    const expanded = computePetWindowSize(1.25, true);
    assert.ok(expanded.width >= compact.width && expanded.height > compact.height);

    // Expanding and collapsing chat anchors bottom-right without drifting the pet
    const base = { x: 1500, y: 600, width: compact.width, height: compact.height };
    const opened = resizeAnchoredBottomRight(base, expanded);
    assert.equal(opened.x + opened.width, base.x + base.width);
    assert.equal(opened.y + opened.height, base.y + base.height);
    const closed = resizeAnchoredBottomRight(opened, compact);
    assert.deepEqual(closed, base);

    saveWindowState(stateFile, {
      pet: { x: 420, y: 180, scale: 1.25, visible: true, passthrough: true, fullscreenHide: false },
    });
    const loaded = loadWindowState(stateFile);
    assert.deepEqual(loaded.pet, {
      x: 420,
      y: 180,
      scale: 1.25,
      visible: true,
      passthrough: true,
      fullscreenHide: false,
    });
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('computeGlobalGaze tracks cursor direction and detects sprite proximity', () => {
  const win = { x: 1600, y: 600, width: 280, height: 380 };
  // Directly over the sprite body
  const inside = computeGlobalGaze({ x: 1760, y: 760 }, win, 1.0, false);
  assert.equal(inside.insideSprite, true);
  assert.ok(Math.abs(inside.nx) < 0.2);

  // Far left (e.g. user typing in an editor on the left side of screen)
  const farLeft = computeGlobalGaze({ x: 200, y: 700 }, win, 1.0, false);
  assert.equal(farLeft.insideSprite, false);
  assert.equal(farLeft.nx, -1);
});
