(function (root, factory) {
  const api = factory();

  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
  if (root) {
    root.activityChartUtils = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  function getTimeTickIndices(pointCount, interval = 6) {
    const countValue = Number(pointCount);
    const intervalValue = Number(interval);
    const count = Number.isFinite(countValue) ? Math.max(0, Math.floor(countValue)) : 0;
    const step = Number.isFinite(intervalValue) ? Math.max(1, Math.floor(intervalValue)) : 1;

    if (count === 0) return [];

    const indices = [];
    for (let index = 0; index < count; index += step) {
      indices.push(index);
    }

    const lastIndex = count - 1;
    if (indices[indices.length - 1] !== lastIndex) {
      indices.push(lastIndex);
    }
    return indices;
  }

  const HISTORY_PERIODS_MS = Object.freeze({
    hour: 60 * 60 * 1000,
    day: 24 * 60 * 60 * 1000,
    week: 7 * 24 * 60 * 60 * 1000,
  });

  function filterHistoryByPeriod(points, period = "all", nowMs = Date.now()) {
    const rows = Array.isArray(points) ? points : [];
    const duration = HISTORY_PERIODS_MS[period];
    if (!duration) return rows.slice();

    const currentTime = Number(nowMs);
    if (!Number.isFinite(currentTime)) return rows.slice();

    const cutoff = currentTime - duration;
    return rows.filter(point => {
      const timestamp = Date.parse(point && point.observed_at);
      return Number.isFinite(timestamp) && timestamp >= cutoff;
    });
  }

  return Object.freeze({ getTimeTickIndices, filterHistoryByPeriod });
});
