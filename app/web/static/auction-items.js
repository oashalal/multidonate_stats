
function renderAuctionBreakdown(title, rows) {
  const items = Array.isArray(rows) ? rows.slice(0, 7) : [];
  if (!items.length) return '<section class="auction-breakdown"><h4>' + escapeHtml(title) +
    '</h4>' + empty("Пока нет данных для распределения.") + '</section>';
  const max = Math.max(1, ...items.map(row => Number(row.active_lots) || 0));
  return '<section class="auction-breakdown"><h4>' + escapeHtml(title) + '</h4><div class="auction-breakdown-list">' +
    items.map(row => {
      const label = row.key === "unknown" ? "Не указано" :
        title === "По типу предмета" ? (SLOT_LABELS[row.key] || row.key) :
        (RARITY_LABELS[row.key] || row.key);
      const count = Number(row.active_lots) || 0;
      const width = Math.max(0, Math.min(100, count / max * 100));
      return '<div class="auction-breakdown-row"><span>' + escapeHtml(label) + '</span>' +
        '<span class="auction-breakdown-track"><i style="width:' + width.toFixed(1) + '%"></i></span>' +
        '<b>' + numberText(count) + '</b></div>';
    }).join("") + '</div></section>';
}

function renderAuctionMarketAnalytics(analytics, period = "all", metricKey = "median_unit_price") {
  const current = analytics.current || {};
  const history = Array.isArray(analytics.history) ? analytics.history : [];
  const filtered = window.activityChartUtils
    ? window.activityChartUtils.filterHistoryByPeriod(history, period)
    : history;
  const periods = [
    ["hour", "1 час"], ["day", "24 часа"], ["week", "7 дней"], ["all", "Всё время"],
  ];
  const metrics = [
    ["median_unit_price", "Медианная цена за штуку", ""],
    ["average_unit_price", "Средняя цена за штуку", ""],
    ["active_lots", "Активные лоты", " лотов"],
    ["total_quantity", "Количество предметов", " шт."],
    ["gross_asking_value", "Сумма цен витрины", ""],
    ["active_sellers", "Активные продавцы", " игроков"],
    ["active_items", "Представлено предметов", " предметов"],
  ];
  const selectedMetric = metrics.find(row => row[0] === metricKey) || metrics[0];
  let html = '<section class="panel content-panel auction-market-analytics-card">' +
    '<div class="panel-head"><div><h2>Аналитика рынка</h2><p>Сводные наблюдения за активной витриной; цены — цены объявлений, не сделки</p></div>' +
    '<span class="count-chip">' + numberText(analytics.history_point_count || history.length) + ' срезов</span></div>';
  html += '<div class="metric-grid auction-market-metrics auction-analytics-metrics">' +
    metric("Активные лоты", numberText(current.active_lots || 0)) +
    metric("Единиц выставлено", numberText(current.total_quantity || 0)) +
    metric("Сумма цен лотов", numberText(current.gross_asking_value || 0)) +
    metric("Средняя цена / шт.", numberText(current.average_unit_price)) +
    metric("Медиана / шт.", numberText(current.median_unit_price)) +
    metric("Активных продавцов", numberText(current.active_sellers || 0)) +
    '</div>';
  html += '<div class="auction-chart-toolbar auction-market-chart-toolbar"><div><h3>Динамика рынка</h3><p>Наведи курсор на любую точку по горизонтали графика — покажем ближайший срез</p></div>' +
    '<div class="auction-market-chart-controls"><label><span>Показатель</span><select data-auction-market-metric>';
  html += metrics.map(row =>
    '<option value="' + row[0] + '"' + (selectedMetric[0] === row[0] ? ' selected' : '') + '>' +
    escapeHtml(row[1]) + '</option>'
  ).join("");
  html += '</select></label><div class="auction-chart-periods" role="group" aria-label="Период общей аналитики">';
  html += periods.map(([key, label]) =>
    '<button type="button" class="auction-chart-period' + (period === key ? ' is-active' : '') +
    '" data-auction-market-period="' + key + '" aria-pressed="' + (period === key ? 'true' : 'false') + '">' +
    label + '</button>'
  ).join("") + '</div></div></div>';
  if (filtered.length) {
    html += '<div class="auction-market-chart-single">' +
      auctionLineChart(filtered, selectedMetric[0], selectedMetric[1], selectedMetric[2]) +
      '</div>';
  } else {
    html += empty("История рынка пока не накоплена", "Новые срезы начнут появляться после первого полного цикла сбора аукциона.");
  }
  html += '<div class="auction-market-breakdowns">' +
    renderAuctionBreakdown("По типу предмета", analytics.slots) +
    renderAuctionBreakdown("По редкости", analytics.rarities) + '</div>';
  const topItems = Array.isArray(analytics.top_items) ? analytics.top_items : [];
  html += '<section class="auction-top-items"><div class="section-heading"><div><h3>Предметы с наибольшей суммой витрины</h3>' +
    '<p>Текущая сумма цен активных объявлений по каждому предмету</p></div></div>';
  if (topItems.length) {
    html += '<div class="auction-top-item-grid">' + topItems.slice(0, 8).map(item =>
      '<button type="button" class="auction-top-item" data-auction-item="' + escapeHtml(item.item_id) + '">' +
      '<strong>' + escapeHtml(item.item_name || item.item_id) + '</strong>' +
      '<span>' + numberText(item.gross_asking_value) + '</span>' +
      '<small>' + numberText(item.active_lots) + ' лотов · ' + numberText(item.total_quantity) + ' шт.</small></button>'
    ).join("") + '</div>';
  } else {
    html += empty("В активной витрине пока нет предметов.");
  }
  html += '</section><p class="auction-history-note">Один срез создаётся при изменении агрегатов рынка; неизменное состояние обновляет счётчик наблюдений и получает контрольную точку не чаще одного раза в пять минут. Сумма цен — сумма цен целых лотов; средняя и медианная цены рассчитаны за одну штуку, средняя взвешена по количеству. Старые таблицы и исторические точки предметов не пересчитываются.</p>';
  return html + '</section>';
}

function renderAuctionPriceMovementTable(rows, emptyText) {
  return table([
    {
      label: "Предмет",
      render: row => '<button type="button" class="text-link" data-auction-item="' +
        escapeHtml(row.item_id || "") + '" data-auction-enhancement="' +
        escapeHtml(row.enhancement_key || "unknown") + '">' +
        escapeHtml(row.item_name || row.item_id || "Неизвестный предмет") +
        '</button>' + (row.slot ? '<small class="cell-sub">' +
          escapeHtml(SLOT_LABELS[row.slot] || row.slot) + '</small>' : ""),
    },
    {
      label: "Заточка",
      render: row => row.enhancement == null ? "Не указана" : "+" + escapeHtml(row.enhancement),
    },
    {
      label: "Средняя: первая → последняя",
      render: row => numberText(row.first_price) + " → " + numberText(row.last_price),
    },
    {
      label: "Изменение",
      render: row => {
        const percent = Number(row.change_percent);
        const absolute = Number(row.change_absolute);
        const percentLabel = (percent > 0 ? "+" : "") + numberText(percent) + "%";
        const absoluteLabel = (absolute > 0 ? "+" : "") + numberText(absolute);
        return '<strong>' + escapeHtml(percentLabel) + '</strong><small class="cell-sub">' +
          escapeHtml(absoluteLabel) + '</small>';
      },
    },
    {
      label: "Мин / макс сейчас",
      render: row => numberText(row.min_price) + " / " + numberText(row.max_price),
    },
    {
      label: "Период",
      render: row => escapeHtml(shortDate(row.first_observed_at)) + " — " +
        escapeHtml(shortDate(row.last_observed_at)),
    },
    { label: "Точек истории", render: row => numberText(row.point_count) },
  ], rows || [], emptyText);
}

function renderAuctionRevenueRanking(ranking) {
  if (!ranking?.available) {
    return empty(
      "Рейтинг пока недоступен",
      "Ставка комиссии с продажи ещё не получена из общих настроек аукциона."
    );
  }
  return table([
    {
      label: "Игрок",
      render: row => '<button type="button" class="text-link" data-player="' +
        escapeHtml(row.seller_login) + '">' + escapeHtml(row.seller_name || row.seller_login) +
        '</button><small class="cell-sub">@' + escapeHtml(row.seller_login) + '</small>',
    },
    { label: "Лотов с ценой / всего", render: row => numberText(row.priced_lots) + " / " + numberText(row.active_lots) },
    { label: "До комиссии", render: row => numberText(row.gross_revenue) },
    { label: "Комиссия", render: row => numberText(row.sales_commission) },
    {
      label: "После комиссии",
      render: row => '<strong>' + escapeHtml(numberText(row.net_revenue)) + '</strong>',
    },
  ], ranking.players || [], "Пока нет активных лотов с известной ценой.");
}
function renderAuction(data) {
  const counts = data.counts || {};
  const movers = data.price_movers || {};
  const minimumPoints = Number(movers.minimum_points) || 3;

  let html = '<section class="panel content-panel auction-item-browser">';
  html += '<div class="panel-head"><div><h2>Поиск предметов</h2><p>Выбери предмет, чтобы открыть его цены, заточки и историю</p></div><span class="count-chip">' + numberText(counts.catalog_items || 0) + '</span></div>';
  html += '<label class="search auction-item-search"><span>⌕</span><input id="auction-item-search" type="search" placeholder="Название предмета или ID…" autocomplete="off"></label>';
  html += '<div class="auction-item-filters">';
  html += '<label><span>Редкость</span><select id="auction-item-rarity"><option value="">Все редкости</option></select></label>';
  html += '<label><span>Тип</span><select id="auction-item-slot"><option value="">Все типы</option></select></label>';
  html += '<label><span>Сортировка</span><select id="auction-item-sort">' +
    '<option value="activity">По активности</option><option value="recent">Недавно обновлялись</option>' +
    '<option value="name">По названию</option><option value="lots">Больше лотов</option>' +
    '<option value="price-low">Дешевле за штуку</option><option value="price-high">Дороже за штуку</option>' +
    '<option value="value">По сумме витрины</option></select></label>';
  html += '<button type="button" class="button secondary auction-filter-reset" data-auction-filter-reset>Сбросить фильтры</button>';
  html += '</div>';
  html += '<div id="auction-item-results" class="auction-item-results">' + empty("Загружаем список предметов…") + '</div>';
  html += '<div id="auction-item-results-footer" class="auction-item-results-footer"></div>';
  html += '<div id="auction-item-profile" class="auction-item-profile">' + empty("Выбери предмет", "Подробная карточка с текущей статистикой и графиками появится здесь.") + '</div></section>';


  html += '<section class="panel content-panel auction-market-summary"><div class="metric-grid auction-market-metrics">';
  html += metric("Предметов в каталоге", numberText(counts.catalog_items || 0));
  html += metric("Активных лотов", numberText(counts.active_lots || 0));
  html += metric("Продавцов", numberText(counts.sellers || 0));
  html += metric("Точек истории предметов", numberText(counts.market_samples || 0));
  html += metric("Срезов рынка", numberText(counts.market_snapshots || 0));
  html += '</div></section>';
  window.__auctionMarketAnalyticsData = data.market_analytics || {};
  html += '<div id="auction-market-analytics">' +
    renderAuctionMarketAnalytics(data.market_analytics || {}, "all") + '</div>';

  html += '<div class="chat-ranking-grid auction-price-movers">';
  html += '<section class="panel content-panel"><div class="panel-head"><div><h2>Сильнее всего подорожали</h2><p>Рост за 7 дней: от первой точки внутри периода до последней · минимум ' +
    minimumPoints + ' точек истории</p></div><span class="count-chip">Топ 5</span></div>';
  html += renderAuctionPriceMovementTable(
    movers.increased,
    'Пока нет активных позиций с ростом средней цены и минимум ' + minimumPoints + ' точками истории.'
  );
  html += '</section>';

  html += '<section class="panel content-panel"><div class="panel-head"><div><h2>Сильнее всего подешевели</h2><p>Снижение за 7 дней: от первой точки внутри периода до последней · минимум ' +
    minimumPoints + ' точек истории</p></div><span class="count-chip">Топ 5</span></div>';
  html += renderAuctionPriceMovementTable(
    movers.decreased,
    'Пока нет активных позиций со снижением средней цены и минимум ' + minimumPoints + ' точками истории.'
  );
  html += '</section></div>';

  html += '<p class="auction-history-note">Для изменения за 7 дней начальная цена берётся из самой ранней точки внутри семидневного окна, конечная — из последней. Если за это время нет ни одной точки, позиция не участвует. Счётчик точек и текущие минимальная/максимальная цены соответствуют карточке предмета с выбранной заточкой; счётчик показывает всю историю профиля. В рейтинг попадают только позиции с активными лотами; одинаковые состояния не создают новые точки.</p>';
  return html;
}

function buildAuctionChartPath(points, smoothThreshold = 24) {
  if (!Array.isArray(points) || points.length === 0) return "";
  const format = value => Number(value).toFixed(1);
  const linearPath = () => points.map((point, index) =>
    (index ? "L" : "M") + format(point.x) + "," + format(point.y)
  ).join(" ");
  if (points.length < smoothThreshold || points.length < 3) return linearPath();

  const h = [];
  const delta = [];
  for (let index = 0; index < points.length - 1; index++) {
    const dx = points[index + 1].x - points[index].x;
    if (!(dx > 0)) return linearPath();
    h.push(dx);
    delta.push((points[index + 1].y - points[index].y) / dx);
  }

  const tangent = new Array(points.length);
  const endpointTangent = (h0, h1, d0, d1) => {
    const value = ((2 * h0 + h1) * d0 - h0 * d1) / (h0 + h1);
    if (value * d0 <= 0) return 0;
    if (d0 * d1 < 0 && Math.abs(value) > Math.abs(3 * d0)) return 3 * d0;
    return value;
  };

  tangent[0] = endpointTangent(h[0], h[1], delta[0], delta[1]);
  tangent[points.length - 1] = endpointTangent(
    h[h.length - 1], h[h.length - 2],
    delta[delta.length - 1], delta[delta.length - 2]
  );
  for (let index = 1; index < points.length - 1; index++) {
    const previous = delta[index - 1];
    const next = delta[index];
    if (previous * next <= 0) {
      tangent[index] = 0;
    } else {
      const w1 = 2 * h[index] + h[index - 1];
      const w2 = h[index] + 2 * h[index - 1];
      tangent[index] = (w1 + w2) / (w1 / previous + w2 / next);
    }
  }

  // Fritsch-Carlson limiter preserves local extrema without spline overshoot.
  for (let index = 0; index < delta.length; index++) {
    if (Math.abs(delta[index]) < 1e-12) {
      tangent[index] = 0;
      tangent[index + 1] = 0;
      continue;
    }
    const alpha = tangent[index] / delta[index];
    const beta = tangent[index + 1] / delta[index];
    const magnitude = alpha * alpha + beta * beta;
    if (magnitude > 9) {
      const scale = 3 / Math.sqrt(magnitude);
      tangent[index] = scale * alpha * delta[index];
      tangent[index + 1] = scale * beta * delta[index];
    }
  }

  let path = "M" + format(points[0].x) + "," + format(points[0].y);
  for (let index = 0; index < points.length - 1; index++) {
    const first = points[index];
    const second = points[index + 1];
    const third = h[index] / 3;
    path += " C" + format(first.x + third) + "," + format(first.y + tangent[index] * third) +
      " " + format(second.x - third) + "," + format(second.y - tangent[index + 1] * third) +
      " " + format(second.x) + "," + format(second.y);
  }
  return path;
}

function auctionLineChart(points, key, title, suffix) {
  suffix = suffix || "";
  const series = (points || []).map(point => ({
    at: point.observed_at,
    time: new Date(point.observed_at).getTime(),
    value: point[key] == null ? null : Number(point[key]),
  })).filter(point => Number.isFinite(point.time) && Number.isFinite(point.value))
    .sort((a, b) => a.time - b.time);
  if (!series.length) return empty("Нет данных для графика «" + title.toLowerCase() + "».");

  const width = 1000, height = 340, left = 82, right = 24, top = 22, bottom = 54;
  let min = Math.min.apply(null, series.map(point => point.value));
  let max = Math.max.apply(null, series.map(point => point.value));
  if (min === max) {
    const pad = Math.max(Math.abs(max) * 0.1, 1);
    min -= pad;
    max += pad;
  } else {
    const pad = (max - min) * 0.08;
    min -= pad;
    max += pad;
  }
  const plotWidth = width - left - right;
  const plotHeight = height - top - bottom;
  const firstTime = series[0].time;
  const lastTime = series[series.length - 1].time;
  const timeSpan = lastTime - firstTime;
  const x = point => left + (timeSpan === 0 ? plotWidth / 2 : (point.time - firstTime) / timeSpan * plotWidth);
  const y = value => top + (max - value) / (max - min) * plotHeight;
  const chartCoordinates = series.map(point => ({ x: x(point), y: y(point.value) }));
  // Dense histories use a shape-preserving spline; all original samples remain available.
  const path = buildAuctionChartPath(chartCoordinates, 24);

  let grid = "";
  for (let index = 0; index < 5; index++) {
    const value = max - (max - min) * index / 4;
    const yy = top + plotHeight * index / 4;
    grid += '<g><line x1="' + left + '" y1="' + yy + '" x2="' + (width-right) + '" y2="' + yy + '" class="auction-chart-gridline"/>';
    grid += '<text x="' + (left-10) + '" y="' + (yy+7) + '" text-anchor="end" class="auction-chart-axis">' + escapeHtml(numberText(value)) + '</text></g>';
  }

  const axisLabel = timestamp => {
    const date = new Date(timestamp);
    if (timeSpan <= 24 * 60 * 60 * 1000) {
      return date.toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
    }
    if (timeSpan <= 14 * 24 * 60 * 60 * 1000) {
      return date.toLocaleString("ru-RU", {
        day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit",
      });
    }
    return date.toLocaleDateString("ru-RU", {
      day: "2-digit", month: "2-digit", year: "2-digit",
    });
  };
  const baselineY = top + plotHeight;
  let timeTicks = "";
  for (let index = 0; index < 5; index++) {
    const timestamp = firstTime + timeSpan * index / 4;
    const tickX = left + (timeSpan === 0 ? plotWidth / 2 : index / 4 * plotWidth);
    const anchor = index === 0 ? "start" : index === 4 ? "end" : "middle";
    const label = axisLabel(timestamp);
    timeTicks += '<g class="auction-chart-time-tick" data-chart-time-tick="1" data-chart-time="' +
      new Date(timestamp).toISOString() + '" data-chart-x="' + tickX.toFixed(1) + '">' +
      '<line x1="' + tickX.toFixed(1) + '" y1="' + baselineY + '" x2="' + tickX.toFixed(1) +
      '" y2="' + (baselineY + 5) + '" class="auction-chart-gridline"/>' +
      '<text x="' + tickX.toFixed(1) + '" y="' + (height - 12) + '" text-anchor="' + anchor +
      '" class="auction-chart-axis">' + escapeHtml(label) + '</text></g>';
  }

  const chartPoints = series.map(point => ({
    x: Number(x(point).toFixed(3)), y: Number(y(point.value).toFixed(3)), at: point.at, value: point.value,
  }));

  return '<section class="auction-chart-card">' +
    '<div class="auction-chart-head"><h4>' + escapeHtml(title) + '</h4><span>' + series.length + ' точек</span></div>' +
    '<div class="auction-chart-tooltip" data-auction-chart-tooltip aria-live="polite">Наведи курсор на любую высоту графика</div>' +
    '<svg class="auction-line-chart" viewBox="0 0 ' + width + ' ' + height + '" ' +
      'data-chart-width="' + width + '" data-chart-points="' + escapeHtml(JSON.stringify(chartPoints)) + '" ' +
      'data-chart-label="' + escapeHtml(title) + '" data-chart-suffix="' + escapeHtml(suffix) + '" ' +
      'role="img" aria-label="' + escapeHtml(title) + '">' +
      grid + '<path d="' + path + '" class="auction-chart-line"/>' +
      '<rect x="' + left + '" y="' + top + '" width="' + plotWidth + '" height="' + plotHeight + '" ' +
        'class="auction-chart-hit-area" data-auction-chart-hit-area tabindex="0" role="slider" ' +
        'aria-label="Выбор временной точки графика. Используй стрелки влево и вправо" ' +
        'aria-valuemin="0" aria-valuemax="' + (series.length - 1) + '" aria-valuenow="0" ' +
        'aria-valuetext="' + escapeHtml(dateText(series[0].at) + ": " + numberText(series[0].value) + suffix) + '" ' +
        'data-chart-active-index="0"/>' +
      '<line x1="' + left + '" y1="' + top + '" x2="' + left + '" y2="' + baselineY + '" ' +
        'class="auction-chart-crosshair" data-auction-chart-crosshair visibility="hidden"/>' +
      timeTicks +
    '</svg></section>';
}
function renderAuctionCharts(profile, period = "all", metricKey = "average_price", dataMode = "overall") {
  const fullHistory = Array.isArray(profile.history) ? profile.history : [];
  const cohortHistory = profile.cohort_history || {};
  const cohortPeriods = ["hour", "day", "week"];
  const mode = dataMode === "new_lots" ? "new_lots" : "overall";
  const selectedPeriod = mode === "new_lots" && period === "all" ? "week" : period;
  const sourceHistory = mode === "new_lots"
    ? (Array.isArray(cohortHistory[selectedPeriod]) ? cohortHistory[selectedPeriod] : [])
    : fullHistory;
  const filteredHistory = window.activityChartUtils
    ? window.activityChartUtils.filterHistoryByPeriod(sourceHistory, selectedPeriod)
    : sourceHistory;
  const periods = mode === "new_lots"
    ? [
      ["week", "7 дней"],
      ["day", "24 часа"],
      ["hour", "1 час"],
    ]
    : [
      ["all", "Всё время"],
      ["week", "7 дней"],
      ["day", "24 часа"],
      ["hour", "1 час"],
    ];
  const metrics = [
    ["average_price", "Средняя цена за штуку", ""],
    ["active_lots", mode === "new_lots" ? "Количество новых активных лотов" : "Активные лоты",
      " лотов"],
    ["total_quantity", mode === "new_lots" ? "Количество предметов в новых лотах" : "Количество предметов",
      " шт."],
  ];
  const selectedMetric = metrics.find(row => row[0] === metricKey) || metrics[0];

  let html = '<div class="auction-charts"><div class="auction-chart-toolbar auction-chart-toolbar-stacked">';
  html += '<div class="section-heading"><span class="section-icon">⌁</span><div><h3>История аукциона</h3><p>' +
    (mode === "new_lots"
      ? "Учитываются только объявления, впервые замеченные внутри скользящего окна перед каждой точкой."
      : "Общая динамика всех активных объявлений на момент каждого исторического среза.") +
    '</p></div></div>';
  html += '<div class="auction-history-chart-controls">';
  html += '<div class="auction-history-chart-choice"><span>Данные</span><div class="auction-history-chart-options" role="group" aria-label="Тип данных истории аукциона">';
  html += [
    ["new_lots", "Новые лоты"],
    ["overall", "Общая статистика"],
  ].map(([key, label]) =>
    '<button type="button" class="auction-history-chart-option' + (mode === key ? ' is-active' : '') +
    '" data-auction-chart-data-mode="' + key + '" aria-pressed="' + (mode === key ? 'true' : 'false') + '">' +
    label + '</button>'
  ).join("");
  html += '</div></div>';
  html += '<div class="auction-history-chart-choice"><span>Показатель</span><div class="auction-history-chart-options" role="group" aria-label="Показатель истории аукциона">';
  html += metrics.map(row =>
    '<button type="button" class="auction-history-chart-option' + (selectedMetric[0] === row[0] ? ' is-active' : '') +
    '" data-auction-chart-metric="' + row[0] + '" aria-pressed="' + (selectedMetric[0] === row[0] ? 'true' : 'false') + '">' +
    escapeHtml(row[1]) + '</button>'
  ).join("");
  html += '</div></div>';
  html += '<div class="auction-chart-periods" role="group" aria-label="Период истории аукциона">';
  html += periods.map(([key, label]) =>
    '<button type="button" class="auction-chart-period' + (selectedPeriod === key ? ' is-active' : '') +
    '" data-auction-chart-period="' + key + '" aria-pressed="' + (selectedPeriod === key ? 'true' : 'false') + '">' +
    label + '</button>'
  ).join("");
  html += '</div></div></div>';

  if (filteredHistory.length) {
    html += '<div class="auction-chart-single">' +
      auctionLineChart(filteredHistory, selectedMetric[0], selectedMetric[1], selectedMetric[2]) +
      '</div>';
  } else if (mode === "new_lots" && cohortPeriods.includes(selectedPeriod)) {
    html += empty("История новых лотов за этот период пока не накоплена",
      "Серия начнёт собираться после обновления. В расчёт попадут только объявления, впервые замеченные в пределах выбранного окна до каждой точки графика.");
  } else if (fullHistory.length) {
    html += empty("За выбранный период нет наблюдений", "Выбери другой период, чтобы посмотреть более раннюю историю.");
  } else {
    html += empty("Исторические срезы пока не накоплены", "Графики начнут строиться после первого успешного сбора аукциона.");
  }

  html += '<p class="auction-history-note">' +
    (mode === "new_lots"
      ? "В каждой точке учитываются только объявления, впервые замеченные в течение " +
        (selectedPeriod === "hour" ? "предыдущих 60 минут" : selectedPeriod === "day" ? "предыдущих 24 часов" : "предыдущих 7 суток") +
        ". Более старые объявления не влияют на цену и количество."
      : "Общая статистика учитывает все объявления, активные на момент каждого среза, в том числе выставленные раньше выбранного периода.") +
    " Средняя цена взвешивается по количеству предметов в лотах. Это наблюдения за витриной, а не подтверждённые сделки.</p></div>";
  return html;
}
function renderAuctionItemProfile(profile, chartPeriod = "all", chartMetric = "average_price", chartDataMode = "overall") {
  if (!profile || !profile.available) return empty("Предмет не найден", "Он ещё не встречался в сохранённых наблюдениях аукциона.");
  const item = profile.item || {};
  const current = profile.current || {};
  const distribution = profile.enhancement_distribution || [];
  const enhancementPrices = profile.enhancement_prices || distribution;
  const history = profile.history || [];
  const hasEnhancement = Boolean(profile.has_enhancement);

  let enhancementHtml = "";
  if (enhancementPrices.length) {
    enhancementHtml = enhancementPrices.map(row => {
      const label = row.enhancement == null ? "Заточка не указана" :
        row.enhancement === 0 ? "Без заточки (+0)" : "+" + row.enhancement;
      const prices = row.average_price == null
        ? "цена не указана"
        : "средняя " + numberText(row.average_price) + " / шт. · " +
          numberText(row.min_price) + "–" + numberText(row.max_price);
      return '<div class="auction-enhancement-chip"><span>' + escapeHtml(label) + '</span><b>' +
        numberText(row.lot_count) + ' лотов · ' + numberText(row.total_quantity) +
        ' шт.</b><small>' + escapeHtml(prices) + '</small></div>';
    }).join("");
  } else {
    enhancementHtml = empty("Активных лотов сейчас нет.");
  }

  let html = '<div class="auction-item-detail"><div class="auction-item-heading"><div>';
  html += '<h3>' + escapeHtml(item.name || item.item_id) + '</h3><p>ID: <code>' + escapeHtml(item.item_id) + '</code>';
  if (item.slot) html += ' · ' + escapeHtml(SLOT_LABELS[item.slot] || item.slot);
  if (item.rarity) html += ' · ' + escapeHtml(RARITY_LABELS[item.rarity] || item.rarity);
  if (profile.enhancement_selected) {
    html += ' · заточка ' + (profile.selected_enhancement == null
      ? 'не указана' : '+' + escapeHtml(profile.selected_enhancement));
  }
  html += '</p></div><span class="pill ' + (current.lot_count ? "pill-good" : "") + '">' +
    (current.lot_count ? "Есть лоты" : "Нет активных лотов") + '</span></div>';

  html += '<div class="metric-grid auction-current-metrics">';
  html += metric("Активных лотов", numberText(current.lot_count));
  html += metric("Единиц в лотах", numberText(current.total_quantity));
  html += metric("Сумма цен лотов", numberText(current.gross_asking_value));
  html += metric("Средняя цена за штуку", numberText(current.average_price));
  html += metric("Минимальная цена за штуку", numberText(current.min_price));
  html += metric("Максимальная цена за штуку", numberText(current.max_price));
  html += metric("Лотов с ценой", numberText(current.priced_lots));
  html += metric("Точек истории", numberText(profile.history_point_count ?? history.length));
  html += '</div>';

  if (hasEnhancement || enhancementPrices.length) {
    html += '<div class="auction-enhancements"><div class="section-heading"><span class="section-icon">✦</span><div><h3>Лоты по уровню заточки</h3><p>Количество и текущие цены активных объявлений</p></div></div>';
    html += '<div class="auction-enhancement-grid">' + enhancementHtml + '</div></div>';
  }

  html += '<div class="auction-item-chart-history">' + renderAuctionCharts(profile, chartPeriod, chartMetric, chartDataMode) + '</div>';
  html += '</div>';
  return html;
}

function updateAuctionItemFilterOptions(filters, root) {
  const raritySelect = $("#auction-item-rarity", root);
  const slotSelect = $("#auction-item-slot", root);
  if (!raritySelect || !slotSelect) return;

  const rarityValue = raritySelect.value;
  const slotValue = slotSelect.value;
  const rarities = (filters && filters.rarities) || [];
  const slots = (filters && filters.slots) || [];
  raritySelect.innerHTML = '<option value="">Все редкости</option>' + rarities.map(value =>
    '<option value="' + escapeHtml(value) + '">' + escapeHtml(RARITY_LABELS[value] || value) + '</option>'
  ).join("");
  slotSelect.innerHTML = '<option value="">Все типы</option>' + slots.map(value =>
    '<option value="' + escapeHtml(value) + '">' + escapeHtml(SLOT_LABELS[value] || value) + '</option>'
  ).join("");
  if (rarities.includes(rarityValue)) raritySelect.value = rarityValue;
  if (slots.includes(slotValue)) slotSelect.value = slotValue;
}

async function loadAuctionItemSearch(query, root, offset = 0, append = false) {
  const results = $("#auction-item-results", root);
  const footer = $("#auction-item-results-footer", root);
  if (!results) return;
  const seq = ++state.seq.auctionSearch;
  if (!append) {
    results.innerHTML = '<div class="empty">Ищем предметы…</div>';
    if (footer) footer.innerHTML = "";
    root.__auctionSearchOffset = 0;
    root.__auctionSearchTotal = 0;
  }
  try {
    const params = new URLSearchParams({
      q: query || "",
      limit: "24",
      offset: String(offset),
      sort: $("#auction-item-sort", root)?.value || "activity",
    });
    const rarity = $("#auction-item-rarity", root)?.value || "";
    const slot = $("#auction-item-slot", root)?.value || "";
    if (rarity) params.set("rarity", rarity);
    if (slot) params.set("slot", slot);
    const response = await api("/api/modules/auction/items?" + params.toString());
    if (seq !== state.seq.auctionSearch || !root.isConnected) return;
    updateAuctionItemFilterOptions(response.filters, root);
    const items = response.items || [];
    if (!append && !items.length) {
      results.innerHTML = empty(query ? "Ничего не найдено" : "Предметы пока не встречались",
        query ? "Попробуй другое название, ID или сбрось фильтры." : "");
    } else {
      const cards = items.map(item =>
        '<button type="button" class="auction-item-result" data-auction-item="' + escapeHtml(item.item_id) + '">' +
        '<span class="auction-item-result-main"><strong>' + escapeHtml(item.name || item.item_id) + '</strong>' +
        '<small>' + escapeHtml(SLOT_LABELS[item.slot] || item.slot || "Тип не указан") +
        ' · ' + escapeHtml(RARITY_LABELS[item.rarity] || item.rarity || "Редкость не указана") +
        '</small></span><span class="auction-item-result-open">Открыть статистику →</span></button>'
      ).join("");
      if (append) results.insertAdjacentHTML("beforeend", cards);
      else results.innerHTML = cards;
    }
    root.__auctionSearchOffset = Number(response.offset || 0) + items.length;
    root.__auctionSearchTotal = Number(response.total || 0);
    if (footer) {
      const remaining = Math.max(0, root.__auctionSearchTotal - root.__auctionSearchOffset);
      footer.innerHTML = remaining
        ? '<span>Показано ' + numberText(root.__auctionSearchOffset) + ' из ' +
          numberText(root.__auctionSearchTotal) + '</span><button type="button" class="button secondary" data-auction-search-more>' +
          'Показать ещё (' + numberText(Math.min(24, remaining)) + ')</button>'
        : '<span>Найдено: ' + numberText(root.__auctionSearchTotal) + '</span>';
    }
  } catch {
    if (seq === state.seq.auctionSearch && root.isConnected) {
      if (!append) results.innerHTML = empty("Не удалось найти предметы", "Обнови раздел и попробуй снова.");
      if (footer && !append) footer.innerHTML = "";
    }
  }
}

async function loadAuctionItemProfile(itemId, root, enhancementKey = null) {
  const target = $("#auction-item-profile", root);
  if (!target || !itemId) return;
  const seq = ++state.seq.auctionProfile;
  target.__auctionProfile = null;
  target.innerHTML = '<div class="empty">Загружаем статистику предмета…</div>';
  try {
    const params = new URLSearchParams({ history_limit: "2000" });
    if (enhancementKey !== null) params.set("enhancement", enhancementKey);
    const profile = await api("/api/modules/auction/items/" + encodeURIComponent(itemId) + "?" + params.toString());
    if (seq !== state.seq.auctionProfile || !root.isConnected) return;
    target.__auctionProfile = profile;
    const chartDataMode = target.dataset.auctionChartDataMode || "overall";
    const chartPeriod = chartDataMode === "new_lots" && (target.dataset.auctionChartPeriod || "all") === "all"
      ? "week" : (target.dataset.auctionChartPeriod || "all");
    target.dataset.auctionChartPeriod = chartPeriod;
    target.dataset.auctionChartDataMode = chartDataMode;
    target.innerHTML = renderAuctionItemProfile(
      profile, chartPeriod, target.dataset.auctionChartMetric || "average_price", chartDataMode
    );
  } catch {
    if (seq === state.seq.auctionProfile && root.isConnected) {
      target.__auctionProfile = null;
      target.innerHTML = empty("Не удалось загрузить статистику предмета", "Попробуй выбрать его ещё раз.");
    }
  }
}


function renderAuctionItemChart(target) {
  if (!target || !target.__auctionProfile) return;
  const chartBox = $(".auction-item-chart-history", target);
  if (!chartBox) return;
  const mode = target.dataset.auctionChartDataMode === "new_lots" ? "new_lots" : "overall";
  const metric = ["average_price", "active_lots", "total_quantity"].includes(target.dataset.auctionChartMetric)
    ? target.dataset.auctionChartMetric
    : "average_price";
  const periods = mode === "new_lots" ? ["week", "day", "hour"] : ["all", "week", "day", "hour"];
  const period = periods.includes(target.dataset.auctionChartPeriod)
    ? target.dataset.auctionChartPeriod
    : (mode === "new_lots" ? "week" : "all");
  target.dataset.auctionChartDataMode = mode;
  target.dataset.auctionChartMetric = metric;
  target.dataset.auctionChartPeriod = period;
  chartBox.innerHTML = renderAuctionCharts(target.__auctionProfile, period, metric, mode);
}

function bindAuctionChartControls(root) {
  const target = $("#auction-item-profile", root);
  if (!target || target.__auctionChartControlsBound) return;
  target.addEventListener("click", event => {
    const control = event.target?.closest?.(
      "[data-auction-chart-data-mode], [data-auction-chart-metric], [data-auction-chart-period]"
    );
    if (!control || !target.contains(control) || !target.__auctionProfile) return;

    let mode = target.dataset.auctionChartDataMode === "new_lots" ? "new_lots" : "overall";
    let metric = ["average_price", "active_lots", "total_quantity"].includes(target.dataset.auctionChartMetric)
      ? target.dataset.auctionChartMetric
      : "average_price";
    let period = target.dataset.auctionChartPeriod || (mode === "new_lots" ? "week" : "all");

    if (control.dataset.auctionChartDataMode) {
      mode = control.dataset.auctionChartDataMode === "new_lots" ? "new_lots" : "overall";
      if (mode === "new_lots" && period === "all") period = "week";
    } else if (control.dataset.auctionChartMetric) {
      const nextMetric = control.dataset.auctionChartMetric;
      if (["average_price", "active_lots", "total_quantity"].includes(nextMetric)) metric = nextMetric;
    } else if (control.dataset.auctionChartPeriod) {
      period = control.dataset.auctionChartPeriod;
    }

    const availablePeriods = mode === "new_lots" ? ["week", "day", "hour"] : ["all", "week", "day", "hour"];
    if (!availablePeriods.includes(period)) period = mode === "new_lots" ? "week" : "all";

    target.dataset.auctionChartDataMode = mode;
    target.dataset.auctionChartMetric = metric;
    target.dataset.auctionChartPeriod = period;
    event.preventDefault();
    renderAuctionItemChart(target);
  });
  target.__auctionChartControlsBound = true;
}

function bindAuctionItemControls(root) {
  const input = $("#auction-item-search", root);
  if (!input) return;
  bindAuctionChartControls(root);
  const runSearch = () => loadAuctionItemSearch(input.value, root);
  input.addEventListener("input", () => {
    clearTimeout(state.auctionItemTimer);
    state.auctionItemTimer = setTimeout(runSearch, 220);
  });
  ["#auction-item-rarity", "#auction-item-slot", "#auction-item-sort"].forEach(selector => {
    const select = $(selector, root);
    if (select) select.addEventListener("change", runSearch);
  });
  if (!root.__auctionItemClickBound) {
    root.addEventListener("click", event => {
      const resetButton = event.target.closest("[data-auction-filter-reset]");
      if (resetButton && root.contains(resetButton)) {
        input.value = "";
        ["#auction-item-rarity", "#auction-item-slot", "#auction-item-sort"].forEach(selector => {
          const select = $(selector, root);
          if (select) select.value = selector === "#auction-item-sort" ? "activity" : "";
        });
        runSearch();
        return;
      }

      const moreButton = event.target.closest("[data-auction-search-more]");
      if (moreButton && root.contains(moreButton)) {
        loadAuctionItemSearch(input.value, root, root.__auctionSearchOffset || 0, true);
        return;
      }

      const marketPeriodButton = event.target.closest("[data-auction-market-period]");
      if (marketPeriodButton && root.contains(marketPeriodButton)) {
        const period = marketPeriodButton.dataset.auctionMarketPeriod;
        const marketBox = $("#auction-market-analytics", root);
        const analytics = root.__auctionMarketAnalytics;
        if (marketBox && analytics && ["all", "week", "day", "hour"].includes(period)) {
          root.__auctionMarketPeriod = period;
          marketBox.innerHTML = renderAuctionMarketAnalytics(
            analytics, period, root.__auctionMarketMetric || "median_unit_price"
          );
        }
        return;
      }

      const chartPoint = event.target.closest("[data-auction-chart-point]");
      if (chartPoint && root.contains(chartPoint)) {
        showAuctionChartPoint(chartPoint);
        return;
      }

      const button = event.target.closest("[data-auction-item]");
      if (button && root.contains(button)) {
        loadAuctionItemProfile(
          button.dataset.auctionItem,
          root,
          button.dataset.auctionEnhancement ?? null,
        );
      }
    });
    root.addEventListener("pointermove", event => {
      const svg = event.target.closest(".auction-line-chart");
      if (svg && root.contains(svg)) showAuctionChartAt(svg, event.clientX);
    });
    root.addEventListener("pointerleave", event => {
      const svg = event.target.closest(".auction-line-chart");
      if (svg && root.contains(svg)) hideAuctionChartCursor(svg);
    }, true);
    root.addEventListener("focusin", event => {
      const hitArea = event.target.closest("[data-auction-chart-hit-area]");
      const svg = hitArea && hitArea.closest(".auction-line-chart");
      if (hitArea && svg && root.contains(hitArea)) {
        const index = Number(hitArea.dataset.chartActiveIndex || 0);
        showAuctionChartIndex(svg, Number.isInteger(index) ? index : 0);
      }
    });
    root.addEventListener("keydown", event => {
      const hitArea = event.target.closest("[data-auction-chart-hit-area]");
      const svg = hitArea && hitArea.closest(".auction-line-chart");
      if (!hitArea || !svg || !root.contains(hitArea)) return;
      if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
      const points = parseAuctionChartPoints(svg);
      if (!points.length) return;
      const current = Number(hitArea.dataset.chartActiveIndex || 0);
      const delta = event.key === "ArrowRight" ? 1 : -1;
      const next = Math.max(0, Math.min(points.length - 1, current + delta));
      showAuctionChartIndex(svg, next);
      event.preventDefault();
    });
    root.addEventListener("change", event => {
      const metricSelect = event.target.closest("[data-auction-market-metric]");
      if (metricSelect && root.contains(metricSelect)) {
        root.__auctionMarketMetric = metricSelect.value;
        const marketBox = $("#auction-market-analytics", root);
        if (marketBox && root.__auctionMarketAnalytics) {
          marketBox.innerHTML = renderAuctionMarketAnalytics(
            root.__auctionMarketAnalytics,
            root.__auctionMarketPeriod || "all",
            root.__auctionMarketMetric
          );
        }
      }
    });
    root.__auctionItemClickBound = true;
  }
  root.__auctionMarketAnalytics = window.__auctionMarketAnalyticsData || null;
  root.__auctionMarketPeriod = "all";
  root.__auctionMarketMetric = "median_unit_price";
  loadAuctionItemSearch("", root);
}

function parseAuctionChartPoints(svg) {
  if (svg.__auctionPoints) return svg.__auctionPoints;
  try {
    svg.__auctionPoints = JSON.parse(svg.dataset.chartPoints || "[]");
  } catch {
    svg.__auctionPoints = [];
  }
  return svg.__auctionPoints;
}

function showAuctionChartIndex(svg, index) {
  const points = parseAuctionChartPoints(svg);
  const point = points[index];
  if (!point) return;
  const card = svg.closest(".auction-chart-card");
  const tooltip = card && card.querySelector("[data-auction-chart-tooltip]");
  const cursor = svg.querySelector("[data-auction-chart-crosshair]");
  const hitArea = svg.querySelector("[data-auction-chart-hit-area]");
  if (tooltip) {
    tooltip.textContent = (svg.dataset.chartLabel || "Значение") + " · " +
      dateText(point.at) + ": " + numberText(point.value) + (svg.dataset.chartSuffix || "");
  }
  if (cursor) {
    cursor.setAttribute("x1", point.x);
    cursor.setAttribute("x2", point.x);
    cursor.setAttribute("visibility", "visible");
  }
  if (hitArea) {
    hitArea.dataset.chartActiveIndex = String(index);
    hitArea.setAttribute("aria-valuenow", String(index));
    hitArea.setAttribute("aria-valuetext",
      dateText(point.at) + ": " + numberText(point.value) + (svg.dataset.chartSuffix || "")
    );
  }
}

function showAuctionChartAt(svg, clientX) {
  const points = parseAuctionChartPoints(svg);
  if (!points.length) return;
  const rect = svg.getBoundingClientRect();
  if (!rect.width) return;
  const width = Number(svg.dataset.chartWidth) || 1000;
  const x = (clientX - rect.left) / rect.width * width;
  let bestIndex = 0;
  let bestDistance = Infinity;
  for (let index = 0; index < points.length; index++) {
    const distance = Math.abs(points[index].x - x);
    if (distance < bestDistance) {
      bestDistance = distance;
      bestIndex = index;
    }
  }
  showAuctionChartIndex(svg, bestIndex);
}

function hideAuctionChartCursor(svg) {
  const cursor = svg.querySelector("[data-auction-chart-crosshair]");
  if (cursor) cursor.setAttribute("visibility", "hidden");
}

window.auctionItemStats = { render: renderAuction, bind: bindAuctionItemControls };
