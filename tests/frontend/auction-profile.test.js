"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { calculateTradeResult } = require("../../app/web/static/auction-profile-utils.js");

test("trade-cycle estimate accounts for opening stock, current inventory, and whole-lot proceeds", () => {
  const result = calculateTradeResult({
    disappearedQuantity: 200,
    activeQuantity: 15,
    startingStock: 10,
    purchasePrice: 300,
    grossProceeds: 100000,
    pricingComplete: true,
  });

  assert.equal(result.purchaseQuantity, 205);
  assert.equal(result.purchaseCost, 61500);
  assert.equal(result.cashResult, 38500);
});

test("no purchase price is needed when no replenishment is required", () => {
  const result = calculateTradeResult({
    disappearedQuantity: 4,
    activeQuantity: 2,
    startingStock: 10,
    purchasePrice: "",
    grossProceeds: 1250,
  });

  assert.equal(result.purchaseQuantity, 0);
  assert.equal(result.purchaseCost, 0);
  assert.equal(result.cashResult, 1250);
});

test("cash result is hidden when some disappeared lots have no price", () => {
  const result = calculateTradeResult({
    disappearedQuantity: 8,
    activeQuantity: 3,
    startingStock: 1,
    purchasePrice: 20,
    grossProceeds: 140,
    pricingComplete: false,
  });

  assert.equal(result.purchaseQuantity, 10);
  assert.equal(result.purchaseCost, 200);
  assert.equal(result.cashResult, null);
});

test("invalid and negative values are handled as zero or unavailable", () => {
  const result = calculateTradeResult({
    disappearedQuantity: "invalid",
    activeQuantity: -5,
    startingStock: -2,
    purchasePrice: -10,
    grossProceeds: "unknown",
  });

  assert.equal(result.purchaseQuantity, 0);
  assert.equal(result.purchaseCost, 0);
  assert.equal(result.cashResult, null);
});
