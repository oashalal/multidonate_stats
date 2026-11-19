const test = require("node:test");
const assert = require("node:assert/strict");
const { render, sortItems } = require("../../app/web/static/guild-items.js");

const snapshot = {
  counts: { variants: 3, instances: 5, players: 3 },
  updated_at: "2026-11-20T12:00:00+00:00",
  rarities: [{ value: "rare", count: 2 }, { value: "epic", count: 3 }],
  items: [
    {
      name: "Меч", item_id: "sword", slot: "weapon", rarity: "epic",
      enhancement: 3, quantity: 2, player_count: 2, stats: { atk: 25, crit: 4 },
      owners: [{ login: "alice", display_name: "Alice", guild: "Wolves", quantity: 1 }]
    },
    {
      name: "Меч", item_id: "sword", slot: "weapon", rarity: "epic",
      enhancement: 2, quantity: 1, player_count: 1, stats: { atk: 24, crit: 3 }, owners: []
    },
    {
      name: "Кольцо", item_id: "ring", slot: "trinket", rarity: "rare",
      enhancement: 0, quantity: 2, player_count: 2, stats: { hp: 15 }, owners: []
    }
  ]
};

test("renders item attributes, owners and column sort controls", () => {
  const html = render(snapshot, { sort: "name", direction: "asc", rarity: "" });
  assert.match(html, /Предмет/);
  assert.match(html, /Количество/);
  assert.match(html, /Заточка/);
  assert.match(html, /Редкость/);
  assert.match(html, /Атака/);
  assert.match(html, /Критический шанс/);
  assert.match(html, /Alice/);
  assert.match(html, /data-items-sort="stats\.crit"/);
  assert.match(html, /data-items-rarity/);
});

test("filters rows by rarity and sorts by an arbitrary item parameter", () => {
  const rare = render(snapshot, { sort: "stats.hp", direction: "desc", rarity: "rare" });
  assert.match(rare, /Кольцо/);
  assert.doesNotMatch(rare, /<strong>Меч<\/strong>/);
  const sorted = sortItems(snapshot.items, "enhancement", "desc");
  assert.deepEqual(sorted.map(item => item.enhancement), [3, 2, 0]);
});

test("escapes user-provided item and owner names", () => {
  const html = render({
    ...snapshot,
    items: [{
      name: '<img src=x onerror=alert(1)>', rarity: "epic", quantity: 1,
      player_count: 1, stats: {},
      owners: [{ login: "alice", display_name: '<script>alert(1)</script>' }]
    }]
  }, {});
  assert.doesNotMatch(html, /<img src=x/);
  assert.doesNotMatch(html, /<script>/);
  assert.match(html, /&lt;script&gt;/);
});
