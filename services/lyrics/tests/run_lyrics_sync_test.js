const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const html = fs.readFileSync(path.join(__dirname, "..", "static", "index.html"), "utf8");

function extractFunction(name) {
  const start = html.indexOf(`function ${name}(`);
  assert.notEqual(start, -1, `${name} was not found`);
  const bodyStart = html.indexOf("{", start);
  let depth = 0;
  for (let i = bodyStart; i < html.length; i += 1) {
    if (html[i] === "{") depth += 1;
    if (html[i] === "}" && --depth === 0) return html.slice(start, i + 1);
  }
  throw new Error(`${name} is incomplete`);
}

const sandbox = {};
vm.runInNewContext([
  extractFunction("isStaleStateTimestamp"),
  extractFunction("shouldAllowLyricRewind"),
  extractFunction("lyricIndexFor"),
].join("\n"), sandbox);

const lines = [[10, "one"], [20, "two"], [30, "three"]];
const indexFor = sandbox.lyricIndexFor;

// A small clock correction would select the previous line, but the cursor waits
// on the current line until playback catches it and then advances normally.
assert.equal(indexFor(lines, 19.5, 1, false), 1);
assert.equal(indexFor(lines, 20.0, 1, false), 1);
assert.equal(indexFor(lines, 29.9, 1, false), 1);
assert.equal(indexFor(lines, 30.0, 1, false), 2);

// An explicit rewind/seek can move backward, including before the first line.
assert.equal(indexFor(lines, 19.5, 1, true), 0);
assert.equal(indexFor(lines, 5.0, 1, true), -1);

assert.equal(sandbox.shouldAllowLyricRewind(20.3, 19.7, 5), false);
assert.equal(sandbox.shouldAllowLyricRewind(45, 12, 5), true);
assert.equal(sandbox.shouldAllowLyricRewind(20, 15, 5), true);
assert.equal(sandbox.isStaleStateTimestamp(100, 100), true);
assert.equal(sandbox.isStaleStateTimestamp(99, 100), true);
assert.equal(sandbox.isStaleStateTimestamp(101, 100), false);
assert.equal(sandbox.isStaleStateTimestamp(99, NaN), false);

class ClassList {
  constructor() { this.names = new Set(); }
  add(...names) { names.forEach((name) => this.names.add(name)); }
  remove(...names) { names.forEach((name) => this.names.delete(name)); }
  contains(name) { return this.names.has(name); }
  toggle(name, force) {
    const enabled = force === undefined ? !this.contains(name) : !!force;
    if (enabled) this.add(name); else this.remove(name);
    return enabled;
  }
}

class Element {
  constructor(id = "") {
    this.id = id;
    this.style = {};
    this.classList = new ClassList();
    this.children = [];
    this.dataset = {};
    this.offsetTop = 0;
    this.offsetHeight = 20;
    this.textContent = "";
    this._innerHTML = "";
  }
  set innerHTML(value) { this._innerHTML = value; this.children = []; }
  get innerHTML() { return this._innerHTML; }
  appendChild(child) {
    child.offsetTop = this.children.length * 20;
    this.children.push(child);
    return child;
  }
  after() {}
  setAttribute(name, value) { this.attrs = this.attrs || {}; this.attrs[name] = String(value); }
  getAttribute(name) { return (this.attrs || {})[name]; }
  removeAttribute(name) { if (this.attrs) delete this.attrs[name]; }
  closest() { return null; }
  querySelectorAll() { return []; }
}

async function runBrowserIntegration() {
  const elements = new Map();
  const getElement = (id) => {
    if (!elements.has(id)) elements.set(id, new Element(id));
    return elements.get(id);
  };
  let nowMs = 100_000;
  let responseState = null;
  let fetchImpl = async (url) => {
    const target = String(url);
    if (target === "api/state") return {ok: true, json: async () => responseState};
    throw new Error(`unexpected request: ${target}`);
  };
  const rafCallbacks = [];
  const document = {
    hidden: false,
    documentElement: new Element("html"),
    getElementById: getElement,
    createElement: () => new Element(),
    addEventListener() {},
  };
  const context = vm.createContext({
    console,
    document,
    window: {matchMedia: () => ({matches: false, addEventListener() {}})},
    location: {search: ""},
    localStorage: {getItem: () => null, setItem() {}, removeItem() {}},
    performance: {now: () => nowMs},
    requestAnimationFrame: (callback) => { rafCallbacks.push(callback); return rafCallbacks.length; },
    setTimeout: () => 1,
    clearTimeout() {},
    URLSearchParams,
    Date,
    fetch: (...args) => fetchImpl(...args),
  });

  const scriptMatch = html.match(/<script>([\s\S]*?)<\/script>/);
  assert.ok(scriptMatch, "embedded script was not found");
  const browserScript = scriptMatch[1].replace("requestAnimationFrame(tick); runPoll();", "");
  vm.runInContext(browserScript, context, {filename: "embedded-index.js"});
  const run = (code) => vm.runInContext(code, context);
  context.songLoads = [];
  context.savedOnNewSong = run("onNewSong");
  run("onNewSong=(d,generation)=>songLoads.push({title:d.title,generation})");

  run(`
    st={duration:40}; base={elapsed:18.9,at:performance.now()/1000,playing:false}; curOffset=0;
    setLyrics([[10,"one"],[20,"two"],[30,"three"]],[],false);
    curIdx=1; document.getElementById("scroll").children[1].classList.add("cur");
    tick();
  `);
  assert.equal(run("curIdx"), 1, "a small correction must hold the current line");
  assert.equal(getElement("scroll").children[1].classList.contains("cur"), true);

  run("base={elapsed:29.4,at:performance.now()/1000,playing:false}; tick();");
  assert.equal(run("curIdx"), 2, "the cursor must advance after playback catches up");

  run("allowLyricRewind=true; base={elapsed:4,at:performance.now()/1000,playing:false}; tick();");
  assert.equal(run("curIdx"), -1, "a real rewind can move before the first lyric");
  assert.equal(getElement("scroll").children.some((line) => line.classList.contains("cur")), false,
    "rewinding before the first line must remove the old highlight");

  // Manual offset changes intentionally bypass the one-way cursor guard.
  run(`
    base={elapsed:19.8,at:performance.now()/1000,playing:false}; curOffset=0; curIdx=1;
    document.getElementById("scroll").children[1].classList.add("cur");
    document.getElementById("om").onclick(); tick();
  `);
  assert.equal(run("curIdx"), 0);

  // A whole stale response is discarded, even if it belongs to another song.
  run(`
    curKey="New|Artist"; curTitle="New"; curArtist="Artist";
    st={title:"New",artist:"Artist",duration:60,playing:true};
    base={elapsed:42,at:performance.now()/1000,playing:true}; lastStateTs=101;
  `);
  responseState = {ok: true, online: true, title: "Old", artist: "Artist", duration: 60,
    elapsed: 10, playing: true, ts: 100};
  await context.poll();
  assert.equal(run("curKey"), "New|Artist");
  assert.equal(run("st.title"), "New");
  assert.equal(run("base.elapsed"), 42);

  // If visibility changes create overlapping polls, a late older response cannot
  // overwrite the newer result, including with an offline response that has no ts.
  let resolveOld;
  let resolveNew;
  let fetchCount = 0;
  fetchImpl = async (url) => {
    assert.equal(String(url), "api/state");
    return new Promise((resolve) => {
    fetchCount += 1;
    if (fetchCount === 1) resolveOld = resolve; else resolveNew = resolve;
    });
  };
  const oldPoll = context.poll();
  const newPoll = context.poll();
  resolveNew({ok: true, json: async () => ({ok: true, online: true, title: "Newest", artist: "Artist",
    duration: 60, elapsed: 8, playing: true, ts: 105})});
  await newPoll;
  resolveOld({ok: true, json: async () => ({ok: true, online: false})});
  await oldPoll;
  assert.equal(run("st.title"), "Newest");
  assert.equal(run("curKey"), "Newest|Artist");
  assert.equal(context.songLoads.filter((load) => load.title === "Newest").length, 1);

  // Going offline clears the identity as well as the lines. Resuming the same
  // recording must therefore start a new lyric generation.
  fetchImpl = async (url) => {
    assert.equal(String(url), "api/state");
    return {ok: true, json: async () => responseState};
  };
  responseState = {ok: true, online: false};
  await context.poll();
  assert.equal(run("curKey"), "");
  responseState = {ok: true, online: true, title: "Newest", artist: "Artist",
    duration: 60, elapsed: 9, playing: true, ts: 106};
  await context.poll();
  assert.equal(run("curKey"), "Newest|Artist");
  assert.equal(context.songLoads.filter((load) => load.title === "Newest").length, 2);

  // Failed state polls have to reach the screen. Before the first success the
  // placeholder still reads "waiting for playback", which looks like an idle car
  // rather than a request that never landed.
  const stateFetch = fetchImpl;

  // A non-2xx reply: a proxy error page or a rate-limit page.
  fetchImpl = async () => ({ok: false, status: 503, json: async () => ({})});
  run('st=null; stateFailures=0; document.getElementById("hint").textContent="waiting";');
  await context.poll();
  assert.match(getElement("hint").textContent, /503/,
    "a failed state poll must replace the waiting placeholder");

  // A 200 whose body is HTML - an error page or a login form - so json() rejects.
  fetchImpl = async () => ({ok: true, json: async () => {
    throw new SyntaxError("Unexpected token < in JSON at position 0");
  }});
  run('st=null; stateFailures=0; document.getElementById("hint").textContent="waiting";');
  await context.poll();
  assert.match(getElement("hint").textContent, /JSON/,
    "a non-JSON body must be reported, not swallowed");

  // With a song already on screen a single blip stays quiet: the lyrics keep
  // scrolling on the local clock and there is nothing to act on yet.
  run('st={title:"New",artist:"Artist",duration:60,playing:true}; stateFailures=0;'
    + ' document.getElementById("hint").textContent="";');
  await context.poll();
  assert.equal(getElement("hint").textContent, "",
    "one failed poll must not interrupt a song that is already playing");
  const failThreshold = run("STATE_FAIL_HINT_AFTER");
  for (let i = 1; i < failThreshold; i += 1) await context.poll();
  assert.match(getElement("hint").textContent, /JSON/,
    "repeated failures must surface even while a song is on screen");

  fetchImpl = stateFetch;
  run('stateFailures=0;');

  // Fresh small regressions re-anchor the clock but keep the lyric cursor buffered.
  nowMs = 103_000;
  run(`
    curKey="New|Artist"; st={title:"New",artist:"Artist",duration:60,playing:true};
    base={elapsed:20,at:100,playing:true}; lastStateTs=101; curOffset=0;
    setLyrics([[10,"one"],[23,"two"],[30,"three"]],[],false);
    curIdx=1; document.getElementById("scroll").children[1].classList.add("cur");
  `);
  responseState = {ok: true, online: true, title: "New", artist: "Artist", duration: 60,
    elapsed: 22, playing: true, ts: 107};
  await context.poll();
  assert.equal(run("base.elapsed"), 22, "fresh elapsed must still calibrate the clock");
  run("tick()");
  assert.equal(run("curIdx"), 1, "fresh clock jitter must not move to the prior line");

  nowMs = 103_100;
  responseState = {ok: true, online: true, title: "New", artist: "Artist", duration: 60,
    elapsed: 22, playing: false, ts: 108};
  await context.poll();
  assert.equal(run("allowLyricRewind"), false, "pausing must not bypass the jitter buffer");
  run("tick()");
  assert.equal(run("curIdx"), 1);

  responseState = {ok: true, online: true, title: "New", artist: "Artist", duration: 60,
    elapsed: 5, playing: false, ts: 109};
  await context.poll();
  assert.equal(run("allowLyricRewind"), true, "a large backward seek must allow relocation");
  run("tick()");
  assert.equal(run("curIdx"), -1);

  // A slow lyric response for the previous song cannot overwrite the newer one.
  run("onNewSong=savedOnNewSong");
  let resolveFirstLyrics;
  let resolveSecondLyrics;
  let lyricFetchCount = 0;
  fetchImpl = async (url) => {
    assert.ok(String(url).startsWith("api/lyrics?"));
    return new Promise((resolve) => {
      lyricFetchCount += 1;
      if (lyricFetchCount === 1) resolveFirstLyrics = resolve;
      else resolveSecondLyrics = resolve;
    });
  };
  run(`
    curKey="First|Artist"; curTitle="First"; curArtist="Artist"; curSource="auto";
    st={title:"First",artist:"Artist",duration:60,playing:true};
  `);
  const firstLyrics = context.loadLyrics();
  run(`
    curKey="Second|Artist"; curTitle="Second"; curArtist="Artist"; curSource="auto";
    st={title:"Second",artist:"Artist",duration:60,playing:true}; songGeneration+=1;
  `);
  const secondLyrics = context.loadLyrics();
  resolveSecondLyrics({ok: true, json: async () => ({
    ok: true, found: true, source: "lrclib",
    lines: [[1, "second one"], [2, "second two"], [3, "second three"], [4, "second four"]],
  })});
  await secondLyrics;
  resolveFirstLyrics({ok: true, json: async () => ({
    ok: true, found: true, source: "lrclib",
    lines: [[1, "first one"], [2, "first two"], [3, "first three"], [4, "first four"]],
  })});
  await firstLyrics;
  assert.equal(run("lyrics[0][1]"), "second one");

  // A slow candidate response for the previous song cannot repopulate the
  // source picker after a newer song has already loaded its candidates.
  let resolveFirstCandidates;
  let resolveSecondCandidates;
  let candidateFetchCount = 0;
  fetchImpl = async (url) => {
    assert.ok(String(url).startsWith("api/candidates?"));
    return new Promise((resolve) => {
      candidateFetchCount += 1;
      if (candidateFetchCount === 1) resolveFirstCandidates = resolve;
      else resolveSecondCandidates = resolve;
    });
  };
  run(`
    curKey="First|Artist"; curTitle="First"; curArtist="Artist";
    st={title:"First",artist:"Artist",duration:60}; candidates=[]; candLoaded=false; candLoading=false;
  `);
  const firstCandidates = context.loadCandidates();
  run(`
    curKey="Second|Artist"; curTitle="Second"; curArtist="Artist";
    st={title:"Second",artist:"Artist",duration:60}; songGeneration+=1;
  `);
  const secondCandidates = context.loadCandidates();
  resolveSecondCandidates({ok: true, json: async () => ({
    ok: true,
    candidates: [{id: "lrclib:second", source: "lrclib", title: "Second", artist: "Artist"}],
  })});
  await secondCandidates;
  resolveFirstCandidates({ok: true, json: async () => ({
    ok: true,
    candidates: [{id: "lrclib:first", source: "lrclib", title: "First", artist: "Artist"}],
  })});
  await firstCandidates;
  assert.equal(run("candidates[0].title"), "Second");

  // Translation requests are tied to the lyric generation as well. A late
  // translation for the prior song must not be applied to the current lines.
  let resolveFirstTranslation;
  let resolveSecondTranslation;
  let translationFetchCount = 0;
  fetchImpl = async (url) => {
    assert.equal(String(url), "api/translate");
    return new Promise((resolve) => {
      translationFetchCount += 1;
      if (translationFetchCount === 1) resolveFirstTranslation = resolve;
      else resolveSecondTranslation = resolve;
    });
  };
  run(`
    curKey="First|Artist"; curTitle="First"; curArtist="Artist"; songGeneration+=1; showTrans=true;
    setLyrics([[1,"first one"],[2,"first two"],[3,"first three"],[4,"first four"]],[],true);
  `);
  const firstTranslation = context.loadTranslations();
  run(`
    curKey="Second|Artist"; curTitle="Second"; curArtist="Artist"; songGeneration+=1;
    setLyrics([[1,"second one"],[2,"second two"],[3,"second three"],[4,"second four"]],[],true);
  `);
  const secondTranslation = context.loadTranslations();
  resolveSecondTranslation({ok: true, json: async () => ({
    ok: true, trans: ["second translated", "two", "three", "four"],
  })});
  await secondTranslation;
  resolveFirstTranslation({ok: true, json: async () => ({
    ok: true, trans: ["first translated", "two", "three", "four"],
  })});
  await firstTranslation;
  assert.equal(run("translations[0]"), "second translated");
  assert.equal(run("transKey"), "Second|Artist");
  assert.equal(getElement("trbtn").textContent, run('t("bar.translate")'));

  // Mock mode must not depend on a backend lyric miss to reveal its synthetic
  // lines; loadLyrics exits through the in-browser demo path.
  let mockRendered = null;
  const mockElement = {textContent: ""};
  const mockSandbox = {
    MOCK: true,
    MOCK_LINES: [[1, "demo one"], [2, "demo two"]],
    MOCK_DURATION: 20,
    lyricRequestId: 0,
    curKey: "Demo|Artist",
    curTitle: "Demo",
    curArtist: "Artist",
    curSource: "auto",
    st: {duration: 20},
    songDuration() { return 20; },
    lyricInfo: {},
    showTrans: false,
    updateInfo() {},
    setLyrics(lines) { mockRendered = lines; },
    loadTranslations() {},
    $() { return mockElement; },
    Math,
    URLSearchParams,
  };
  vm.runInNewContext("async " + extractFunction("loadLyrics"), mockSandbox);
  await mockSandbox.loadLyrics();
  assert.deepEqual(mockRendered, mockSandbox.MOCK_LINES);

  console.log("lyrics sync browser integration tests passed");
}

// One simulated hour of 180 s songs: count /api/state calls each read mode makes.
async function countStateCalls(mode, opts = {}) {
  const elements = new Map();
  const getElement = (id) => {
    if (!elements.has(id)) elements.set(id, new Element(id));
    return elements.get(id);
  };
  let nowMs = 0, calls = 0, timerId = 0;
  let timers = [];
  const songState = () => {
    const t = nowMs / 1000, dur = opts.dur || 180, i = Math.floor(t / dur);
    if (opts.signedOut) return {ok: false, error: "not_signed_in", updated: 0};
    if (opts.asleep) return {ok: true, online: false, ts: t + 1, calls: {today: calls, hour: calls, cap: 120}};
    return {ok: true, online: true, playing: !opts.paused, status: opts.paused ? "Paused" : "Playing", title: "Song " + i, artist: "A",
            elapsed: t - i * dur, duration: dur, ts: t + 1, calls: {today: calls, hour: calls, cap: 120, month: calls, month_cap: 4000, month_left: 4000 - calls}};
  };
  const context = vm.createContext({
    console,
    document: {hidden: !!opts.hidden, documentElement: new Element("html"), getElementById: getElement,
               createElement: () => new Element(), addEventListener() {}},
    window: {matchMedia: () => ({matches: false, addEventListener() {}})},
    location: {search: "", href: "http://car.example/lyrics/"},
    localStorage: {getItem: (k) => (k === "tesla-hub:mode" ? (opts.saved === undefined ? mode : opts.saved) : null),
                   setItem: (k, v) => { if (opts.store) opts.store[k] = v; }, removeItem() {}},
    performance: {now: () => nowMs},
    requestAnimationFrame: () => 1,
    setTimeout: (fn, ms) => { timers.push({fn, at: nowMs + ms, id: ++timerId}); return timerId; },
    clearTimeout: (id) => { timers = timers.filter((t) => t.id !== id); },
    URLSearchParams,
    URL,
    setInterval: () => 1,
    clearInterval() {},
    Date,
    fetch: async (url) => {
      if (String(url) === "api/state") {
        calls += 1;
        const s = songState();
        if (opts.skipAt !== undefined && nowMs >= opts.skipAt * 1000) Object.assign(s, {title: "Skipped to", elapsed: nowMs / 1000 - opts.skipAt});
        if (opts.reads) opts.reads.push({at: nowMs / 1000, title: s.title, context});
        return {ok: true, json: async () => s};
      }
      if (String(url) === "api/link/start") return {ok: true, json: async () => ({ok: true, lid: "abc123xyz", code: "AB12", ttl: 600})};
      return {ok: true, json: async () => ({})};
    },
  });
  const script = html.match(/<script>([\s\S]*?)<\/script>/)[1].replace("requestAnimationFrame(tick); runPoll();", "");
  vm.runInContext(script, context);
  if (opts.result) opts.result.mode = vm.runInContext("mode", context);   // the mode the page restored on open
  if (opts.result) opts.result.sync = getElement("syncbtn").style.display;
  if (opts.click) { vm.runInContext('document.getElementById("modebtn").onclick()', context); return calls; }
  vm.runInContext("onNewSong=()=>{}", context);
  await vm.runInContext("runPoll()", context);
  for (;;) {
    timers.sort((a, b) => a.at - b.at);
    const next = timers.shift();
    if (!next || next.at > 3600_000) break;
    nowMs = next.at;
    await next.fn();
  }
  if (mode === "manual") {           // the 同步 button is exactly one more call
    await vm.runInContext('document.getElementById("syncbtn").onclick(); new Promise(r=>r())', context);
  }
  if (opts.signedOut) {
    await new Promise((r) => setImmediate(r));
    assert.equal(elements.get("signin").style.display, "flex", "QR panel shown when the car is not signed in");
    assert.match(elements.get("signin").innerHTML, /api\/qr\.svg\?u=/);
    assert.match(elements.get("signin").innerHTML, /AB12/, "the code to type on the phone is shown");
  }
  return calls;
}

// Auto timing: one sync read per song, one check at max(15 s, 15%), then the end read at +2 s.
async function runAutoTimingTests() {
  const four = [];
  assert.equal(await countStateCalls("songend", {dur: 240, reads: four}), 30, "4 min songs: exactly two reads per song");
  assert.deepEqual(four.slice(0, 6).map((r) => r.at), [0, 36, 242, 276, 482, 516]);
  for (let i = 0; i < 15; i++) assert.equal(four.filter((r) => r.title === "Song " + i).length, 2, "Song " + i);

  const short = [];
  await countStateCalls("songend", {dur: 20, reads: short});
  assert.deepEqual(short.slice(0, 3).map((r) => r.at), [0, 15, 22], "20 s song: no check before 15 s");

  const skip = [];
  await countStateCalls("songend", {dur: 240, skipAt: 12, reads: skip});   // skipped at 5 %
  assert.deepEqual(skip.slice(0, 2).map((r) => [r.at, r.title]), [[0, "Song 0"], [36, "Skipped to"]]);
  const run = (code) => vm.runInContext(code, skip[0].context);
  assert.equal(run("curTitle"), "Skipped to");

  // Same-song seek seen by the check: the clock follows the car.
  run("verifyDone=false; performance.now=()=>0; st={duration:240}; base={elapsed:8,at:0,playing:true}");
  assert.equal(run("nextDelay()"), 28000, "check at 15 %");
  run("base={elapsed:30,at:0,playing:true}");
  assert.equal(run("nextDelay()"), 15000, "just before the 15 % mark: the floor applies");
  run("base={elapsed:40,at:0,playing:true}");
  assert.equal(run("nextDelay()"), 202000, "past 15 %: only the end read");
  run("st={duration:12}; base={elapsed:1,at:0,playing:true}");
  assert.equal(run("nextDelay()"), 13000, "song ends before the floor: the end read, not a later check");
  console.log("auto timing tests passed");
}

async function runModeCallCounts() {
  const manual = await countStateCalls("manual");
  const songEnd = await countStateCalls("songend");
  const live = await countStateCalls("live");
  assert.equal(manual, 2, "manual: page load + one 同步 press");
  assert.ok(songEnd >= 40 && songEnd <= 44, `songend made ${songEnd} calls for 20 songs (2 each: one check, one at the end)`);
  assert.equal(await countStateCalls("songend", {paused: true}), 1, "paused: the first read only, then silence");
  assert.equal(await countStateCalls("songend", {asleep: true}), 1, "asleep: the first read only, then silence");
  assert.equal(await countStateCalls("songend", {signedOut: true}), 1, "signed out: QR, no Tesla reads");
  assert.equal(await countStateCalls("songend", {hidden: true}), 1, "page hidden: the first read only, then silence");
  assert.ok(live > 1000, `live made only ${live} calls`);
  assert.equal(await countStateCalls("bogus"), songEnd, "unknown mode falls back to songend");
  // The last chosen mode is kept across opens; 自动 only when nothing (or junk) is saved; 同步 only in 手动.
  for (const [saved, want, sync] of [["manual", "manual", ""], ["live", "live", "none"], ["songend", "songend", "none"],
                                     [null, "songend", "none"], ["bogus", "songend", "none"]]) {
    const result = {};
    await countStateCalls("songend", {saved, result});
    assert.equal(result.mode, want, `saved ${saved} -> opens in ${want}`);
    assert.equal(result.sync, sync, `同步 shown only in 手动 (saved ${saved})`);
  }
  const store = {};
  await countStateCalls("songend", {saved: null, store, click: true});
  assert.equal(store["tesla-hub:mode"], "manual", "tapping the mode button saves the new mode");
  console.log(`mode call counts per hour: manual=${manual} songend=${songEnd} live=${live}`);
  assert.ok(songEnd * 30 <= 1500, "one hour a day stays far below the 4000 monthly limit");
}

// A page context whose document knows the static nodes marked for translation (data-i18n*, data-lang),
// so the language switch, the menu and the search-to-main-screen flow can be driven end to end.
function makeUiPage({stored = null, navigatorLang, routes}) {
  const elements = new Map();
  const getElement = (id) => {
    if (!elements.has(id)) elements.set(id, new Element(id));
    return elements.get(id);
  };
  const marked = [];
  const camel = (name) => name.replace(/^data-/, "").replace(/-(\w)/g, (m, c) => c.toUpperCase());
  for (const tag of html.matchAll(/<[a-z]+\s([^>]*\bdata-(?:i18n|lang)[^>]*)>/g)) {
    const attrs = Object.fromEntries([...tag[1].matchAll(/([\w-]+)="([^"]*)"/g)].map((m) => [m[1], m[2]]));
    const el = attrs.id ? getElement(attrs.id) : new Element();
    for (const [k, v] of Object.entries(attrs)) if (k.startsWith("data-")) el.dataset[camel(k)] = v;
    marked.push(el);
  }
  const store = {};
  if (stored) store["tesla-hub:lang"] = stored;
  const calls = [];
  let nowMs = 50_000;
  const document = {
    hidden: false,
    title: "",
    documentElement: new Element("html"),
    getElementById: getElement,
    createElement: () => new Element(),
    addEventListener() {},
    querySelectorAll: (sel) => marked.filter((el) => sel.split(",").some((one) => {
      const m = one.trim().match(/^\[([\w-]+)\]$/);
      return m && camel(m[1]) in el.dataset;
    })),
  };
  const globals = {
    console, document,
    window: {matchMedia: () => ({matches: false, addEventListener() {}})},
    location: {search: "", href: "http://car.example/lyrics/", reload() {}},
    localStorage: {getItem: (k) => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); }, removeItem: (k) => { delete store[k]; }},
    performance: {now: () => nowMs},
    requestAnimationFrame: () => 1,
    setTimeout: () => 1, clearTimeout() {}, setInterval: () => 1, clearInterval() {},
    URLSearchParams, URL, Date,
    fetch: async (url) => {
      const target = String(url).split("?")[0];
      calls.push(target);
      const body = routes[target] ? routes[target](String(url)) : {};
      return {ok: true, status: 200, json: async () => body};
    },
  };
  if (navigatorLang) globals.navigator = {language: navigatorLang};
  const context = vm.createContext(globals);
  const script = html.match(/<script>([\s\S]*?)<\/script>/)[1].replace("requestAnimationFrame(tick); runPoll();", "");
  vm.runInContext(script, context);
  return {
    run: (code) => vm.runInContext(code, context), context, el: getElement, store, calls,
    advance: (ms) => { nowMs += ms; },
  };
}

const settle = () => new Promise((r) => setImmediate(r));
const CJK = /[㐀-鿿]/;

async function runLanguageTests() {
  // Dictionary: the same keys in both languages; English never contains Chinese and Chinese never
  // contains English words (apart from product names), so no "English · 中文" pairs anywhere.
  const page = makeUiPage({routes: {}});
  const dict = page.run("I18N");
  assert.deepEqual(Object.keys(dict.zh).sort(), Object.keys(dict.en).sort(), "en and zh have the same keys");
  for (const [k, v] of Object.entries(dict.en)) if (k !== "lang.zh") assert.ok(!CJK.test(v), `en ${k} has Chinese: ${v}`);
  for (const [k, v] of Object.entries(dict.zh)) {
    if (k === "lang.en") continue;
    assert.ok(!/[A-Za-z]{2,}/.test(v.replace(/\bTesla Browser Lyrics\b|\b(Tesla|API)\b|\{\w+\}/g, "")), `zh ${k} has English: ${v}`);
  }
  assert.ok(!/<[^>]*>[^<]*[A-Za-z]{3,}[^<]*·[^<]*[㐀-鿿]/.test(html.replace(/<script>[\s\S]*<\/script>/, "")),
    "no mixed 'English · 中文' labels in the markup");

  // Default: English unless the browser is Chinese; a stored choice wins.
  assert.equal(page.run("lang"), "en");
  assert.equal(page.context.document.documentElement.lang, "en");
  assert.equal(makeUiPage({navigatorLang: "zh-CN", routes: {}}).run("lang"), "zh");
  assert.equal(makeUiPage({navigatorLang: "zh-CN", stored: "en", routes: {}}).run("lang"), "en");

  const bar = ["homelbl", "infobtn", "srcbtn", "modebtn", "syncbtn", "skipnote", "finelbl", "calls"];
  const ariaIds = ["home", "rmbtn", "modebtn", "srchbtn", "om", "op", "srestart"];
  page.run("lastCalls={month:3,month_cap:4000,month_left:3997}; renderCalls();");
  const en = Object.fromEntries(bar.map((id) => [id, page.el(id).textContent]));
  assert.deepEqual(en, {homelbl: "Menu", infobtn: "Lyrics info", srcbtn: "Lyric sources", modebtn: "Auto", syncbtn: "Sync",
    skipnote: "After a song change or skip, tap Sync", finelbl: "Fine-tune", calls: "API this month 3/4000 · 3997 left"});
  for (const id of ariaIds) assert.ok(page.el(id).getAttribute("aria-label") && !CJK.test(page.el(id).getAttribute("aria-label")), `${id} aria-label in English`);

  // Switching from the menu: stored, <html lang> set, every bottom-bar label in Chinese only, no reload.
  page.run('document.getElementById("menupanel").onclick({target:{closest:()=>document.getElementById("lang-zh")}})');
  assert.equal(page.store["tesla-hub:lang"], "zh");
  assert.equal(page.context.document.documentElement.lang, "zh-CN");
  const zh = Object.fromEntries(bar.map((id) => [id, page.el(id).textContent]));
  assert.deepEqual(zh, {homelbl: "菜单", infobtn: "歌词信息", srcbtn: "可选歌词源", modebtn: "自动", syncbtn: "同步",
    skipnote: "换歌或快进后按同步", finelbl: "微调", calls: "API 本月 3/4000 · 剩 3997"});
  for (const v of Object.values(zh)) assert.ok(!/[A-Za-z]{2,}/.test(v.replace(/\bAPI\b/, "")), `mixed label in zh: ${v}`);
  for (const id of ariaIds) assert.ok(!/[A-Za-z]{2,}/.test(page.el(id).getAttribute("aria-label")), `${id} aria-label in Chinese`);
  assert.equal(page.el("lang-zh").classList.contains("on"), true, "the current language is marked");
  assert.equal(page.el("lang-en").classList.contains("on"), false);
  page.run('document.getElementById("modebtn").onclick()');
  assert.equal(page.el("modebtn").textContent, "手动");
  page.run('setLang("en")');
  assert.equal(page.store["tesla-hub:lang"], "en");
  assert.equal(page.el("modebtn").textContent, "Manual");
  assert.equal(page.el("infobtn").textContent, "Lyrics info");
  for (const id of bar) assert.ok(!CJK.test(page.el(id).textContent), `${id} back in English`);
  console.log("language tests passed");
}

async function runSearchAndMenuTests() {
  let me = {ok: true, signed_in: false, has_car: false};
  let state = {ok: false, error: "not_signed_in"};
  const page = makeUiPage({routes: {
    "api/state": () => state,
    "api/me": () => me,
    "api/link/start": () => ({ok: true, lid: "lid123", code: "WXYZ", ttl: 1800}),
    "api/search/lyrics": () => ({ok: true, found: true, source: "lrclib", lines: [[0, "line one"], [2, "line two"], [4, "line three"]]}),
  }});
  const {run, el} = page;

  // No Tesla linked: step 2 QR, and the link is renewed after 4 minutes (PIN-free use lasts 5).
  await page.context.poll(); await settle();
  assert.equal(el("signin").style.display, "flex");
  assert.match(el("signin").innerHTML, /WXYZ/);
  assert.match(el("signin").innerHTML, /Step 2 of 2: Connect your Tesla/);
  const left = run("linkUntil") - Date.now();
  assert.ok(left <= 4 * 60 * 1000 && left > 3.9 * 60 * 1000, `link renewed after 4 minutes, not ${left} ms`);

  // Menu without a Tesla: "Not signed in to Tesla" and "Connect Tesla"; no Switch car / Sign out.
  await run("refreshMe()");
  assert.equal(el("connect").style.display, "", "Connect Tesla shown when no Tesla is linked");
  assert.equal(el("acctrow").style.display, "none");
  assert.equal(el("acctcar").textContent, "Not signed in to Tesla");

  // Bilibili item: LYRICS_BILI_URL empty -> greyed-out WIP item, no href, aria-disabled, hint; in both languages.
  const bili = () => ({label: el("bililbl").textContent, hint: el("bilihint").textContent, hintHidden: el("bilihint").hidden,
    href: el("gobili").getAttribute("href"), disabled: el("gobili").getAttribute("aria-disabled"), title: el("gobili").getAttribute("title")});
  assert.deepEqual(bili(), {label: "Bilibili (WIP)", hint: "Future feature, not set up", hintHidden: false,
    href: undefined, disabled: "true", title: "Future feature, not set up"});
  run('setLang("zh")');
  assert.deepEqual(bili(), {label: "哔哩哔哩（开发中）", hint: "未来功能，尚未设置", hintHidden: false,
    href: undefined, disabled: "true", title: "未来功能，尚未设置"});
  run('setLang("en")');
  // Set -> a normal same-tab link, no WIP label or hint; a bad value from a broken server stays greyed out.
  me = {...me, bili_url: "https://bili.car.example.com/"};
  await run("refreshMe()");
  assert.deepEqual(bili(), {label: "Bilibili", hint: "", hintHidden: true,
    href: "https://bili.car.example.com/", disabled: undefined, title: undefined});
  assert.equal(el("gobili").getAttribute("target"), undefined, "same tab");
  run('setLang("zh")');
  assert.equal(el("bililbl").textContent, "哔哩哔哩");
  assert.equal(el("gobili").getAttribute("href"), "https://bili.car.example.com/");
  run('setLang("en")');
  me = {...me, bili_url: "javascript:alert(1)"};
  await run("refreshMe()");
  assert.equal(el("gobili").getAttribute("href"), undefined);
  assert.equal(el("gobili").getAttribute("aria-disabled"), "true");
  me = {ok: true, signed_in: false, has_car: false};
  await run("refreshMe()");

  // A picked search result closes the overlay and plays on the main screen, in place of the QR.
  el("srchovl").hidden = false;
  await page.context.searchPick({title: "Song", artist: "Band", id: "lrclib:1", duration: 200});
  assert.equal(el("srchovl").hidden, true, "overlay hidden after a pick");
  assert.deepEqual(el("scroll").children.map((c) => c.children[0].textContent), ["line one", "line two", "line three"]);
  assert.equal(el("signin").style.display, "none", "the lyric replaces the step 2 QR");
  assert.equal(el("hint").style.display, "none");
  assert.equal(el("sctl").hidden, false, "Play/Pause, restart and back-to-list are reachable");
  assert.equal(el("stitle").textContent, "Song · Band");
  assert.equal(el("splay").textContent, "Play");

  // Local timer: Play, run 2.5 s -> line two; restart -> line one. Tesla polling does not touch it.
  el("splay").onclick();
  assert.equal(el("splay").textContent, "Pause");
  page.advance(2500); run("tick()");
  assert.equal(run("curIdx"), 1);
  assert.equal(el("stime").textContent, "0:02");
  state = {ok: true, online: true, playing: true, title: "Car song", artist: "X", duration: 100, elapsed: 50, ts: 999};
  const before = page.calls.filter((c) => c === "api/state").length;
  await page.context.runPoll();
  assert.equal(page.calls.filter((c) => c === "api/state").length, before, "no Tesla reads while a searched lyric plays");
  assert.equal(run("lyrics[0][1]"), "line one");
  assert.equal(run("nextDelay()"), null);
  el("srestart").onclick(); run("tick()");
  assert.equal(run("curIdx"), 0, "restart goes back to the first line");
  el("slist").onclick();
  assert.equal(el("srchovl").hidden, false, "back to the result list");
  run("closeSearchOverlay()");

  // Connect Tesla from the menu stops the searched lyric and brings back the step 2 QR.
  run('document.getElementById("menupanel").onclick({target:{closest:()=>document.getElementById("connect")}})');
  await settle();
  assert.equal(run("srch"), null);
  assert.equal(el("sctl").hidden, true);
  assert.equal(el("signin").style.display, "flex");
  assert.match(el("signin").innerHTML, /WXYZ/);

  // Language change redraws the step 2 texts with the same code (no new link).
  el("signin").querySelector = () => ({});
  const starts = page.calls.filter((c) => c === "api/link/start").length;
  run('setLang("zh")');
  assert.match(el("signin").innerHTML, /第 2 步（共 2 步）：连接 Tesla/);
  assert.ok(!/Connect your Tesla/.test(el("signin").innerHTML));
  assert.equal(page.calls.filter((c) => c === "api/link/start").length, starts);
  run('setLang("en")');

  // Tesla linked: the account block (status, Switch car, Sign out), no Connect Tesla.
  me = {ok: true, signed_in: true, has_car: true, car: "Model 3", tail: "1234"};
  await run("refreshMe()");
  assert.equal(el("connect").style.display, "none");
  assert.equal(el("acctrow").style.display, "");
  assert.deepEqual(el("acctcar").children.map((c) => [c.className, c.textContent]),
    [["cl", "Connected: "], ["cn", "Model 3"], ["ct", " …1234"]]);

  // Close on a linked screen hands back to the car.
  await page.context.searchPick({title: "Song", artist: "Band", id: "lrclib:1", duration: 200});
  state = {ok: true, online: true, playing: true, title: "Car song", artist: "X", duration: 100, elapsed: 50, ts: 1000};
  run("onNewSong=()=>{}");
  el("sclose").onclick(); await settle();
  assert.equal(run("srch"), null);
  assert.equal(run("curKey"), "Car song|X", "polling resumes after closing the searched lyric");
  console.log("search and menu tests passed");
}

// Car test 1 (CAR-FIX-1.md): alignment, SVG icons, search fields, fine-tune, lyric sources while searching.
async function runCarFixTests() {
  // 2. No button draws a symbol glyph the car's font may lack: arrows, misc symbols, dingbats, emoji, U+2212.
  for (const name of ["index.html", "search.html", "phone.html", "login.html"]) {
    const page = fs.readFileSync(path.join(__dirname, "..", "static", name), "utf8");
    const bad = [...page].filter((ch) => {
      const c = ch.codePointAt(0);
      // U+266A is the note shown on an empty lyric line (text, not a button), kept as before.
      return c === 0x2212 || (c >= 0x2190 && c <= 0x2bff && c !== 0x266a) || c >= 0x1f000;
    });
    assert.deepEqual(bad, [], `${name} has symbol glyphs: ${bad.join(" ")}`);
  }

  let state = {ok: true, online: true, playing: true, title: "Car song", artist: "X", duration: 100, elapsed: 10, ts: 1};
  const lyricCalls = [];
  const page = makeUiPage({routes: {
    "api/state": () => state,
    "api/me": () => ({ok: true, signed_in: true, has_car: true, car: "Model 3", tail: "1234"}),
    "api/lyrics": (url) => {
      lyricCalls.push(new URL(url, "http://x/").searchParams);
      return {ok: true, found: true, source: "netease:9", lines: [[5, "car a"], [11, "car b"], [14, "car c"], [20, "car d"]]};
    },
    "api/candidates": () => ({ok: true, candidates: [
      {id: "netease:9", source: "netease", title: "Song", artist: "Band", album: "A", duration: 200, score: 90},
      {id: "lrclib:1", source: "lrclib", title: "Song", artist: "Band", album: "A", duration: 200, score: 80}]}),
    "api/search/lyrics": () => ({ok: true, found: true, source: "lrclib", lines: [[0, "line one"], [2, "line two"], [4, "line three"]]}),
  }});
  const {run, el, store} = page;

  // 1. Alignment: default left (as before); the menu buttons set it, mark it and store it.
  assert.equal(el("lyrics").dataset.align, "left");
  assert.equal(el("align-left").getAttribute("aria-pressed"), "true");
  assert.equal(el("align-center").getAttribute("title"), "Align center");
  run('document.getElementById("menupanel").onclick({target:{closest:()=>document.getElementById("align-center")}})');
  assert.equal(el("lyrics").dataset.align, "center");
  assert.equal(store["tesla-hub:align"], "center");
  assert.equal(el("align-center").classList.contains("on"), true);
  assert.equal(el("align-left").classList.contains("on"), false);
  run('setLang("zh")');
  assert.equal(el("align-right").getAttribute("aria-label"), "右对齐");
  assert.equal(el("align-right").getAttribute("title"), "右对齐");
  assert.equal(el("alignlbl").textContent, "歌词对齐");
  run('setLang("en")');
  run('setAlign("diagonal")');
  assert.equal(store["tesla-hub:align"], "center", "an unknown value is ignored");

  // 4a. Car lyric: at 10.0 s (+0.6 s lead) line "car a"; fine-tune +3 s (6 taps) -> 13.6 s -> "car b".
  await page.context.poll(); await settle(); await settle();
  run("tick()");
  assert.equal(run("lyrics[curIdx][1]"), "car a");
  for (let i = 0; i < 6; i += 1) el("op").onclick();
  assert.equal(el("off").textContent, "+3.0s", "the display shows the offset in use");
  run("tick()");
  assert.equal(run("lyrics[curIdx][1]"), "car b", "+3 s shows a later line now");
  assert.equal(JSON.parse(store['tesla-nowplaying:prefs:v1:car song|x']).offset, -3, "saved per song");
  for (let i = 0; i < 6; i += 1) el("om").onclick();
  run("tick()");
  assert.equal(run("lyrics[curIdx][1]"), "car a", "back to 0 s rewinds to the earlier line");

  // Reset: +60 s -> one tap -> 0.0s, the earlier line is back and the saved offset is cleared.
  const reset = () => {
    for (let i = 0; i < 250; i += 1) el("op").onclick();   // clamped at +60 s
    assert.equal(el("off").textContent, "+60.0s");
    assert.equal(run("readLocalPref(curTitle,curArtist).offset"), -60, "60 s survives a reload");
    assert.equal(el("oz").disabled, false, "reset is on when the offset is not 0");
    run("tick()");
    el("oz").onclick();
    run("tick()");
    assert.equal(el("off").textContent, "0.0s");
    assert.equal(el("oz").disabled, true);
  };
  reset();
  assert.equal(run("lyrics[curIdx][1]"), "car a");
  assert.equal(store['tesla-nowplaying:prefs:v1:car song|x'], undefined, "saved offset cleared");

  // 4b. Searched lyric: local timer at 1.0 s -> "line one"; +3 s -> 4.0 s -> "line three".
  await page.context.searchPick({title: "Song", artist: "Band", id: "lrclib:1", duration: 200});
  el("splay").onclick(); page.advance(1000); run("tick()");
  assert.equal(run("lyrics[curIdx][1]"), "line one");
  for (let i = 0; i < 6; i += 1) el("op").onclick();
  assert.equal(el("off").textContent, "+3.0s");
  run("tick()");
  assert.equal(run("lyrics[curIdx][1]"), "line three", "+3 s moves the searched lyric too");
  assert.equal(JSON.parse(store["tesla-nowplaying:prefs:v1:song|band"]).offset, -3, "saved per searched song");

  reset();
  assert.equal(run("lyrics[curIdx][1]"), "line one", "reset moves the searched lyric back");
  assert.equal(JSON.parse(store["tesla-nowplaying:prefs:v1:song|band"] || '{"offset":0}').offset, 0);
  for (const [lang, name] of [["en", "Reset fine-tune"], ["zh", "重置微调"]]) {
    assert.equal(makeUiPage({stored: lang, routes: {}}).run('t("bar.reset")'), name);
  }
  for (let i = 0; i < 6; i += 1) el("op").onclick();

  // 5a. Lyric sources while a searched lyric plays: lists the versions; picking one loads it, timer kept.
  el("srcbtn").onclick(); await settle(); await settle();
  assert.match(el("candwrap").innerHTML, /data-id="netease:9"/);
  assert.match(el("candwrap").innerHTML, /data-id="lrclib:1"/);
  assert.match(el("srcbtn").textContent, /\(2\)/);
  await run('selectCandidate("netease:9")');
  const last = lyricCalls[lyricCalls.length - 1];
  assert.equal(last.get("source"), "netease:9");
  assert.equal(last.get("duration"), "200", "the searched song's length, not the car's");
  assert.equal(run("lyrics[0][1]"), "car a", "the picked version is on screen");
  assert.notEqual(run("srch"), null, "still the searched lyric on its own timer");
  run("closeSearchPlay()"); await settle();

  // No song at all: the popup says what to do instead of an empty list.
  run("clearCurrentSong(); renderCands()");
  assert.match(el("candwrap").innerHTML, /Play a song in the car, or search for one, first\./);

  // 3. Search fields: Space at the caret, clear buttons only with text, Enter searches.
  const q = el("srchq");
  q.value = "thatx"; q.selectionStart = 4; q.selectionEnd = 4; q.setSelectionRange = (a, b) => { q.selectionStart = a; q.selectionEnd = b; };
  q.onfocus(); q.oninput();
  assert.equal(el("srchqx").hidden, false);
  assert.equal(el("srchax").hidden, true, "no clear button on an empty field");
  el("srchsp").onclick();
  assert.equal(q.value, "that x");
  assert.equal(q.selectionStart, 5, "caret after the space");
  el("srchqx").onclick();
  assert.equal(q.value, "");
  assert.equal(el("srchqx").hidden, true);
  run("searchSubmit=()=>{ searched+=1; }; var searched=0;");
  q.onkeydown({key: "Enter", preventDefault() {}});
  el("srchgo").onclick();
  assert.equal(run("searched"), 2, "Enter and the search button both search");
  // Fleet screens: no Live element or explanation, the mode button cycles Auto and Manual only,
  // and a saved Live falls back to Auto. Pasted-token screens keep Live. Both languages.
  const src = fs.readFileSync(path.join(__dirname, "..", "static", "index.html"), "utf8");
  assert.doesNotMatch(src, /livebtn|live\.fleetOff/);
  for (const [lang, songend, manual, live] of [["en", "Auto", "Manual", "Live (!)"], ["zh", "自动", "手动", "实时 (!)"]]) {
    for (const fleet of [true, false]) {
      const p = makeUiPage({stored: lang, routes: {}});
      p.run(`setMode("live"); lastCalls={fleet:${fleet}}; renderFleet()`);
      assert.equal(p.el("modebtn").textContent, fleet ? songend : live);
      p.run('setMode("songend")');
      const seen = [1, 2, 3].map(() => { p.el("modebtn").onclick(); return p.el("modebtn").textContent; });
      assert.deepEqual(seen, fleet ? [manual, songend, manual] : [manual, live, songend], `${lang} fleet=${fleet}`);
    }
  }
  console.log("car fix tests passed");
}

// Temporary search-only mode: 5 taps within 3 s on the step-2 QR.
async function runSearchOnlyTests() {
  let beat = {ok: true, authed: true, left: 7000};
  let status = 200;
  const page = makeUiPage({routes: {
    "api/state": () => ({ok: false, error: "not_signed_in"}),
    "api/link/start": () => ({ok: true, lid: "lid123", code: "WXYZ", ttl: 1800}),
  }});
  const {run, el} = page;
  const plain = page.context.fetch;
  const sent = [];
  let reloads = 0;
  page.context.location.reload = () => { reloads += 1; };
  page.context.fetch = async (url, opts) => {
    if (String(url) !== "api/search-only") return plain(url);
    sent.push(JSON.parse(opts.body));
    return {ok: status === 200, status, json: async () => beat};
  };
  const tap = () => el("signin").onclick({target: {tagName: "IMG"}});
  const hidden = () => el("ctl").classList.contains("only");
  await page.context.poll(); await settle();
  assert.equal(el("signin").dataset.mode, "qr");

  // 4 taps, slow taps and taps beside the image do nothing.
  for (let i = 0; i < 4; i += 1) tap();
  page.advance(3100);
  for (let i = 0; i < 8; i += 1) { tap(); page.advance(800); }
  for (let i = 0; i < 9; i += 1) el("signin").onclick({target: {tagName: "DIV"}});
  await settle();
  assert.equal(run("only"), null);
  assert.equal(sent.length, 0);

  // 5 quick taps: the server is asked first, then the QR goes, the bar is trimmed and the notice shows.
  page.advance(5000);
  for (let i = 0; i < 5; i += 1) { tap(); page.advance(200); }
  await settle(); await settle();
  assert.notEqual(run("only"), null);
  assert.deepEqual(sent, [{}]);
  assert.equal(el("signin").style.display, "none");
  assert.equal(hidden(), true);
  assert.equal(el("connect").style.display, "");
  assert.equal(el("connectlbl").textContent, "Exit temporary mode and connect Tesla");
  assert.equal(el("onlynote").hidden, false);
  assert.equal(el("hint").textContent, "Search for a song to show its lyrics here.");
  el("onlyx").onclick();
  assert.equal(el("onlynote").hidden, true);

  // No car reads and no step-2 screen while it is on; nothing is stored.
  page.calls.length = 0;
  await run("runPoll()"); await run("showSignIn()");
  assert.equal(page.calls.length, 0);
  assert.equal(run("nextDelay()"), null);
  assert.deepEqual(Object.keys(page.store).filter((k) => /only/i.test(k)), []);

  // A network blip or a rate limit keeps the mode; 401 or the cap reloads the page.
  status = 429; await run("keepSearchOnly()");
  assert.notEqual(run("only"), null);
  assert.equal(reloads, 0);
  for (const s of [401, 403]) { status = s; await run("keepSearchOnly()"); }
  assert.equal(reloads, 2);
  // A Tesla got linked: the mode ends and the car is read again.
  status = 409; page.calls.length = 0; await run("keepSearchOnly()"); await settle();
  assert.equal(run("only"), null);
  assert.equal(hidden(), false);
  assert.ok(page.calls.includes("api/state"));

  // Exit from the menu: back to step 2 while the server still allows it, else reload to step 1.
  await settle(); await settle();
  status = 200; await run("enterSearchOnly()");
  assert.notEqual(run("only"), null);
  page.calls.length = 0;
  const connect = () => el("menupanel").onclick({target: {closest: () => ({id: "connect", dataset: {}})}});
  connect(); await settle(); await settle(); await settle();
  assert.equal(run("only"), null);
  assert.equal(el("connectlbl").textContent, "Connect Tesla");
  const beats = sent.length;
  await run("keepSearchOnly()");
  assert.equal(sent.length, beats, "the heartbeat stopped");
  assert.equal(el("onlynote").hidden, true);
  assert.deepEqual(sent[sent.length - 1], {stop: true});
  assert.equal(el("signin").style.display, "flex");
  await run("enterSearchOnly()");
  beat = {ok: true, authed: false};
  await run("exitSearchOnly()");
  assert.equal(reloads, 3);
  console.log("search-only mode tests passed");
}

// Tab title: "Tesla Browser Lyrics - <song>" from data the page already has.
async function runPageTitleTests() {
  for (const lang of ["en", "zh"]) {
    let state = {ok: true, online: true, title: "Car Song", artist: "A", duration: 60, elapsed: 1, playing: true};
    const page = makeUiPage({stored: lang, routes: {
      "api/state": () => state,
      "api/lyrics": () => ({ok: true, found: true, source: "lrclib", lines: [[0, "x"]]}),
      "api/search/lyrics": () => ({ok: true, found: true, source: "lrclib", lines: [[0, "y"]]}),
    }});
    const title = () => page.context.document.title;
    assert.equal(title(), "Tesla Browser Lyrics");
    await page.context.poll(); await settle();
    assert.equal(title(), "Tesla Browser Lyrics - Car Song");
    page.calls.length = 0;
    await page.context.poll(); await settle();
    assert.deepEqual(page.calls, ["api/state"], "the title adds no request");
    page.run(`setLang("${lang === "en" ? "zh" : "en"}")`);
    assert.equal(title(), "Tesla Browser Lyrics - Car Song");
    state = {...state, title: ""};
    await page.context.poll(); await settle();
    assert.equal(title(), "Tesla Browser Lyrics");
    page.calls.length = 0;
    await page.run('searchPick({id:"lrclib:1",title:"Found Song",artist:"B",duration:100})'); await settle();
    assert.equal(title(), "Tesla Browser Lyrics - Found Song");
    assert.deepEqual(page.calls, ["api/search/lyrics"]);
    page.run("stopSearch()");
    assert.equal(title(), "Tesla Browser Lyrics");
  }
  console.log("page title tests passed");
}

runBrowserIntegration().then(runModeCallCounts).then(runAutoTimingTests).then(runLanguageTests).then(runSearchAndMenuTests).then(runCarFixTests).then(runSearchOnlyTests).then(runPageTitleTests).then(() => {
  console.log("lyrics sync buffering tests passed");
}).catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
