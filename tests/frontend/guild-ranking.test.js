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
      member_count: 2, activity_windows: 12, active_lots: 1, mine_cells: 4,
      chat_messages: 5, total_player_levels: 17, players_with_level: 2,
    },
    {
      guild_id: "2", name: "Beta", tag: null, guild_level: 5, guild_xp: 50,
      member_count: 3, activity_windows: 8, active_lots: 10, mine_cells: 2,
      chat_messages: 9, total_player_levels: null, players_with_level: 0,
    },
    {
      guild_id: "3", name: "Gamma", tag: null, guild_level: 2, guild_xp: 5,
      member_count: 1, activity_windows: 2, active_lots: 0, mine_cells: 0,
      chat_messages: 0, total_player_levels: 4, players_with_level: 1,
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

  assert.ok(html.indexOf("Рейтинг гильдий") < html.indexOf("История состава"));
  assert.ok(html.includes("&lt;img src=x onerror=&quot;alert(1)&quot;&gt;"));
  assert.ok(!html.includes('<img src=x'));
  assert.ok(html.includes("Сумма уровней персонажей"));
  assert.ok(html.includes("ячейки"));
});

test("guild ranking sort changes metric and direction while keeping nulls last", () => {
  const app = loadApp();
  const listeners = {};
  const select = {
    value: "guild_xp",
    addEventListener(name, handler) { listeners[`select:${name}`] = handler; },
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

  select.value = "active_lots";
  listeners["select:change"]();
  assert.ok(tbody.innerHTML.indexOf("Beta") < tbody.innerHTML.indexOf("Alpha"));

  listeners["button:click"]();
  assert.ok(tbody.innerHTML.indexOf("Alpha") < tbody.innerHTML.indexOf("Beta"));
  assert.equal(orderButton.textContent, "↑ По возрастанию");

  select.value = "total_player_levels";
  listeners["select:change"]();
  assert.ok(tbody.innerHTML.indexOf("Alpha") < tbody.innerHTML.indexOf("Gamma"));
  assert.ok(tbody.innerHTML.indexOf("Gamma") < tbody.innerHTML.indexOf("Beta"));
  assert.equal(count.textContent, "3 гильдий");
});
