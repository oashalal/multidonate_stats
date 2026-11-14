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
    $: (selector, root) => root.querySelector(selector),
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
  vm.runInContext(source + "\nwindow.__testRenderAuctionItemProfile = renderAuctionItemProfile;\nwindow.__testAuctionLineChart = auctionLineChart;\nwindow.__testBindAuctionChartControls = bindAuctionChartControls;\nwindow.__testBuildAuctionChartPath = buildAuctionChartPath;", sandbox, { filename: "auction-items.js" });
  return { ...sandbox.window.auctionItemStats, renderProfile: sandbox.window.__testRenderAuctionItemProfile, renderLineChart: sandbox.window.__testAuctionLineChart, bindChartControls: sandbox.window.__testBindAuctionChartControls, buildChartPath: sandbox.window.__testBuildAuctionChartPath };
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
    cohort_history: { hour: [] },
  }, "hour", "average_price", "new_lots");
  assert.ok(html.includes('data-auction-chart-period="hour"'), html);
  assert.ok(html.includes("1 час"), html);
  assert.ok(html.includes('data-auction-chart-data-mode="new_lots" aria-pressed="true"'), html);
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
  assert.ok(html.includes('data-auction-chart-hit-area tabindex="0" role="slider"'), html);
  assert.ok(!html.includes("auction-chart-dot"), html);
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


test("market analytics use one large chart with a selectable statistic", () => {
  const renderer = loadAuctionRenderer();
  const html = renderer.render({
    counts: {},
    market_analytics: {
      current: { active_lots: 3, total_quantity: 5, gross_asking_value: 600,
        average_unit_price: 120, median_unit_price: 100, active_sellers: 2 },
      history_point_count: 2,
      history: [
        { observed_at: "2026-11-14T10:00:00Z", median_unit_price: 90, average_unit_price: 100,
          active_lots: 2, total_quantity: 3, gross_asking_value: 300, active_sellers: 1, active_items: 2 },
        { observed_at: "2026-11-14T10:02:00Z", median_unit_price: 100, average_unit_price: 120,
          active_lots: 3, total_quantity: 5, gross_asking_value: 600, active_sellers: 2, active_items: 2 },
      ],
      slots: [], rarities: [], top_items: [],
    },
    price_movers: { minimum_points: 3, increased: [], decreased: [] },
  });
  assert.equal((html.match(/class="auction-line-chart"/g) || []).length, 1, html);
  assert.ok(html.includes("data-auction-market-metric"), html);
  assert.ok(html.includes('value="gross_asking_value"'), html);
  assert.ok(html.includes("data-auction-chart-crosshair"), html);
  assert.ok(html.includes("data-chart-points="), html);
});

test("item search and selected profile render before market analytics; search cards stay minimal", () => {
  const renderer = loadAuctionRenderer();
  const html = renderer.render({ counts: {}, market_analytics: {}, price_movers: {} });
  assert.ok(html.indexOf("<h2>Поиск предметов</h2>") < html.indexOf("<h2>Аналитика рынка</h2>"), html);
  assert.ok(html.includes("auction-item-profile"), html);
  assert.ok(!html.includes("Средняя / шт."), html);
  assert.ok(!html.includes("точек hist"), html);
});

test("short item chart periods explain the new-listing cohort rather than all active lots", () => {
  const renderer = loadAuctionRenderer();
  const html = renderer.renderProfile({
    available: true,
    item: { item_id: "sword", name: "Меч" },
    current: { lot_count: 2, total_quantity: 3, average_price: 50, gross_asking_value: 150 },
    history: [{ observed_at: "2026-11-14T10:00:00Z", average_price: 200, active_lots: 9 }],
    cohort_history: {
      day: [{ observed_at: "2026-11-14T10:00:00Z", average_price: 50, active_lots: 2, total_quantity: 3 }],
    },
    history_point_count: 1,
  }, "day", "average_price", "new_lots");
  assert.ok(html.includes("впервые замеченные внутри скользящего окна"), html);
  assert.ok(html.includes("новых активных лотов"), html);
  assert.ok(html.includes("Более старые объявления не влияют"), html);
  assert.ok(html.includes("data-auction-chart-period=\"day\""), html);
});

test("selected item profile shows per-enhancement current price detail", () => {
  const renderer = loadAuctionRenderer();
  const html = renderer.renderProfile({
    available: true,
    item: { item_id: "sword", name: "Меч" },
    current: { lot_count: 2, total_quantity: 3, average_price: 50, gross_asking_value: 150, priced_lots: 2 },
    enhancement_distribution: [{ enhancement: 0, lot_count: 2 }],
    enhancement_prices: [
      { enhancement: 0, lot_count: 2, total_quantity: 3, average_price: 50, min_price: 40, max_price: 60 },
    ],
    has_enhancement: false,
    history: [],
    history_point_count: 4,
  });
  assert.ok(html.includes("Средняя цена за штуку"), html);
  assert.ok(html.includes("Лоты по уровню заточки"), html);
  assert.ok(html.includes("40–60"), html);
});


test("auction chart positions points by elapsed time and shows five evenly spaced time labels", () => {
  const renderer = loadAuctionRenderer();
  const html = renderer.renderLineChart([
    { observed_at: "2026-11-14T10:09:00Z", value: 90 },
    { observed_at: "2026-11-14T10:01:00Z", value: 20 },
    { observed_at: "2026-11-14T10:00:00Z", value: 10 },
  ], "value", "Цена", "");

  const pointMatch = html.match(/data-chart-points='([^']+)'/);
  assert.ok(pointMatch, html);
  const points = JSON.parse(pointMatch[1]);
  assert.equal(points.length, 3);
  const x = points.map(point => point.x);
  assert.ok(Math.abs(x[0] - 82) < 0.01, JSON.stringify(x));
  assert.ok(Math.abs(x[1] - (82 + 894 / 9)) < 0.01, JSON.stringify(x));
  assert.ok(Math.abs(x[2] - 976) < 0.01, JSON.stringify(x));
  assert.ok(x[1] < 250, "точка через минуту должна быть близко к началу девятиминутного интервала");

  const ticks = [...html.matchAll(/data-chart-time-tick="1" data-chart-time="([^"]+)" data-chart-x="([^"]+)"/g)];
  assert.equal(ticks.length, 5, html);
  const timestamps = ticks.map(match => Date.parse(match[1]));
  const intervals = timestamps.slice(1).map((value, index) => value - timestamps[index]);
  assert.ok(intervals.every(value => value === intervals[0]), JSON.stringify(intervals));
  assert.deepEqual(ticks.map(match => Number(match[2])), [82, 305.5, 529, 752.5, 976]);
});

test("auction chart keeps duplicate timestamps at the same horizontal coordinate", () => {
  const renderer = loadAuctionRenderer();
  const html = renderer.renderLineChart([
    { observed_at: "2026-11-14T10:00:00Z", value: 12 },
    { observed_at: "2026-11-14T10:00:00Z", value: 18 },
  ], "value", "Цена", "");
  const points = JSON.parse(html.match(/data-chart-points='([^']+)'/)[1]);
  assert.equal(points.length, 2);
  assert.equal(points[0].x, points[1].x);
  assert.equal((html.match(/data-chart-time-tick="1"/g) || []).length, 5);
});


test("auction item history uses one large chart with a selectable metric", () => {
  const renderer = loadAuctionRenderer();
  const html = renderer.renderProfile({
    available: true,
    item: { item_id: "sword", name: "Меч" },
    current: {},
    history: [
      { observed_at: "2026-11-14T10:00:00Z", average_price: 35, active_lots: 4, total_quantity: 8 },
      { observed_at: "2026-11-14T10:02:00Z", average_price: 42, active_lots: 5, total_quantity: 11 },
    ],
  });

  assert.equal((html.match(/class="auction-line-chart"/g) || []).length, 1, html);
  assert.equal((html.match(/class="auction-chart-single"/g) || []).length, 1, html);
  assert.ok(html.includes('data-auction-chart-metric'), html);
  assert.ok(html.includes('data-auction-chart-metric="average_price" aria-pressed="true"'), html);
  assert.ok(html.includes('data-auction-chart-metric="active_lots"'), html);
  assert.ok(html.includes('data-auction-chart-metric="total_quantity"'), html);
  assert.ok(html.includes("Средняя цена за штуку"), html);
  assert.ok(html.includes('data-auction-chart-period="week"'), html);
});

test("auction item history metric selection changes the graph's data series", () => {
  const renderer = loadAuctionRenderer();
  const profile = {
    available: true,
    item: { item_id: "sword", name: "Меч" },
    current: {},
    history: [
      { observed_at: "2026-11-14T10:00:00Z", average_price: 35, active_lots: 4, total_quantity: 8 },
    ],
  };
  const lotsHtml = renderer.renderProfile(profile, "all", "active_lots");
  assert.equal((lotsHtml.match(/class="auction-line-chart"/g) || []).length, 1, lotsHtml);
  assert.ok(lotsHtml.includes("<h4>Активные лоты</h4>"), lotsHtml);
  assert.ok(lotsHtml.includes('data-auction-chart-metric="active_lots" aria-pressed="true"'), lotsHtml);
});


test("auction item history can switch between new listings and overall market statistics", () => {
  const renderer = loadAuctionRenderer();
  const profile = {
    available: true,
    item: { item_id: "sword", name: "Меч" },
    current: {},
    history: [
      { observed_at: "2026-11-14T10:00:00Z", average_price: 35, active_lots: 14, total_quantity: 28 },
      { observed_at: "2026-11-14T10:02:00Z", average_price: 42, active_lots: 18, total_quantity: 37 },
    ],
    cohort_history: {
      week: [
        { observed_at: "2026-11-14T10:00:00Z", average_price: 20, active_lots: 2, total_quantity: 4 },
        { observed_at: "2026-11-14T10:02:00Z", average_price: 22, active_lots: 3, total_quantity: 5 },
      ],
    },
  };

  const overall = renderer.renderProfile(profile, "all", "active_lots", "overall");
  assert.ok(overall.includes('data-auction-chart-data-mode="overall" aria-pressed="true"'), overall);
  assert.ok(overall.includes("Общая динамика всех активных объявлений"), overall);
  assert.ok(overall.includes("<h4>Активные лоты</h4>"), overall);
  assert.ok(overall.includes('data-auction-chart-period="all"'), overall);
  assert.ok(overall.includes('data-auction-chart-period="week"'), overall);

  const newLots = renderer.renderProfile(profile, "week", "active_lots", "new_lots");
  assert.ok(newLots.includes('data-auction-chart-data-mode="new_lots" aria-pressed="true"'), newLots);
  assert.ok(newLots.includes("Количество новых активных лотов"), newLots);
  assert.ok(newLots.includes("впервые замеченные внутри скользящего окна"), newLots);
  assert.ok(!newLots.includes('data-auction-chart-period="all"'), newLots);
  assert.ok(newLots.includes('data-auction-chart-period="week"'), newLots);
});


test("auction item chart controls update metric, period and data mode without rebuilding the item profile", () => {
  const renderer = loadAuctionRenderer();
  const now = new Date().toISOString();
  const profile = {
    available: true,
    item: { item_id: "sword", name: "Меч" },
    current: {},
    history: [{ observed_at: now, average_price: 25, active_lots: 4, total_quantity: 8 }],
    cohort_history: {
      week: [{ observed_at: now, average_price: 20, active_lots: 2, total_quantity: 3 }],
      day: [{ observed_at: now, average_price: 22, active_lots: 3, total_quantity: 5 }],
      hour: [{ observed_at: now, average_price: 24, active_lots: 4, total_quantity: 7 }],
    },
  };
  const chartBox = { innerHTML: "" };
  const listeners = {};
  const target = {
    dataset: { auctionChartDataMode: "overall", auctionChartMetric: "average_price", auctionChartPeriod: "all" },
    __auctionProfile: profile,
    innerHTML: "profile-shell-stays",
    addEventListener(type, callback) { listeners[type] = callback; },
    contains(element) { return Boolean(element && element.isChartControl); },
    querySelector(selector) { return selector === ".auction-item-chart-history" ? chartBox : null; },
  };
  const root = { querySelector(selector) { return selector === "#auction-item-profile" ? target : null; } };
  renderer.bindChartControls(root);

  const click = dataset => {
    const button = { isChartControl: true, dataset };
    const event = {
      target: { closest: () => button },
      prevented: false,
      preventDefault() { this.prevented = true; },
    };
    listeners.click(event);
    assert.equal(event.prevented, true);
  };

  click({ auctionChartMetric: "active_lots" });
  assert.equal(target.dataset.auctionChartMetric, "active_lots");
  assert.ok(chartBox.innerHTML.includes('data-auction-chart-metric="active_lots" aria-pressed="true"'));
  assert.ok(chartBox.innerHTML.includes("<h4>Активные лоты</h4>"));

  click({ auctionChartDataMode: "new_lots" });
  assert.equal(target.dataset.auctionChartDataMode, "new_lots");
  assert.equal(target.dataset.auctionChartPeriod, "week");
  assert.ok(chartBox.innerHTML.includes('data-auction-chart-data-mode="new_lots" aria-pressed="true"'));
  assert.ok(chartBox.innerHTML.includes("Количество новых активных лотов"));

  click({ auctionChartPeriod: "hour" });
  assert.equal(target.dataset.auctionChartPeriod, "hour");
  assert.ok(chartBox.innerHTML.includes('data-auction-chart-period="hour" aria-pressed="true"'));
  assert.equal(target.innerHTML, "profile-shell-stays");
});

test("new-lot mode falls back to the longest available cohort when period is all", () => {
  const renderer = loadAuctionRenderer();
  const html = renderer.renderProfile({
    available: true,
    item: { item_id: "sword", name: "Меч" },
    current: {},
    history: [],
    cohort_history: {
      week: [{ observed_at: "2026-11-14T10:00:00Z", average_price: 20, active_lots: 2, total_quantity: 4 }],
    },
  }, "all", "average_price", "new_lots");

  assert.ok(html.includes('data-auction-chart-data-mode="new_lots" aria-pressed="true"'), html);
  assert.ok(html.includes('data-auction-chart-period="week"'), html);
  assert.ok(html.includes("Средняя цена за штуку"), html);
});


test("auction chart data and metric choices stay visible as segmented buttons", () => {
  const renderer = loadAuctionRenderer();
  const html = renderer.renderProfile({
    available: true,
    item: { item_id: "sword", name: "Меч" },
    current: {},
    history: [
      { observed_at: "2026-11-14T10:00:00Z", average_price: 30, active_lots: 3, total_quantity: 7 },
    ],
  });

  assert.ok(html.includes('class="auction-chart-toolbar auction-chart-toolbar-stacked"'), html);
  assert.ok(html.indexOf('Общая динамика всех активных объявлений') < html.indexOf('class="auction-history-chart-controls"'), html);
  assert.ok(html.includes('class="auction-item-chart-history"'), html);
  assert.ok(html.includes('role="group" aria-label="Тип данных истории аукциона"'), html);
  assert.ok(html.includes('data-auction-chart-data-mode="overall"'), html);
  assert.ok(html.includes('data-auction-chart-data-mode="new_lots"'), html);
  assert.ok(html.includes('role="group" aria-label="Показатель истории аукциона"'), html);
  assert.ok(html.includes('class="auction-history-chart-choice"><span>Период</span><div class="auction-chart-periods" role="group" aria-label="Период истории аукциона"'), html);
  assert.ok(html.includes('data-auction-chart-metric="average_price"'), html);
  assert.ok(html.includes('data-auction-chart-metric="active_lots"'), html);
  assert.ok(html.includes('data-auction-chart-metric="total_quantity"'), html);
  assert.ok(!html.includes('<select data-auction-chart-data-mode'), html);
  assert.ok(!html.includes('<select data-auction-chart-metric'), html);
});


test("dense auction series use a shape-preserving smooth curve without visible point markers", () => {
  const renderer = loadAuctionRenderer();
  const points = Array.from({ length: 60 }, (_, index) => ({
    observed_at: new Date(Date.UTC(2026, 10, 14, 10, index)).toISOString(),
    value: 100 + Math.sin(index / 4) * 12 + (index % 9 === 0 ? 4 : 0),
  }));
  const html = renderer.renderLineChart(points, "value", "Цена");
  const path = html.match(/<path d="([^"]+)" class="auction-chart-line"/)?.[1];
  assert.ok(path, html);
  assert.match(path, / C/, "dense series should use cubic Bezier segments");
  assert.equal((path.match(/ C/g) || []).length, points.length - 1);
  assert.ok(!html.includes("auction-chart-dot"), "point markers must be absent");
  assert.ok(!html.includes("data-auction-chart-point"), "point marker nodes must be absent");
  assert.ok(!html.includes("auction-chart-active-dot"), "hover dots must be absent");
  assert.ok(html.includes('data-auction-chart-hit-area tabindex="0" role="slider"'));
  const chartPoints = JSON.parse(html.match(/data-chart-points='([^']+)'/)[1]);
  assert.equal(chartPoints.length, points.length, "all source samples remain available for tooltips");
});

test("small auction series stay linear and have no visible point markers", () => {
  const renderer = loadAuctionRenderer();
  const html = renderer.renderLineChart([
    { observed_at: "2026-11-14T10:00:00Z", value: 10 },
    { observed_at: "2026-11-14T10:01:00Z", value: 14 },
    { observed_at: "2026-11-14T10:02:00Z", value: 12 },
  ], "value", "Цена");
  const path = html.match(/<path d="([^"]+)" class="auction-chart-line"/)?.[1];
  assert.match(path, /^M[^C]+ L/);
  assert.ok(!html.includes("auction-chart-dot"));
  assert.ok(!html.includes("auction-chart-active-dot"));
});

test("smoothing falls back to straight segments when timestamps duplicate", () => {
  const renderer = loadAuctionRenderer();
  const points = Array.from({ length: 30 }, (_, index) => ({
    x: index === 15 ? 14 : index,
    y: 100 + Math.sin(index / 3) * 10,
  }));
  const path = renderer.buildChartPath(points, 24);
  assert.ok(!path.includes(" C"));
  assert.ok(path.includes(" L"));
});
