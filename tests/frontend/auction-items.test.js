"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function loadAuctionRenderer() {
  const source = fs.readFileSync(
    path.join(__dirname, "../../app/web/static/auction-items.js"),
    "utf8",
  );
  const sandbox = {
    window: { activityChartUtils: require("../../app/web/static/activity-chart-utils.js") },
    numberText: value => String(value ?? 0),
    metric: (label, value) => `<div>${label}: ${value}</div>`,
    empty: title => `<div>${title}</div>`,
    table: (_headers, rows, emptyText) => rows?.length ? "<table></table>" : `<div>${emptyText}</div>`,
    escapeHtml: value => String(value ?? ""),
    SLOT_LABELS: {},
    RARITY_LABELS: {},
    shortDate: value => String(value ?? ""),
    dateText: value => String(value ?? ""),
  };
  vm.createContext(sandbox);
  vm.runInContext(source + "\nwindow.__testRenderAuctionItemProfile = renderAuctionItemProfile;", sandbox, { filename: "auction-items.js" });
  return { ...sandbox.window.auctionItemStats, renderProfile: sandbox.window.__testRenderAuctionItemProfile };
}

test("seller revenue ranking stays hidden while auction market sections render", () => {
  const renderer = loadAuctionRenderer();
  const html = renderer.render({
    counts: { catalog_items: 12, active_lots: 34, sellers: 8, market_samples: 56 },
    theoretical_revenue: {
      available: true,
      commission_percent: 5,
      players: [{
        seller_login: "seller_should_stay_hidden",
        seller_name: "Hidden Seller",
        active_lots: 3,
        priced_lots: 3,
        gross_revenue: 500,
        sales_commission: 25,
        net_revenue: 475,
      }],
    },
    price_movers: { minimum_points: 3, increased: [], decreased: [] },
  });

  assert.ok(html.includes("Предметов в каталоге"), html);
  assert.ok(html.includes("Сильнее всего подорожали"), html);
  assert.ok(!html.includes("Теоретическая выручка игроков"), html);
  assert.ok(!html.includes("seller_should_stay_hidden"), html);
  assert.ok(!html.includes("Hidden Seller"), html);
});

test("auction item charts offer a last-hour period", () => {
  const renderer = loadAuctionRenderer();
  const html = renderer.renderProfile({
    available: true,
    item: { item_id: "test_item", name: "Тестовый предмет" },
    current: {},
    history: [],
  });
  assert.ok(html.includes('data-auction-chart-period="hour"'), html);
  assert.ok(html.includes("За последний час"), html);
});


test("market analytics render summary, period controls, charts and accessible hover points", () => {
  const renderer = loadAuctionRenderer();
  const html = renderer.render({
    counts: { catalog_items: 3, active_lots: 4, sellers: 2, market_samples: 5, market_snapshots: 3 },
    market_analytics: {
      current: {
        active_lots: 4, total_quantity: 6, gross_asking_value: 900,
        average_unit_price: 150, median_unit_price: 140, active_sellers: 2,
      },
      history_point_count: 2,
      history: [
        { observed_at: "2026-11-14T10:00:00Z", median_unit_price: 120, average_unit_price: 130,
          active_lots: 3, gross_asking_value: 500, active_sellers: 2 },
        { observed_at: "2026-11-14T10:02:00Z", median_unit_price: 140, average_unit_price: 150,
          active_lots: 4, gross_asking_value: 900, active_sellers: 2 },
      ],
      slots: [{ key: "weapon", active_lots: 3 }],
      rarities: [{ key: "rare", active_lots: 2 }],
      top_items: [{ item_id: "sword", item_name: "Меч", active_lots: 2, total_quantity: 3, gross_asking_value: 600 }],
    },
    price_movers: { minimum_points: 3, increased: [], decreased: [] },
  });
  assert.ok(html.includes("Аналитика рынка"), html);
  assert.ok(html.includes('data-auction-market-period="hour"'), html);
  assert.ok(html.includes("Медианная цена за штуку"), html);
  assert.ok(html.includes('data-auction-chart-point="1"'), html);
  assert.ok(html.includes("Предметы с наибольшей суммой витрины"), html);
  assert.ok(html.includes('data-auction-item="sword"'), html);
});

test("auction item browser exposes sorting, reset and pagination controls", () => {
  const renderer = loadAuctionRenderer();
  const html = renderer.render({ counts: {}, price_movers: {} });
  assert.ok(html.includes('id="auction-item-sort"'), html);
  assert.ok(html.includes('value="price-high"'), html);
  assert.ok(html.includes("Сбросить фильтры"), html);
  assert.ok(html.includes('id="auction-item-results-footer"'), html);
});
