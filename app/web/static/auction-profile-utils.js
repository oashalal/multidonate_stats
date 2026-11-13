"use strict";

(function exposeAuctionProfitUtils(root) {
  function nonNegativeInteger(value) {
    const number = Number(value);
    return Number.isFinite(number) && number > 0 ? Math.floor(number) : 0;
  }

  function optionalNonNegativeNumber(value) {
    if (value === null || value === undefined || String(value).trim() === "") return null;
    const number = Number(value);
    return Number.isFinite(number) && number >= 0 ? number : null;
  }

  function calculateTradeResult(options = {}) {
    const disappearedQuantity = nonNegativeInteger(options.disappearedQuantity);
    const activeQuantity = nonNegativeInteger(options.activeQuantity);
    const startingStock = nonNegativeInteger(options.startingStock);
    const purchaseQuantity = Math.max(
      0,
      disappearedQuantity + activeQuantity - startingStock,
    );
    const unitPurchasePrice = optionalNonNegativeNumber(options.purchasePrice);
    const grossProceeds = optionalNonNegativeNumber(options.grossProceeds);
    const pricingComplete = options.pricingComplete !== false;
    const purchaseCost = purchaseQuantity === 0
      ? 0
      : unitPurchasePrice === null
        ? null
        : purchaseQuantity * unitPurchasePrice;
    const cashResult = pricingComplete && grossProceeds !== null && purchaseCost !== null
      ? grossProceeds - purchaseCost
      : null;

    return {
      disappearedQuantity,
      activeQuantity,
      startingStock,
      purchaseQuantity,
      unitPurchasePrice,
      purchaseCost,
      grossProceeds,
      pricingComplete,
      cashResult,
    };
  }

  const api = Object.freeze({ calculateTradeResult });
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root) root.auctionProfitUtils = api;
})(typeof window !== "undefined" ? window : null);
