'use strict';
/*
 * Unit tests for the Camera Wall layout engine (computeWallLayout) and its
 * /wall route. Loads the REAL frontend/static/js/app.js source into a Node vm
 * context with the same minimal DOM shim used by test_xss_fixes.js, then
 * exercises the pure layout function directly.
 *
 * The wall must never crop or stretch camera snapshots, so every returned
 * rectangle is asserted to keep the image's aspect ratio, stay inside the
 * stage, and not overlap a neighbour. The fullscreen/UI wiring is covered by
 * the browser itself; this locks down the geometry.
 *
 * Run via tests/unit-js/run.sh (ephemeral Node container, no dependency added
 * to the shipped frontend).
 */

const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const CANDIDATE_PATHS = [
    path.join(__dirname, '..', '..', 'frontend', 'static', 'js', 'app.js'),
    path.join('/frontend', 'static', 'js', 'app.js'),
];
const APP_JS_PATH = CANDIDATE_PATHS.find((p) => fs.existsSync(p));
if (!APP_JS_PATH) {
    console.error(`FATAL: could not locate app.js in any of: ${CANDIDATE_PATHS.join(', ')}`);
    process.exit(2);
}
const appSource = fs.readFileSync(APP_JS_PATH, 'utf8');

let passed = 0;
let failed = 0;
const failures = [];

function test(name, fn) {
    try {
        fn();
        passed += 1;
        console.log(`  PASS  ${name}`);
    } catch (err) {
        failed += 1;
        failures.push({ name, err });
        console.log(`  FAIL  ${name}`);
        console.log(`        ${err.message}`);
    }
}

// --- Minimal DOM shim (identical to test_xss_fixes.js) -----------------
function makeFakeElement() {
    let raw = '';
    return {
        set textContent(v) { raw = String(v); },
        get textContent() { return raw; },
        get innerHTML() {
            return raw
                .replace(/&/g, '&amp;')
                .replace(/</g, '&lt;')
                .replace(/>/g, '&gt;');
        },
    };
}

const fakeLocalStorage = {
    _store: {},
    getItem(k) { return Object.prototype.hasOwnProperty.call(this._store, k) ? this._store[k] : null; },
    setItem(k, v) { this._store[k] = String(v); },
    removeItem(k) { delete this._store[k]; },
};

const noop = () => {};

function makeGenericElement() {
    const attrs = {};
    return {
        classList: { add: noop, remove: noop, toggle: noop, contains: () => false },
        style: {},
        setAttribute: (k, v) => { attrs[k] = String(v); },
        getAttribute: (k) => (Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null),
        removeAttribute: (k) => { delete attrs[k]; },
        addEventListener: noop,
        removeEventListener: noop,
        appendChild: noop,
        contains: () => false,
    };
}

const fakeDocument = {
    createElement: () => makeFakeElement(),
    getElementById: () => null,
    querySelector: () => makeGenericElement(),
    querySelectorAll: () => [],
    addEventListener: noop,
    removeEventListener: noop,
    body: makeGenericElement(),
    documentElement: makeGenericElement(),
};

const sandbox = {
    document: fakeDocument,
    window: {},
    localStorage: fakeLocalStorage,
    sessionStorage: fakeLocalStorage,
    navigator: { userAgent: 'node-test' },
    console,
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    fetch: () => Promise.reject(new Error('fetch not available in test shim')),
    location: { pathname: '/', search: '', href: 'http://localhost/' },
    history: { pushState: noop, replaceState: noop, back: noop },
    Image: function Image() {},
    URLSearchParams: URLSearchParams,
    matchMedia: () => ({ matches: false, addListener: noop, removeListener: noop, addEventListener: noop }),
    addEventListener: noop,
    removeEventListener: noop,
};
sandbox.window = sandbox;
sandbox.globalThis = sandbox;

vm.createContext(sandbox);

try {
    vm.runInContext(appSource, sandbox, { filename: 'app.js' });
} catch (err) {
    console.error('FATAL: could not load app.js into the test sandbox.');
    console.error(err);
    process.exit(2);
}

const computeWallLayout = sandbox.computeWallLayout;
const near = (a, b, eps = 1e-6) => Math.abs(a - b) <= eps;

function assertValidLayout(rects, aspects, W, H) {
    assert.strictEqual(rects.length, aspects.length, `expected ${aspects.length} rects, got ${rects.length}`);
    rects.forEach((r, i) => {
        assert.ok(r.width > 0 && r.height > 0, `rect ${i} has non-positive size: ${JSON.stringify(r)}`);
        assert.ok(
            near(r.width / r.height, aspects[i], 1e-6),
            `rect ${i} aspect ${r.width / r.height} != image aspect ${aspects[i]}`
        );
        assert.ok(
            r.x >= -0.01 && r.y >= -0.01 && r.x + r.width <= W + 0.01 && r.y + r.height <= H + 0.01,
            `rect ${i} is outside the stage: ${JSON.stringify(r)}`
        );
        for (let j = i + 1; j < rects.length; j++) {
            const s = rects[j];
            const overlapX = Math.min(r.x + r.width, s.x + s.width) - Math.max(r.x, s.x);
            const overlapY = Math.min(r.y + r.height, s.y + s.height) - Math.max(r.y, s.y);
            assert.ok(
                !(overlapX > 0.01 && overlapY > 0.01),
                `rects ${i} and ${j} overlap: ${JSON.stringify(r)} / ${JSON.stringify(s)}`
            );
        }
    });
}

test('returns no rectangles for empty input or zero-sized stage', () => {
    assert.strictEqual(computeWallLayout([], 1920, 1080).length, 0);
    assert.strictEqual(computeWallLayout([16 / 9], 0, 1080).length, 0);
    assert.strictEqual(computeWallLayout([16 / 9], 1920, 0).length, 0);
});

test('single snapshot fills the stage at its own aspect ratio', () => {
    const rects = computeWallLayout([16 / 9], 1920, 1080, 0);
    assert.strictEqual(rects.length, 1);
    assert.ok(near(rects[0].width, 1920) && near(rects[0].height, 1080));
    assert.ok(near(rects[0].x, 0) && near(rects[0].y, 0));
});

test('mixed aspect ratios are never cropped, stretched, or overlapped', () => {
    const aspects = [16 / 9, 1, 9 / 16, 2.35];
    assertValidLayout(computeWallLayout(aspects, 1920, 1080, 4), aspects, 1920, 1080);
});

test('portrait snapshots stay uncropped', () => {
    const aspects = [9 / 16, 9 / 16];
    assertValidLayout(computeWallLayout(aspects, 1920, 1080, 4), aspects, 1920, 1080);
});

test('two identical landscape cameras sit side by side, filling the width', () => {
    const aspects = [16 / 9, 16 / 9];
    const rects = computeWallLayout(aspects, 1920, 1080, 4);
    assertValidLayout(rects, aspects, 1920, 1080);
    assert.ok(rects[0].x < rects[1].x, 'tiles should be ordered left to right');
    assert.ok(near(rects[0].y, rects[1].y), 'tiles should share one row');
    assert.ok(
        near((rects[1].x + rects[1].width) - rects[0].x, 1920, 0.01),
        'one row should use the full stage width'
    );
});

test('large walls take the polynomial path and still produce a valid layout', () => {
    const aspects = Array.from({ length: 20 }, () => 16 / 9);
    assertValidLayout(computeWallLayout(aspects, 1920, 1080, 4), aspects, 1920, 1080);
});

test('invalid aspect ratios fall back to 16:9 instead of NaN geometry', () => {
    const rects = computeWallLayout([0, -2, NaN], 1920, 1080, 4);
    assert.strictEqual(rects.length, 3);
    rects.forEach((r) => {
        assert.ok(Number.isFinite(r.x) && Number.isFinite(r.y) && Number.isFinite(r.width) && Number.isFinite(r.height));
        assert.ok(near(r.width / r.height, 16 / 9, 1e-6));
    });
});

test('/wall routes to the wall view', () => {
    const route = sandbox.parseRoute('/wall');
    assert.strictEqual(route.view, 'wall');
});

console.log(`\n${passed} passed, ${failed} failed`);
if (failed > 0) {
    process.exit(1);
}
