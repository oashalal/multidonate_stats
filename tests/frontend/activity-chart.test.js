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
