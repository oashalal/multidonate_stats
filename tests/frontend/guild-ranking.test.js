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

function rankingRows() {
  return [
    {
      guild_id: "1", name: "Alpha", tag: "ALP", guild_level: 8, guild_xp: 100,
      member_count: 2, known_member_count: 2, average_player_level: 8.5,
      followers_total: 450, roster_complete: true,
      activity_windows: 12, activity_windows_7d: 12, activity_windows_24h: 6,
      active_lots: 1, mine_cells: 4,
      chat_messages: 5, total_player_levels: 17, players_with_level: 2,
      arena_rating_total: 2500, players_with_arena_rating: 2,
    },
    {
      guild_id: "2", name: "Beta", tag: null, guild_level: 5, guild_xp: 50,
      member_count: 3, known_member_count: 3, followers_total: null, roster_complete: true,
      activity_windows: 8, activity_windows_7d: 8, activity_windows_24h: 9,
      active_lots: 10, mine_cells: 2,
      chat_messages: 9, total_player_levels: null, average_player_level: null, players_with_level: 0,
      arena_rating_total: null, players_with_arena_rating: 0,
    },
    {
      guild_id: "3", name: "Gamma", tag: null, guild_level: 2, guild_xp: 5,
      member_count: 1, known_member_count: 1, followers_total: 120, roster_complete: true,
      activity_windows: 2, activity_windows_7d: 2, activity_windows_24h: 1,
      active_lots: 0, mine_cells: 0,
      chat_messages: 0, total_player_levels: 4, average_player_level: 4, players_with_level: 1,
      arena_rating_total: 900, players_with_arena_rating: 1,
    },
  ];
}

test("guild ranking appears above membership history and escapes names", () => {
  const app = loadApp();
  const rows = rankingRows();
  rows[0].name = '<img src=x onerror="alert(1)">';
  const html = app.renderGuilds({
    counts: {}, guilds: [], member_events: [], ranking: { items: rows, sources: {} },
  });

  assert.ok(html.indexOf('data-guild-ranking') < html.indexOf("История состава"));
  assert.ok(html.includes("Сумма фолловеров участников"));
  assert.ok(html.includes('id="guild-ranking-search"'));
  assert.ok(html.includes("Открыть карточку"));
  assert.ok(html.includes("&lt;img src=x onerror=&quot;alert(1)&quot;&gt;"));
  assert.ok(!html.includes('<img src=x'));
  assert.ok(html.includes("Сумма уровней персонажей"));
  assert.ok(html.includes("Средний уровень"));
  assert.ok(html.includes("Средний уровень участников"));
  assert.ok(html.includes("8,5"));
  assert.ok(html.includes("2 из 2 с уровнем"));
  assert.ok(html.includes("Суммарный рейтинг участников арены"));
  assert.ok(html.includes("Рейтинг арены Σ"));
  assert.ok(html.includes("2 из 2 участников"));
  assert.ok(html.includes("ячейки"));
});

test("guild ranking sort changes metric and direction while keeping nulls last", () => {
  const app = loadApp();
  const listeners = {};
  const select = {
    value: "guild_xp",
    addEventListener(name, handler) { listeners[`select:${name}`] = handler; },
  };
  const search = {
    value: "",
    addEventListener(name, handler) { listeners[`search:${name}`] = handler; },
  };
  const orderButton = {
    textContent: "",
    attrs: {},
    addEventListener(name, handler) { listeners[`button:${name}`] = handler; },
    setAttribute(name, value) { this.attrs[name] = value; },
  };
  const tbody = { innerHTML: "" };
  const count = { textContent: "" };
  const section = {
    querySelector(selector) {
      return ({
        "#guild-ranking-sort": select,
        "#guild-ranking-search": search,
        "[data-guild-ranking-order]": orderButton,
        "[data-guild-ranking-rows]": tbody,
        "[data-guild-ranking-count]": count,
      })[selector] || null;
    },
  };
  const root = {
    querySelector(selector) {
      return selector === "[data-guild-ranking]" ? section : null;
    },
  };

  app.bindGuildRanking(root, { items: rankingRows() });
  assert.ok(tbody.innerHTML.indexOf("Alpha") < tbody.innerHTML.indexOf("Beta"));
  assert.equal(orderButton.textContent, "↓ По убыванию");

  select.value = "activity_windows_7d";
  listeners["select:change"]();
  assert.ok(tbody.innerHTML.indexOf("Alpha") < tbody.innerHTML.indexOf("Beta"));
  select.value = "activity_windows_24h";
  listeners["select:change"]();
  assert.ok(tbody.innerHTML.indexOf("Beta") < tbody.innerHTML.indexOf("Alpha"));

  select.value = "active_lots";
  listeners["select:change"]();
  assert.ok(tbody.innerHTML.indexOf("Beta") < tbody.innerHTML.indexOf("Alpha"));

  listeners["button:click"]();
  assert.ok(tbody.innerHTML.indexOf("Alpha") < tbody.innerHTML.indexOf("Beta"));
  assert.equal(orderButton.textContent, "↑ По возрастанию");

  select.value = "average_player_level";
  listeners["select:change"]();
  assert.ok(tbody.innerHTML.indexOf("Gamma") < tbody.innerHTML.indexOf("Alpha"));
  assert.ok(tbody.innerHTML.indexOf("Alpha") < tbody.innerHTML.indexOf("Beta"));

  select.value = "total_player_levels";
  listeners["select:change"]();
  assert.ok(tbody.innerHTML.indexOf("Gamma") < tbody.innerHTML.indexOf("Alpha"));
  assert.ok(tbody.innerHTML.indexOf("Alpha") < tbody.innerHTML.indexOf("Beta"));
  assert.equal(count.textContent, "Показано 3 из 3 гильдий");

  listeners["button:click"]();
  select.value = "followers_total";
  listeners["select:change"]();
  assert.ok(tbody.innerHTML.indexOf("Alpha") < tbody.innerHTML.indexOf("Gamma"));
  assert.ok(tbody.innerHTML.indexOf("Gamma") < tbody.innerHTML.indexOf("Beta"));

  select.value = "member_count";
  listeners["select:change"]();
  assert.ok(tbody.innerHTML.indexOf("Beta") < tbody.innerHTML.indexOf("Alpha"));

  select.value = "arena_rating_total";
  listeners["select:change"]();
  assert.ok(tbody.innerHTML.indexOf("Alpha") < tbody.innerHTML.indexOf("Gamma"));
  assert.ok(tbody.innerHTML.indexOf("Gamma") < tbody.innerHTML.indexOf("Beta"));

  listeners["button:click"]();
  assert.ok(tbody.innerHTML.indexOf("Gamma") < tbody.innerHTML.indexOf("Alpha"));
  assert.ok(tbody.innerHTML.indexOf("Alpha") < tbody.innerHTML.indexOf("Beta"));
});

test("guild ranking filters by name and tag and shows only the first 15 sorted rows", () => {
  const app = loadApp();
  const listeners = {};
  const select = {
    value: "member_count",
    addEventListener(name, handler) { listeners[`select:${name}`] = handler; },
  };
  const search = {
    value: "",
    addEventListener(name, handler) { listeners[`search:${name}`] = handler; },
  };
  const orderButton = {
    textContent: "",
    attrs: {},
    addEventListener(name, handler) { listeners[`button:${name}`] = handler; },
    setAttribute(name, value) { this.attrs[name] = value; },
  };
  const tbody = { innerHTML: "" };
  const count = { textContent: "" };
  const section = {
    querySelector(selector) {
      return ({
        "#guild-ranking-sort": select,
        "#guild-ranking-search": search,
        "[data-guild-ranking-order]": orderButton,
        "[data-guild-ranking-rows]": tbody,
        "[data-guild-ranking-count]": count,
      })[selector] || null;
    },
  };
  const root = {
    querySelector(selector) {
      return selector === "[data-guild-ranking]" ? section : null;
    },
  };
  const items = Array.from({ length: 20 }, (_, index) => ({
    guild_id: String(index + 1),
    name: `Guild ${index + 1}`,
    tag: index === 2 ? "TAG-3" : null,
    member_count: index + 1,
    followers_total: index * 100,
    guild_level: 1,
    guild_xp: index,
  }));

  app.bindGuildRanking(root, { items });
  assert.equal(count.textContent, "Показано 15 из 20 гильдий");
  assert.ok(tbody.innerHTML.includes("<strong>Guild 20</strong>"));
  assert.ok(tbody.innerHTML.includes("<strong>Guild 6</strong>"));
  assert.ok(!tbody.innerHTML.includes("<strong>Guild 5</strong>"));

  search.value = "guild 1";
  listeners["search:input"]();
  assert.equal(count.textContent, "Показано 11 из 11 гильдий");
  assert.ok(tbody.innerHTML.includes("<strong>Guild 19</strong>"));
  assert.ok(!tbody.innerHTML.includes("<strong>Guild 20</strong>"));

  search.value = "tag-3";
  listeners["search:input"]();
  assert.equal(count.textContent, "Показано 1 из 1 гильдий");
  assert.ok(tbody.innerHTML.includes("<strong>Guild 3</strong>"));
});


test("guild detail shows each member's activity measure", () => {
  const app = loadApp();
  const html = app.renderGuildDetail({
    guild: {
      name: "Test guild",
      level: 3,
      xp: 100,
      member_count: 2,
      is_listed: true,
      roster_complete: true,
    },
    known_member_count: 2,
    followers_total: 100,
    sources: { twitch: true, arena: true },
    latest_squads: [{
      fight_id: 42,
      at_ms: 1795000000000,
      side: "def",
      result: 1,
      participant_count: 2,
      guild_members: [{ login: "active", display_name: "Active" }],
      members: [
        { login: "active", display_name: "Active", role: "mage", level: 20 },
        { login: "partner", display_name: "Partner", role: "priest", level: 18 },
      ],
    }],
    members: [
      { login: "active", display_name: "Active", role: "member", hero_power: 1234, activity_windows: 7, activity_windows_7d: 7, activity_windows_24h: 4, followers: 100, arena_rating: 1540, arena_rating_at_ms: 1795000000000 },
      { login: "quiet", display_name: "Quiet", role: "member", hero_power: 900, activity_windows: 1, activity_windows_7d: 1, activity_windows_24h: 0, followers: 0, arena_rating: null, arena_rating_at_ms: null },
    ],
  });

  assert.ok(html.includes("Активность · 7 дней"));
  assert.ok(html.includes("Активность · 24 часа"));
  assert.ok(html.includes("Рейтинг арены"));
  assert.ok(html.includes("Сила героя"));
  assert.ok(html.includes('class="guild-member-power"'));
  assert.ok(html.replace(/[\s\u00a0\u202f]/g, "").includes("1234"));
  assert.ok(html.includes("900"));
  assert.ok(html.includes('data-guild-member-sort'));
  assert.ok(html.includes('option value="arena_rating">Рейтингу арены'));
  assert.ok(html.replace(/[\s\u00a0\u202f]/g, "").includes("1540"));
  assert.ok(html.includes("после боя"));
  assert.ok(html.includes("последнего сохранённого рейтингового боя"));
  assert.ok(html.includes("уникальных интервалов"));
  assert.ok(html.includes(">7<"));
  assert.ok(html.includes(">1<"));
  assert.ok(html.includes("Можно сортировать по рейтингу арены"));
  assert.ok(html.includes("Последние отряды участников"));
  assert.ok(html.includes("#42"));
  assert.ok(html.includes("Защита"));
  assert.ok(html.includes("Победа"));
  assert.ok(html.includes('data-player="partner"'));
  assert.ok(html.includes("Состав отряда"));
});

test("guild members sort by latest arena rating and keep unknown ratings last", () => {
  const app = loadApp();
  const members = [
    { login: "unknown", arena_rating: null, activity_windows_7d: 20 },
    { login: "low", arena_rating: 900, activity_windows_7d: 1 },
    { login: "high", arena_rating: 1600, activity_windows_7d: 2 },
  ];

  assert.deepEqual(
    Array.from(app.sortGuildMembers(members, "arena_rating", "desc"), member => member.login),
    ["high", "low", "unknown"],
  );
  assert.deepEqual(
    Array.from(app.sortGuildMembers(members, "arena_rating", "asc"), member => member.login),
    ["low", "high", "unknown"],
  );
  assert.deepEqual(
    Array.from(app.sortGuildMembers(members, "activity_windows_7d"), member => member.login),
    ["unknown", "high", "low"],
  );
});
