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
    shortDate: value => String(value ?? ""),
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
