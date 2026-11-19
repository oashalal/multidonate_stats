const test = require("node:test");
const assert = require("node:assert/strict");
const { render } = require("../../app/web/static/hero-profile.js");

test("renders hero summary, exact stats, expandable equipment and skill tree", () => {
  const html = render({
    name: "alice",
    role: "legionary",
    roleName: "Легионер",
    level: 12,
    power: 686,
    st: { hp: 189, atk: 78, mag: 5, def: 37 },
    items: [{
      name: "Королевская сёмга +7",
      slot: "weapon",
      rarity: "epic",
      en: 7,
      stats: { atk: 69, crit: 5 }
    }],
    sk: {
      lv: 12,
      t: { leg_v_trap: 1 },
      tree: {
        name: "Легионер",
        branches: [{
          name: "Ветеран",
          icon: "🎖",
          nodes: [{ id: "leg_v_trap", name: "Чутьё на ловушки", max: 5, req: 0 }]
        }]
      }
    },
    ab: { ab: { name: "Боевой клич", text: "Команда наносит больше урона" } }
  });

  assert.match(html, /Герой alice/);
  assert.match(html, /686/);
  assert.match(html, /Точные характеристики/);
  assert.match(html, /Королевская сёмга/);
  assert.equal((html.match(/\+7/g) || []).length, 1, "sharpening suffix is rendered once");
  assert.match(html, /<details class="hero-item"/);
  assert.match(html, /Чутьё на ловушки/);
  assert.match(html, /Боевой клич/);
});

test("escapes game-provided strings before rendering HTML", () => {
  const html = render({
    name: '<img src=x onerror=alert(1)>',
    roleName: "<script>alert(1)</script>",
    items: [{ name: '<svg onload="alert(1)">', slot: "weapon" }]
  });

  assert.doesNotMatch(html, /<script>/);
  assert.doesNotMatch(html, /<img src=x/);
  assert.doesNotMatch(html, /<svg onload=/);
  assert.match(html, /&lt;script&gt;/);
});

test("handles missing hero payload", () => {
  assert.match(render(null), /Сведения о герое не предоставлены/);
});
