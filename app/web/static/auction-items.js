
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

function renderAuctionMarketAnalytics(analytics, period = "all") {
  const current = analytics.current || {};
  const history = Array.isArray(analytics.history) ? analytics.history : [];
  const filtered = window.activityChartUtils
    ? window.activityChartUtils.filterHistoryByPeriod(history, period)
    : history;
  const periods = [
    ["hour", "1 час"], ["day", "24 часа"], ["week", "7 дней"], ["all", "Всё время"],
  ];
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
  html += '<div class="auction-chart-toolbar"><div><h3>Динамика рынка</h3><p>Изменение состава и ценовой картины активных объявлений</p></div>' +
    '<div class="auction-chart-periods" role="group" aria-label="Период общей аналитики">';
  html += periods.map(([key, label]) =>
    '<button type="button" class="auction-chart-period' + (period === key ? ' is-active' : '') +
    '" data-auction-market-period="' + key + '" aria-pressed="' + (period === key ? 'true' : 'false') + '">' +
    label + '</button>'
  ).join("") + '</div></div>';
  if (filtered.length) {
    html += '<div class="auction-chart-grid auction-market-chart-grid">' +
      auctionLineChart(filtered, "median_unit_price", "Медианная цена за штуку") +
      auctionLineChart(filtered, "average_unit_price", "Средняя цена за штуку") +
      auctionLineChart(filtered, "active_lots", "Активные лоты", " лотов") +
      auctionLineChart(filtered, "gross_asking_value", "Сумма цен витрины") +
      auctionLineChart(filtered, "active_sellers", "Активные продавцы", " игроков") +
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

  let html = '<section class="panel content-panel auction-market-summary"><div class="metric-grid auction-market-metrics">';
  html += metric("Предметов в каталоге", numberText(counts.catalog_items || 0));
  html += metric("Активных лотов", numberText(counts.active_lots || 0));
  html += metric("Продавцов", numberText(counts.sellers || 0));
  html += metric("Точек истории предметов", numberText(counts.market_samples || 0));
  html += metric("Срезов рынка", numberText(counts.market_snapshots || 0));
  html += '</div></section>';
  window.__auctionMarketAnalyticsData = data.market_analytics || {};
  html += '<div id="auction-market-analytics">' +
    renderAuctionMarketAnalytics(data.market_analytics || {}, "all") + '</div>';

  html += '<section class="panel content-panel auction-item-browser">';
  html += '<div class="panel-head"><div><h2>Статистика предмета</h2><p>Поиск по предметам, которые хотя бы раз встречались в данных аукциона</p></div><span class="count-chip">' + numberText(counts.catalog_items || 0) + '</span></div>';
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
  html += '<div id="auction-item-profile" class="auction-item-profile">' + empty("Выбери предмет", "Здесь появятся текущие цены, распределение лотов по заточке и история наблюдений.") + '</div></section>';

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

function auctionLineChart(points, key, title, suffix) {
  suffix = suffix || "";
  const series = (points || []).map(point => ({
    at: point.observed_at,
    time: new Date(point.observed_at).getTime(),
    value: point[key] == null ? null : Number(point[key]),
  })).filter(point => Number.isFinite(point.time) && Number.isFinite(point.value));
  if (!series.length) return empty("Нет данных для графика «" + title.toLowerCase() + "».");

  const width = 760, height = 250, left = 72, right = 18, top = 18, bottom = 42;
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
  const x = index => left + (series.length === 1 ? plotWidth / 2 : index / (series.length - 1) * plotWidth);
  const y = value => top + (max - value) / (max - min) * plotHeight;
  const path = series.map((point, index) =>
    (index ? "L" : "M") + x(index).toFixed(1) + "," + y(point.value).toFixed(1)
  ).join(" ");

  let grid = "";
  for (let index = 0; index < 4; index++) {
    const value = max - (max - min) * index / 3;
    const yy = top + plotHeight * index / 3;
    grid += '<g><line x1="' + left + '" y1="' + yy + '" x2="' + (width-right) + '" y2="' + yy + '" class="auction-chart-gridline"/>';
    grid += '<text x="' + (left-9) + '" y="' + (yy+7) + '" text-anchor="end" class="auction-chart-axis">' + escapeHtml(numberText(value)) + '</text></g>';
  }

  const markerEvery = Math.max(1, Math.ceil(series.length / 32));
  let markers = "";
  series.forEach((point, index) => {
    if (index % markerEvery !== 0 && index !== series.length - 1) return;
    markers += '<circle cx="' + x(index) + '" cy="' + y(point.value) + '" r="4" class="auction-chart-dot" ' +
      'data-auction-chart-point="1" data-chart-at="' + escapeHtml(point.at) + '" ' +
      'data-chart-label="' + escapeHtml(title) + '" data-chart-value="' + escapeHtml(point.value) + '" ' +
      'data-chart-suffix="' + escapeHtml(suffix) + '" tabindex="0" role="button" aria-label="' +
      escapeHtml(title + ": " + dateText(point.at) + ", " + numberText(point.value) + suffix) + '">' +
      '<title>' + escapeHtml(dateText(point.at)) + ': ' + escapeHtml(numberText(point.value)) +
      escapeHtml(suffix) + '</title></circle>';
  });

  return '<section class="auction-chart-card">' +
    '<div class="auction-chart-head"><h4>' + escapeHtml(title) + '</h4><span>' + series.length + ' точек</span></div>' +
    '<div class="auction-chart-tooltip" data-auction-chart-tooltip aria-live="polite">Наведите курсор или выберите точку</div>' +
    '<svg class="auction-line-chart" viewBox="0 0 ' + width + ' ' + height + '" role="img" aria-label="' + escapeHtml(title) + '">' +
    grid + '<path d="' + path + '" class="auction-chart-line"/>' + markers +
    '<text x="' + left + '" y="' + (height-10) + '" class="auction-chart-axis">' + escapeHtml(shortDate(series[0].at)) + '</text>' +
    '<text x="' + (width-right) + '" y="' + (height-10) + '" text-anchor="end" class="auction-chart-axis">' + escapeHtml(shortDate(series[series.length-1].at)) + '</text>' +
    '</svg></section>';
}

function renderAuctionCharts(profile, period = "all") {
  const history = Array.isArray(profile.history) ? profile.history : [];
  const filteredHistory = window.activityChartUtils
    ? window.activityChartUtils.filterHistoryByPeriod(history, period)
    : history;
  const periods = [
    ["all", "За всё время"],
    ["week", "За неделю"],
    ["day", "За день"],
    ["hour", "За последний час"],
  ];

  let html = '<div class="auction-charts"><div class="auction-chart-toolbar">';
  html += '<div class="section-heading"><span class="section-icon">⌁</span><div><h3>История аукциона</h3><p>Изменение наблюдаемой средней цены и количества лотов</p></div></div>';
  html += '<div class="auction-chart-periods" role="group" aria-label="Период графиков">';
  html += periods.map(([key, label]) =>
    '<button type="button" class="auction-chart-period' + (period === key ? ' is-active' : '') +
    '" data-auction-chart-period="' + key + '" aria-pressed="' + (period === key ? 'true' : 'false') + '">' +
    label + '</button>'
  ).join("");
  html += '</div></div>';

  if (filteredHistory.length) {
    const charts = [
      auctionLineChart(filteredHistory, "average_price", "Средняя цена за штуку"),
      auctionLineChart(filteredHistory, "active_lots", "Количество активных лотов", " лотов"),
    ];
    if (profile.has_enhancement && !profile.enhancement_selected) {
      charts.push(auctionLineChart(filteredHistory, "average_enhancement", "Средний уровень заточки", " ур."));
    }
    html += '<div class="auction-chart-grid">' + charts.join("") + '</div>';
  } else if (history.length) {
    html += empty("За выбранный период нет наблюдений", "Выбери другой период, чтобы посмотреть более раннюю историю.");
  } else {
    html += empty("Исторические срезы пока не накоплены", "Графики начнут строиться после первого успешного сбора этой версии. Старые наблюдения не содержали временных агрегатов.");
  }

  html += '<p class="auction-history-note">Период «За неделю» включает последние 7 суток, «За день» — последние 24 часа, «За последний час» — последние 60 минут. Средний уровень заточки рассчитан по лотам, для которых уровень известен; объявления без значения не считаются за +0. Это история наблюдений за выставленными лотами, а не история завершённых сделок. Одинаковые состояния не дублируются.</p></div>';
  return html;
}

function renderAuctionItemProfile(profile, chartPeriod = "all") {
  if (!profile || !profile.available) return empty("Предмет не найден", "Он ещё не встречался в сохранённых наблюдениях аукциона.");
  const item = profile.item || {};
  const current = profile.current || {};
  const distribution = profile.enhancement_distribution || [];
  const history = profile.history || [];
  const hasEnhancement = Boolean(profile.has_enhancement);

  let enhancementHtml = "";
  if (distribution.length) {
    enhancementHtml = distribution.map(row => {
      const label = row.enhancement == null ? "Заточка не указана" :
        row.enhancement === 0 ? "Без заточки (+0)" : "+" + row.enhancement;
      return '<div class="auction-enhancement-chip"><span>' + escapeHtml(label) + '</span><b>' +
        numberText(row.lot_count) + ' лотов</b></div>';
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
  html += metric("Средняя цена за штуку", numberText(current.average_price));
  html += metric("Минимальная цена за штуку", numberText(current.min_price));
  html += metric("Максимальная цена за штуку", numberText(current.max_price));
  html += metric("Единиц в лотах", numberText(current.total_quantity));
  html += metric("Точек истории", numberText(profile.history_point_count ?? history.length));
  html += '</div>';

  if (hasEnhancement) {
    html += '<div class="auction-enhancements"><div class="section-heading"><span class="section-icon">✦</span><div><h3>Лоты по уровню заточки</h3><p>Количество активных объявлений на каждом уровне</p></div></div>';
    html += '<div class="auction-enhancement-grid">' + enhancementHtml + '</div></div>';
  }

  html += renderAuctionCharts(profile, chartPeriod);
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
      const cards = items.map(item => {
        const enhancementPrices = Array.isArray(item.enhancement_prices) ? item.enhancement_prices : [];
        const priceHtml = enhancementPrices.length
          ? '<span class="auction-item-result-price-list"><small>Средняя цена за штуку</small><span class="auction-item-result-price-values">' +
            enhancementPrices.map(row => {
              const enhancementLabel = row.enhancement == null ? "Заточка не указана" :
                row.enhancement === 0 ? "Без заточки (+0)" : "+" + row.enhancement;
              const averagePrice = row.average_price == null ? "—" : numberText(row.average_price);
              return '<span><b>' + escapeHtml(enhancementLabel) + '</b> ' +
                escapeHtml(averagePrice) + '</span>';
            }).join("") + '</span></span>'
          : "";
        return '<button type="button" class="auction-item-result" data-auction-item="' + escapeHtml(item.item_id) + '">' +
          '<span class="auction-item-result-main"><strong>' + escapeHtml(item.name || item.item_id) + '</strong><small>' +
          escapeHtml(SLOT_LABELS[item.slot] || item.slot || "Тип не указан") + ' · ' +
          escapeHtml(RARITY_LABELS[item.rarity] || item.rarity || "Редкость не указана") +
          '</small><span class="auction-item-result-stats">' +
          '<span>Средняя / шт. <b>' + escapeHtml(numberText(item.average_unit_price)) + '</b></span>' +
          '<span>Диапазон <b>' + escapeHtml(numberText(item.min_unit_price)) + ' – ' + escapeHtml(numberText(item.max_unit_price)) + '</b></span>' +
          '<span>Объявлений <b>' + numberText(item.active_lots) + '</b></span>' +
          '<span>Единиц <b>' + numberText(item.total_quantity) + '</b></span></span>' +
          priceHtml + '</span><span class="auction-item-result-meta"><b>' +
          numberText(item.active_lots) + '</b><small>активных лотов</small><small>' +
          numberText(item.price_points) + ' точек hist</small></span></button>';
      }).join("");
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
    target.innerHTML = renderAuctionItemProfile(profile, target.dataset.auctionChartPeriod || "all");
  } catch {
    if (seq === state.seq.auctionProfile && root.isConnected) {
      target.__auctionProfile = null;
      target.innerHTML = empty("Не удалось загрузить статистику предмета", "Попробуй выбрать его ещё раз.");
    }
  }
}

function bindAuctionItemControls(root) {
  const input = $("#auction-item-search", root);
  if (!input) return;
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
          marketBox.innerHTML = renderAuctionMarketAnalytics(analytics, period);
        }
        return;
      }

      const periodButton = event.target.closest("[data-auction-chart-period]");
      if (periodButton && root.contains(periodButton)) {
        const period = periodButton.dataset.auctionChartPeriod;
        const target = $("#auction-item-profile", root);
        if (target && target.__auctionProfile && ["all", "week", "day", "hour"].includes(period)) {
          target.dataset.auctionChartPeriod = period;
          target.innerHTML = renderAuctionItemProfile(target.__auctionProfile, period);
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
    root.addEventListener("pointerover", event => {
      const point = event.target.closest("[data-auction-chart-point]");
      if (point && root.contains(point)) showAuctionChartPoint(point);
    });
    root.addEventListener("focusin", event => {
      const point = event.target.closest("[data-auction-chart-point]");
      if (point && root.contains(point)) showAuctionChartPoint(point);
    });
    root.__auctionItemClickBound = true;
  }
  root.__auctionMarketAnalytics = root.__auctionMarketAnalytics ||
    (window.__auctionMarketAnalyticsData || null);
  loadAuctionItemSearch("", root);
}

function showAuctionChartPoint(point) {
  const card = point.closest(".auction-chart-card");
  const tooltip = card && card.querySelector("[data-auction-chart-tooltip]");
  if (!tooltip) return;
  const label = point.dataset.chartLabel || "Значение";
  const at = point.dataset.chartAt || "";
  const value = point.dataset.chartValue || "";
  const suffix = point.dataset.chartSuffix || "";
  tooltip.textContent = label + " · " + dateText(at) + ": " + numberText(value) + suffix;
  card.querySelectorAll(".auction-chart-dot.is-selected").forEach(marker => marker.classList.remove("is-selected"));
  point.classList.add("is-selected");
}

window.auctionItemStats = { render: renderAuction, bind: bindAuctionItemControls };
