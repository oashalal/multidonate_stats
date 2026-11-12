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

  return Object.freeze({ getTimeTickIndices });
});
