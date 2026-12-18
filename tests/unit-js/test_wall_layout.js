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

test('single focused camera is fitted to the stage without cropping', () => {
    const portrait = computeWallLayout([9 / 16], 1920, 1080, 0);
    assert.strictEqual(portrait.length, 1);
    assert.ok(near(portrait[0].height, 1080));
    assert.ok(near(portrait[0].width, 1080 * 9 / 16));
    assert.ok(near(portrait[0].x, (1920 - portrait[0].width) / 2));
    assert.ok(near(portrait[0].y, 0));

    const landscape = computeWallLayout([4 / 3], 1920, 1080, 0);
    assert.strictEqual(landscape.length, 1);
    assert.ok(near(landscape[0].height, 1080));
    assert.ok(near(landscape[0].width, 1440));
    assert.ok(near(landscape[0].x, 240));
    assert.ok(near(landscape[0].y, 0));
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

test('three landscape cameras span the full width without side bars', () => {
    const aspects = [16 / 9, 16 / 9, 16 / 9];
    const rects = computeWallLayout(aspects, 1920, 1080, 4);
    assertValidLayout(rects, aspects, 1920, 1080);
    const left = Math.min(...rects.map((r) => r.x));
    const right = Math.max(...rects.map((r) => r.x + r.width));
    assert.ok(near(left, 0, 0.01), `layout should start at the left edge, got ${left}`);
    assert.ok(near(right, 1920, 0.01), `layout should reach the right edge, got ${right}`);
});

test('invalid aspect ratios fall back to 16:9 instead of NaN geometry', () => {
    const rects = computeWallLayout([0, -2, NaN], 1920, 1080, 4);
    assert.strictEqual(rects.length, 3);
    rects.forEach((r) => {
        assert.ok(Number.isFinite(r.x) && Number.isFinite(r.y) && Number.isFinite(r.width) && Number.isFinite(r.height));
        assert.ok(near(r.width / r.height, 16 / 9, 1e-6));
    });
});

test('custom layout canvas letterboxes the design proportionally, never stretches it', () => {
    const computeCanvas = sandbox.computeWallCanvas;
    const designAspect = 1920 / 810;

    // Wider-than-stage design fills the width and is centred vertically.
    const tallStage = computeCanvas(1920, 1080, designAspect);
    assert.ok(near(tallStage.width, 1920) && near(tallStage.height, 810));
    assert.ok(near(tallStage.offsetX, 0) && near(tallStage.offsetY, 135));

    // Square design on a 16:9 stage fills the height and is centred horizontally.
    const wideStage = computeCanvas(1920, 1080, 1);
    assert.ok(near(wideStage.width, 1080) && near(wideStage.height, 1080));
    assert.ok(near(wideStage.offsetX, 420) && near(wideStage.offsetY, 0));

    // Zero-sized stages produce no canvas instead of NaN geometry.
    const empty = computeCanvas(0, 1080, designAspect);
    assert.strictEqual(empty.width, 0);
    assert.strictEqual(empty.height, 0);
});

test('wall preferences normalize server/local payloads and reject junk', () => {
    const normalize = sandbox.normalizeWallPreferences;
    const parsed = normalize({
        layout: {
            mode: 'custom',
            aspect: 2,
            rects: {
                '1': { x: 0.1, y: 0.1, w: 0.4, h: 0.4 },
                '2': { x: 2, y: 0, w: 0, h: 1 },
                bad: { x: 0, y: 0, w: 0.5, h: 0.5 },
            },
        },
        options: { showLabels: false, snapGrid: false, refreshSeconds: 15, gap: 99 },
        selection: [3, 3, '4', -1, 'nope'],
    });
    assert.strictEqual(parsed.layout.mode, 'custom');
    assert.strictEqual(parsed.layout.aspect, 2);
    assert.deepStrictEqual(Object.keys(parsed.layout.rects), ['1']);
    assert.strictEqual(parsed.options.showLabels, false);
    assert.strictEqual(parsed.options.snapGrid, false);
    assert.strictEqual(parsed.options.refreshSeconds, 15);
    assert.strictEqual(parsed.options.gap, 4);
    assert.strictEqual(JSON.stringify(parsed.selection), '[3,4]');

    const fallback = normalize({ layout: null, options: null, selection: null });
    assert.strictEqual(fallback.layout.mode, 'auto');
    assert.strictEqual(JSON.stringify(fallback.layout.rects), '{}');
    assert.strictEqual(fallback.options.refreshSeconds, 5);
    assert.strictEqual(fallback.selection, null);
});

test('/wall routes to the wall view', () => {
    const route = sandbox.parseRoute('/wall');
    assert.strictEqual(route.view, 'wall');
});

test('custom layout rectangles are clamped into the stage and reject junk', () => {
    const sanitize = sandbox.sanitizeWallRect;
    assert.strictEqual(sanitize(null), null);
    assert.strictEqual(sanitize({ x: NaN, y: 0, w: 0.5, h: 0.5 }), null);
    assert.strictEqual(sanitize({ x: 0, y: 0, w: 0, h: 0.5 }), null);

    const clamped = sanitize({ x: -2, y: 3, w: 5, h: 0.25 });
    assert.ok(clamped && near(clamped.w, 1) && near(clamped.h, 0.25));
    assert.ok(near(clamped.x, 0) && near(clamped.y, 0.75));

    const shifted = sanitize({ x: 0.9, y: 0.9, w: 0.4, h: 0.3 });
    assert.ok(shifted && near(shifted.x, 0.6) && near(shifted.y, 0.7));
});

test('drag snapping pulls tile edges to targets only within the threshold', () => {
    const snapMove = sandbox.snapWallMove;
    const targets = [0, 0.5, 1];
    // Left edge is 0.01 away from 0.5; right edge / other targets are farther.
    assert.ok(near(snapMove(0.51, 0.2, targets, 0.02), 0.5));
    // Neither edge is within reach of a target.
    assert.ok(near(snapMove(0.2, 0.08, [0, 0.6, 1], 0.02), 0.2));
    // Outside the threshold nothing moves.
    assert.ok(near(snapMove(0.4, 0.2, targets, 0.02), 0.4));
});

test('resize snapping matches far edges and respects min/max bounds', () => {
    const snapResize = sandbox.snapWallResize;
    const targets = [0, 0.5, 1];
    // x=0.1, w=0.39 -> far edge 0.49 snaps to 0.5 -> w=0.4.
    assert.ok(near(snapResize(0.1, 0.39, 0.06, 0.9, targets, 0.02), 0.4));
    // A snap that would make the tile smaller than the minimum is ignored.
    assert.ok(near(snapResize(0.1, 0.08, 0.06, 0.9, [0.12], 0.05), 0.08));
    // A snap beyond the max size is ignored.
    assert.ok(near(snapResize(0.1, 0.79, 0.06, 0.8, [0.95], 0.1), 0.79));
});

console.log(`\n${passed} passed, ${failed} failed`);
if (failed > 0) {
    process.exit(1);
}
