"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function inertNode() {
  const target = function () {};
  return new Proxy(target, {
    get(_obj, prop) {
      if (prop === Symbol.toPrimitive) return () => "";
      if (prop === "then") return undefined;
      return inertNode();
    },
    set() { return true; },
    apply() { return inertNode(); },
  });
}

function loadApp() {
  const source = fs.readFileSync(
    path.join(__dirname, "../../app/web/static/app.js"),
    "utf8",
  );
  const sandbox = {
    document: { querySelector: () => inertNode(), querySelectorAll: () => [] },
    window: { matchMedia: () => ({ matches: false }) },
    fetch: () => Promise.reject(new Error("offline")),
    setTimeout,
    clearTimeout,
    console,
  };
  vm.createContext(sandbox);
  vm.runInContext(source, sandbox, { filename: "app.js" });
  return sandbox;
}

const app = loadApp();
const XSS = '<img src=x onerror=alert(1)>';

function section(overrides = {}) {
  return {
    available: true,
    channel: { login: "alice", display_name: "Alice", broadcaster_type: "partner" },
    stats: { followers: 1234, rank: 2, ranked_players: 3 },
    followers_checked_at: "2026-11-15T10:00:00.000+00:00",
    live: null,
    ...overrides,
  };
}

test("channel URL is built only from a valid Twitch login", () => {
  assert.equal(app.twitchChannelUrl("Alice_1"), "https://www.twitch.tv/alice_1");
  for (const bad of ["", null, undefined, "a b", "a.b", "a-b", "x".repeat(26), '"><script>', "../etc", XSS]) {
    assert.equal(app.twitchChannelUrl(bad), "", `must reject ${String(bad)}`);
  }
  assert.match(app.twitchLink("alice", "Канал"), /^<a class="text-link" href="https:\/\/www\.twitch\.tv\/alice" target="_blank" rel="noopener noreferrer">Канал<\/a>$/);
  assert.equal(app.twitchLink("bad login", "<b>x</b>"), "&lt;b&gt;x&lt;/b&gt;");
});

test("Russian plural forms of followers", () => {
  const form = n => app.pluralRu(n, "фолловер", "фолловера", "фолловеров");
  assert.equal(form(1), "фолловер");
  assert.equal(form(2), "фолловера");
  assert.equal(form(4), "фолловера");
  assert.equal(form(5), "фолловеров");
  assert.equal(form(11), "фолловеров");
  assert.equal(form(12), "фолловеров");
  assert.equal(form(21), "фолловер");
  assert.equal(form(22), "фолловера");
  assert.equal(form(111), "фолловеров");
  assert.equal(form(1000), "фолловеров");
});

test("profile chip links a confirmed channel and shows its follower count only when positive", () => {
  assert.equal(app.renderTwitchChip(undefined), "");
  assert.equal(app.renderTwitchChip(null), "");
  assert.equal(app.renderTwitchChip({ available: false }), "");

  const zero = app.renderTwitchChip(section({ stats: { followers: 0 } }));
  assert.match(zero, />Twitch<\/a>/);
  assert.match(zero, /href="https:\/\/www\.twitch\.tv\/alice"/);
  assert.doesNotMatch(zero, /0 фолловер/);

  const unknown = app.renderTwitchChip(section({ stats: {} }));
  assert.match(unknown, />Twitch<\/a>/);
  assert.doesNotMatch(unknown, /фолловер/);

  const html = app.renderTwitchChip(section({ stats: { followers: 21 } }));
  assert.match(html, /Twitch · 21 фолловер</);
  assert.match(html, /href="https:\/\/www\.twitch\.tv\/alice"/);
  assert.match(html, /target="_blank" rel="noopener noreferrer"/);
  assert.doesNotMatch(html, /live-badge/);

  const live = app.renderTwitchChip(section({ live: { viewer_count: 7, title: "t" }, stats: { followers: 0 } }));
  assert.match(live, /live-badge/);
  assert.match(live, /В ЭФИРЕ · 7/);
});

test("profile chip never links an invalid login and escapes labels", () => {
  const html = app.renderTwitchChip(section({ channel: { login: '"><img src=x>' } }));
  assert.doesNotMatch(html, /href=/);
  assert.doesNotMatch(html, /<img/);
  assert.match(html, /twitch-chip/);
});

test("profile tab shows followers, rank, channel type and live block", () => {
  assert.equal(app.renderTwitchProfile({ available: false }), "");
  assert.equal(app.renderTwitchProfile(undefined), "");

  const html = app.renderTwitchProfile(section({
    live: { title: XSS, game_name: "<b>Game</b>", viewer_count: 42, started_at: new Date(Date.now() - 125 * 60000).toISOString() },
  }));
  assert.match(html, /Фолловеров<\/span><strong>1\s234</);
  assert.match(html, /2 из 3/);
  assert.match(html, /Партнёр/);
  assert.match(html, /В ЭФИРЕ · 42/);
  assert.match(html, /2 ч 5 мин/);
  assert.match(html, /Открыть канал на Twitch/);
  assert.doesNotMatch(html, /<img/);
  assert.doesNotMatch(html, /<b>Game<\/b>/);
  assert.match(html, /&lt;img src=x onerror=alert\(1\)&gt;/);

  const plain = app.renderTwitchProfile(section({ channel: { login: "bob", broadcaster_type: "" }, live: null }));
  assert.match(plain, /Обычный канал/);
  assert.doesNotMatch(plain, /twitch-live-banner/);

  const zeroFollowers = app.renderTwitchProfile(section({
    stats: { followers: 0, rank: null, ranked_players: 3 },
    channel: { login: "carol", broadcaster_type: "" },
  }));
  assert.match(zeroFollowers, /Открыть канал на Twitch/);
  assert.match(zeroFollowers, /href="https:\/\/www\.twitch\.tv\/carol"/);
  assert.doesNotMatch(zeroFollowers, /Фолловеров/);
  assert.doesNotMatch(zeroFollowers, /Место среди игроков/);
});

test("duration and competition ranking helpers", () => {
  const now = Date.parse("2026-11-15T12:00:00Z");
  assert.equal(app.twitchDuration("2026-11-15T11:30:00Z", now), "30 мин");
  assert.equal(app.twitchDuration("2026-11-15T09:45:00Z", now), "2 ч 15 мин");
  assert.equal(app.twitchDuration("2026-11-15T13:00:00Z", now), "—");
  assert.equal(app.twitchDuration(null, now), "—");
  assert.equal(app.twitchDuration("garbage", now), "—");

  const ranked = app.withCompetitionRank([{ f: 9 }, { f: 5 }, { f: 5 }, { f: 1 }], "f");
  assert.deepEqual(ranked.map(row => row.rank), [1, 2, 2, 4]);
  assert.deepEqual(app.withCompetitionRank([], "f"), []);
});

function pageData(overrides = {}) {
  return {
    kind: "twitch",
    configured: true,
    counts: { tracked: 10, found: 4, with_followers: 3, pending: 2, live: 2 },
    live: [
      { login: "bob", display_name: "Bob", followers: 1500, title: XSS, game_name: "Chess", viewer_count: 90, started_at: new Date(Date.now() - 3600000).toISOString() },
      { login: "alice", display_name: "Alice", followers: 500, title: "Alice live", game_name: null, viewer_count: 40, started_at: null },
    ],
    live_updated_at: "2026-11-15T10:00:00.000+00:00",
    live_stale: false,
    top: [
      { login: "bob", display_name: "Bob", broadcaster_type: "partner", followers: 1500, live_viewers: 90 },
      { login: "alice", display_name: "Alice", broadcaster_type: "affiliate", followers: 500, live_viewers: null },
      { login: "dave", display_name: "Dave", broadcaster_type: "", followers: 500, live_viewers: null },
    ],
    ...overrides,
  };
}

test("Twitch page renders live and top tables with player links and shared places", () => {
  const html = app.renderTwitch(pageData());
  assert.match(html, /Сейчас в эфире/);
  assert.match(html, /Топ стримеров по фолловерам/);
  assert.match(html, /data-player="bob"/);
  assert.match(html, /data-player="dave"/);
  assert.match(html, /href="https:\/\/www\.twitch\.tv\/bob"/);
  assert.match(html, /Партнёр/);
  assert.match(html, /Аффилиат/);
  assert.match(html, /Chess/);
  // Alice and Dave have the same followers, so both are in 2nd place and the next place would be 4th.
  const topRows = html.split("Топ стримеров по фолловерам")[1].split("<tbody>")[1].split("</tr>");
  assert.match(topRows[1], /<td>2<\/td>/);
  assert.match(topRows[2], /<td>2<\/td>/);
  assert.match(html, /Каналов найдено/);
});

test("Twitch page escapes every external value", () => {
  const data = pageData({
    live: [{ login: "bob", display_name: XSS, followers: 1, title: XSS, game_name: XSS, viewer_count: 1, started_at: null }],
    top: [{ login: "bob", display_name: XSS, broadcaster_type: "<x>", followers: 1, live_viewers: null }],
  });
  const html = app.renderTwitch(data);
  assert.doesNotMatch(html, /<img/);
  assert.match(html, /&lt;img src=x onerror=alert\(1\)&gt;/);
});

test("Twitch page handles missing configuration, stale data and empty lists", () => {
  const unconfigured = app.renderTwitch({ kind: "twitch", configured: false });
  assert.match(unconfigured, /Twitch пока не подключён/);
  assert.match(unconfigured, /TWITCH_CLIENT_ID/);
  assert.doesNotMatch(unconfigured, /<table/);

  const stale = app.renderTwitch(pageData({ live: [], live_stale: true }));
  assert.match(stale, /Данные об эфирах устарели/);
  assert.match(stale, /Нет актуальных данных об эфирах/);

  const fresh = app.renderTwitch(pageData({ live: [], live_stale: false, counts: { tracked: 0, found: 0, with_followers: 0, pending: 0, live: 0 }, top: [] }));
  assert.match(fresh, /Сейчас никто из игроков не стримит/);
  assert.match(fresh, /Пока нет игроков с фолловерами/);
  assert.doesNotMatch(fresh, /устарели/);

  const never = app.renderTwitch(pageData({ live: [], live_updated_at: null }));
  assert.match(never, /Эфиры ещё не проверялись/);

  assert.doesNotThrow(() => app.renderTwitch({ configured: true }));
});
