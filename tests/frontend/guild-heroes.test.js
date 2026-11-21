const test = require("node:test");
const assert = require("node:assert/strict");
const { render, sortHeroes } = require("../../app/web/static/guild-heroes.js");

const snapshot = {
  available: true,
  counts: { heroes: 3, players: 3, guilds: 2 },
  updated_at: "2026-11-20T08:00:00+00:00",
  heroes: [
    {
      login: "alice", display_name: "Alice", guild_name: "Wolves",
      role: "mage", role_name: "Маг", level: 12, power: 1200,
      stats: { hp: 500, atk: 70, mag: 90, def: 40 }
    },
    {
      login: "bob", display_name: "Bob", guild_name: "Ravens",
      role: "legionary", role_name: "Легионер", level: 15, power: 900,
      stats: { hp: 450, atk: 80, mag: 5, def: 55 }
    },
    {
      login: "carol", display_name: "Carol", guild_name: "Wolves",
      role: "priest", role_name: "Жрец", level: 8, power: 1500,
      stats: { hp: 600, atk: 20, mag: 110, def: 30 }
    }
  ]
};

test("renders power, level, class, guild and all confirmed hero stats as sortable columns", () => {
  const html = render(snapshot, { sort: "power", direction: "desc" });
  for (const label of ["Игрок", "Гильдия", "Класс", "Уровень", "Сила",
    "Здоровье", "Атака", "Магия", "Защита"]) {
    assert.ok(html.includes(label), "missing column " + label);
  }
  for (const key of ["display_name", "guild_name", "role_name", "level", "power",
    "stats.hp", "stats.atk", "stats.mag", "stats.def"]) {
    assert.ok(html.includes('data-heroes-sort="' + key + '"'));
  }
  assert.match(html, /data-heroes-player="alice"/);
  assert.match(html, /1\s?200|1\s?500/);
  const rowNumbers = [...html.matchAll(/<td class="guild-heroes-index">(\d+)<\/td>/g)]
    .map(match => Number(match[1]));
  assert.deepEqual(rowNumbers, [1, 2, 3]);

  const reordered = render(snapshot, { sort: "level", direction: "desc" });
  const playerOrder = [...reordered.matchAll(/data-heroes-player="([^"]+)"/g)]
    .map(match => match[1]);
  assert.deepEqual(playerOrder, ["bob", "alice", "carol"]);
  assert.deepEqual(
    [...reordered.matchAll(/<td class="guild-heroes-index">(\d+)<\/td>/g)]
      .map(match => Number(match[1])),
    [1, 2, 3]
  );
});

test("sorts heroes numerically by power and each base stat", () => {
  assert.deepEqual(
    sortHeroes(snapshot.heroes, "power", "desc").map(hero => hero.login),
    ["carol", "alice", "bob"]
  );
  assert.deepEqual(
    sortHeroes(snapshot.heroes, "stats.atk", "asc").map(hero => hero.login),
    ["carol", "alice", "bob"]
  );
  assert.deepEqual(
    sortHeroes(snapshot.heroes, "level", "desc").map(hero => hero.login),
    ["bob", "alice", "carol"]
  );
});

test("keeps missing values last in either sort direction", () => {
  const rows = [
    { login: "missing", display_name: "Missing", power: null },
    { login: "known", display_name: "Known", power: 10 }
  ];
  assert.deepEqual(sortHeroes(rows, "power", "asc").map(hero => hero.login), ["known", "missing"]);
  assert.deepEqual(sortHeroes(rows, "power", "desc").map(hero => hero.login), ["known", "missing"]);
});

test("escapes player, guild and class names from the game API", () => {
  const html = render({
    counts: {},
    heroes: [{
      login: "alice", display_name: '<img src=x onerror=alert(1)>',
      guild_name: '<script>alert(1)</script>', role_name: '" onclick="x',
      power: 100, level: 1, stats: {}
    }]
  }, {});
  assert.doesNotMatch(html, /<img src=x/);
  assert.doesNotMatch(html, /<script>/);
  assert.match(html, /&lt;script&gt;/);
  assert.match(html, /&quot; onclick=&quot;x/);
});
