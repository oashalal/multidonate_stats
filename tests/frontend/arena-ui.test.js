"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function loadArenaUI(fetchImpl = async () => ({
  ok: true,
  json: async () => ({ items: [], total: 0, usefulness_formula: [] }),
})) {
  const source = fs.readFileSync(path.join(__dirname, "../../app/web/static/arena-ui.js"), "utf8");
  const sandbox = { window: {}, Intl, Date, Number, Math, Array, String, URLSearchParams, setTimeout, clearTimeout, fetch: fetchImpl };
  vm.createContext(sandbox);
  vm.runInContext(source, sandbox, { filename: "arena-ui.js" });
  return sandbox.window.arenaUI;
}

const sample = {
  counts: { fights: 42, ranked_fights: 37, players: 3, events: 510, avg_rounds: 4.2, test_fights: 3, bot_fights: 2 },
  coverage: { first_fight_id: 100, latest_fight_id: 141, next_fight_id: 142, last_scan_at: "2026-11-17T12:00:00Z" },
  players: [],
  classes: [
    { role: "mage", appearances: 12, players: 4, wins: 7, losses: 5, draws: 0, win_rate: 58.33, avg_damage: 120, avg_healing: 4, avg_hp: 800, avg_level: 9, attack_appearances: 9, defense_appearances: 3, rating_delta: 12 },
    { role: "legionary", appearances: 8, players: 2, wins: 6, losses: 2, draws: 0, win_rate: 75, avg_damage: 80, avg_healing: 0, avg_hp: 1000, avg_level: 8, attack_appearances: 4, defense_appearances: 4, rating_delta: 5 },
    { role: "recruit", appearances: 3, players: 1, wins: 1, losses: 2, draws: 0, win_rate: 33.33, avg_damage: 20, avg_healing: 0, avg_hp: 300, avg_level: 2, attack_appearances: 1, defense_appearances: 2, rating_delta: -2 },
  ],
  class_matchups: [{ role: "mage", opponent_role: "warrior", matchups: 8, wins: 5, losses: 3, win_rate: 62.5, avg_damage: 125, avg_healing: 3 }],
  squads: [{ players: ["alpha", "beta"], fights: 4, wins: 3, losses: 1, win_rate: 75, avg_rounds: 5 }],
  compositions: [{ composition_key: "magex1|warriorx1", fights: 5, wins: 3, losses: 2, win_rate: 60, avg_rounds: 4 }],
  records: { fights: [{ login: "alpha", display_name: "Alpha", fights: 20 }], wins: [], win_rate: [], damage_dealt: [], max_damage: [], healing_done: [], kills: [], rating_delta: [] },
};

test("arena overview has four separate analytics tabs and a paginated sortable players table", () => {
  const ui = loadArenaUI();
  const html = ui.render(sample);
  for (const tab of ["players", "records", "classes", "squads"]) {
    assert.ok(html.includes(`data-arena-tab="${tab}"`), `missing ${tab} tab`);
    assert.ok(html.includes(`data-arena-panel="${tab}"`), `missing ${tab} panel`);
  }
  assert.ok(html.includes("data-arena-player-tbody"));
  assert.ok(html.includes("data-arena-pagination"));
  assert.ok(html.includes("data-arena-min-fights"));
  assert.ok(html.includes("Минимум боёв"));
  assert.ok(html.includes("Атака</th>"));
  assert.ok(html.includes("Защита</th>"));
  assert.ok(!html.includes("Тестовые записи"));
  assert.ok(!html.includes("бои с ботами"));
  assert.ok(html.includes("arena-value-damage"));
  assert.ok(html.includes("arena-value-healing"));
  assert.ok(html.includes("hsl("));
  assert.ok(html.includes("Новобранец"));
  assert.ok(html.includes("Легионер"));
  for (const field of [
    "display_name", "primary_role", "fights", "wins", "losses", "draws",
    "win_rate", "damage_dealt", "avg_damage", "damage_received", "healing_done",
    "avg_healing", "kills", "deaths", "avg_hp", "attack_fights", "defense_fights",
    "max_damage", "rating_delta", "usefulness",
  ]) assert.ok(html.includes(`data-arena-sort="${field}"`), `missing sortable field ${field}`);
  assert.ok(!html.includes('data-arena-sort="login"'));
  assert.ok(html.includes('class="arena-data-table arena-player-table"'));
  assert.ok(html.indexOf("<colgroup>") < html.indexOf("<thead>"), "colgroup must precede the table header");
  assert.ok(html.includes("Как рассчитывается полезность игрока"));
  assert.ok(html.includes("Рекорды арены"));
  assert.ok(html.includes("Популярные матчапы"));
  assert.ok(html.includes("Рейтинг отрядов"));
});


function makeArenaDashboard() {
  const controls = {
    "[data-arena-player-tbody]": { innerHTML: "" },
    "[data-arena-results]": { textContent: "" },
    "[data-arena-pagination]": { innerHTML: "" },
    "[data-arena-search]": { value: "" },
    "[data-arena-page-size]": { value: "25" },
    "[data-arena-usefulness-formula-body]": { innerHTML: "" },
  };
  return {
    dataset: {},
    listeners: {},
    querySelector(selector) { return controls[selector] || null; },
    querySelectorAll() { return []; },
    addEventListener(type, handler) { this.listeners[type] = handler; },
    contains() { return true; },
    controls,
  };
}

test("arena leaderboard remounts after the shared module container replaces its dashboard", async () => {
  let requests = 0;
  const ui = loadArenaUI(async () => {
    requests += 1;
    return {
      ok: true,
      json: async () => ({
        total: 1,
        items: [{
          login: "alpha", display_name: "Alpha", primary_role: "mage",
          fights: 10, wins: 7, losses: 2, draws: 1, win_rate: 77.8,
          damage_dealt: 1000, avg_damage: 100, damage_received: 500,
          healing_done: 100, avg_healing: 10, kills: 4, deaths: 1,
          avg_hp: 800, attack_fights: 5, defense_fights: 5,
          max_damage: 220, rating_delta: 12, usefulness: 73.5,
        }],
        usefulness_formula: [{ label: "Результат боёв", weight: 20, basis: "победы / бои", higher_is_better: true }],
      }),
    };
  });
  const root = {
    dashboard: makeArenaDashboard(),
    querySelector(selector) { return selector === ".arena-dashboard" ? this.dashboard : null; },
  };

  ui.mount(root);
  await new Promise(resolve => setTimeout(resolve, 0));
  assert.equal(requests, 1);
  assert.match(root.dashboard.controls["[data-arena-player-tbody]"].innerHTML, /arena-table-rank">1</);
  assert.match(root.dashboard.controls["[data-arena-player-tbody]"].innerHTML, /73,5/);
  assert.match(root.dashboard.controls["[data-arena-usefulness-formula-body]"].innerHTML, /20%/);

  ui.mount(root);
  assert.equal(requests, 1);

  root.dashboard = makeArenaDashboard();
  ui.mount(root);
  await new Promise(resolve => setTimeout(resolve, 0));
  assert.equal(requests, 2);
  assert.match(root.dashboard.controls["[data-arena-player-tbody]"].innerHTML, /arena-table-rank">1</);
});

test("arena analytics escapes player names and does not interpret external labels as markup", () => {
  const ui = loadArenaUI();
  const html = ui.render({ ...sample, records: { ...sample.records, fights: [{ login: "evil", display_name: "<img src=x onerror=alert(1)>", fights: 4 }] } });
  assert.ok(html.includes("&lt;img src=x onerror=alert(1)&gt;"));
  assert.ok(!html.includes("<img src=x"));
});

test("arena player profile renders performance, opponents and fight history", () => {
  const ui = loadArenaUI();
  const html = ui.renderProfile({
    available: true,
    stats: { fights: 10, level: 19, attack_fights: 6, defense_fights: 4, wins: 6, losses: 3, draws: 1, win_rate: 66.67, damage_dealt: 1200, damage_received: 800, healing_done: 100, healing_received: 30, kills: 8, deaths: 4, critical_hits: 5, dodges: 7, abilities: 12, actions: 22, hits_landed: 15, hits: 25, avg_rounds: 4.5, max_damage: 250, rating_delta: 18 },
    roles: [{ role: "mage", fights: 10, wins: 6, losses: 3, win_rate: 66.67, attack_fights: 6, defense_fights: 4, avg_damage: 120, avg_healing: 10, rating_delta: 18 }],
    actions: [{ action_name: "Fireball", event_type: "act", uses: 5, damage: 300, healing: 0 }],
    opponents: [{ login: "rival", display_name: "Rival", fights: 2, wins: 1, losses: 1, win_rate: 50 }],
    fights: [{ fight_id: 42, at: 1795000000000, result: "win", role: "mage", my_rating_delta: 5, damage_dealt: 250, damage_received: 80, healing_done: 10, kills: 2, deaths: 0, opponents: ["rival"] }],
    latest_team: {
      fight_id: 42, at: 1795000000000, side: "atk", result: "win",
      members: [
        { login: "alpha", display_name: "Alpha", role: "mage", level: 19, line: 1, damage_dealt: 250, healing_done: 10, kills: 2, deaths: 0, is_current: true },
        { login: "ally", display_name: "Ally", role: "priest", level: 17, line: 2, damage_dealt: 40, healing_done: 90, kills: 0, deaths: 1, is_current: false },
      ],
    },
  });
  assert.ok(html.includes("Результаты боёв"));
  assert.ok(html.includes("Команда последнего боя"));
  assert.ok(html.includes("Матч #42"));
  assert.ok(html.includes("Атака"));
  assert.ok(html.includes('data-player="ally"'));
  assert.ok(html.includes("Лечение: 90"));
  assert.ok(html.includes(">Вы</small>"));
  assert.ok(html.includes("Ур. 19"));
  assert.ok(html.includes("Атака / защита"));
  assert.ok(html.includes("Классы игрока"));
  assert.ok(html.includes('class="arena-data-table arena-profile-compact-table arena-profile-actions-table"'));
  assert.ok(html.includes('class="arena-data-table arena-profile-compact-table arena-profile-opponents-table"'));
  const css = fs.readFileSync(path.join(__dirname, "../../app/web/static/arena.css"), "utf8");
  assert.ok(css.includes(".arena-profile-compact-scroll { width: fit-content; max-width: 100%; }"));
  assert.ok(css.includes(".arena-last-team-grid"));
  assert.ok(css.includes(".arena-team-member.is-current"));
  assert.ok(css.includes("width: max-content;\n  min-width: 0;\n  table-layout: auto;"));
  assert.ok(html.includes("Fireball"));
  assert.ok(html.includes("История боёв"));
  assert.ok(html.includes('data-player="rival"'));
  assert.ok(html.includes("+18"));
});

test("numeric formatters handle missing and malformed values without NaN", () => {
  const ui = loadArenaUI();
  assert.equal(ui.number(null), "—");
  assert.equal(ui.number("not a number"), "—");
  assert.equal(ui.percent(50), "50%");
});
