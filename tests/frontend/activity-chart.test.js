"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { getTimeTickIndices } = require("../../app/web/static/activity-chart-utils.js");

test("24 hourly points receive labels every six hours and at the end", () => {
  assert.deepEqual(getTimeTickIndices(24, 6), [0, 6, 12, 18, 23]);
});

test("30 daily points receive labels every six days and at the end", () => {
  assert.deepEqual(getTimeTickIndices(30, 6), [0, 6, 12, 18, 24, 29]);
});

test("short series keeps both endpoints without duplicate labels", () => {
  assert.deepEqual(getTimeTickIndices(4, 6), [0, 3]);
  assert.deepEqual(getTimeTickIndices(1, 6), [0]);
});

test("empty and invalid lengths produce no tick labels", () => {
  assert.deepEqual(getTimeTickIndices(0, 6), []);
  assert.deepEqual(getTimeTickIndices(-3, 6), []);
  assert.deepEqual(getTimeTickIndices("not-a-number", 6), []);
});

test("invalid intervals safely fall back to one point", () => {
  assert.deepEqual(getTimeTickIndices(4, 0), [0, 1, 2, 3]);
});

const { filterHistoryByPeriod } = require("../../app/web/static/activity-chart-utils.js");

test("all-time period keeps the complete history", () => {
  const history = [
    { observed_at: "2020-01-01T00:00:00Z" },
    { observed_at: "2026-11-12T00:00:00Z" },
  ];
  assert.deepEqual(filterHistoryByPeriod(history, "all", Date.parse("2026-11-13T00:00:00Z")), history);
});

test("week period keeps points from the last seven days, including the boundary", () => {
  const now = Date.parse("2026-11-13T12:00:00Z");
  const history = [
    { id: "older", observed_at: new Date(now - 7 * 24 * 60 * 60 * 1000 - 1).toISOString() },
    { id: "boundary", observed_at: new Date(now - 7 * 24 * 60 * 60 * 1000).toISOString() },
    { id: "recent", observed_at: new Date(now - 60 * 60 * 1000).toISOString() },
  ];
  assert.deepEqual(filterHistoryByPeriod(history, "week", now).map(row => row.id), ["boundary", "recent"]);
});

test("day period keeps only the last 24 hours", () => {
  const now = Date.parse("2026-11-13T12:00:00Z");
  const history = [
    { id: "older", observed_at: new Date(now - 24 * 60 * 60 * 1000 - 1).toISOString() },
    { id: "boundary", observed_at: new Date(now - 24 * 60 * 60 * 1000).toISOString() },
    { id: "recent", observed_at: new Date(now - 10 * 60 * 1000).toISOString() },
  ];
  assert.deepEqual(filterHistoryByPeriod(history, "day", now).map(row => row.id), ["boundary", "recent"]);
});

test("unknown periods and invalid clocks safely fall back to all history", () => {
  const history = [{ observed_at: "not-a-date" }, { observed_at: "2026-11-13T00:00:00Z" }];
  assert.deepEqual(filterHistoryByPeriod(history, "unknown", 0), history);
  assert.deepEqual(filterHistoryByPeriod(history, "day", Number.NaN), history);
  assert.deepEqual(filterHistoryByPeriod(null, "day", 0), []);
});

test("hour period keeps only points from the last 60 minutes, including the boundary", () => {
  const now = Date.parse("2026-11-14T00:00:00Z");
  const history = [
    { id: "older", observed_at: new Date(now - 60 * 60 * 1000 - 1).toISOString() },
    { id: "boundary", observed_at: new Date(now - 60 * 60 * 1000).toISOString() },
    { id: "recent", observed_at: new Date(now - 5 * 60 * 1000).toISOString() },
  ];
  assert.deepEqual(filterHistoryByPeriod(history, "hour", now).map(row => row.id), ["boundary", "recent"]);
});
