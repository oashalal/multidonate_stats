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
  html += metric("Точек истории рынка", numberText(counts.market_samples || 0));
  html += '</div></section>';

  html += '<section class="panel content-panel auction-item-browser">';
  html += '<div class="panel-head"><div><h2>Статистика предмета</h2><p>Поиск по предметам, которые хотя бы раз встречались в данных аукциона</p></div><span class="count-chip">' + numberText(counts.catalog_items || 0) + '</span></div>';
  html += '<label class="search auction-item-search"><span>⌕</span><input id="auction-item-search" type="search" placeholder="Название предмета или ID…" autocomplete="off"></label>';
  html += '<div class="auction-item-filters">';
  html += '<label><span>Редкость</span><select id="auction-item-rarity"><option value="">Все редкости</option></select></label>';
  html += '<label><span>Тип</span><select id="auction-item-slot"><option value="">Все типы</option></select></label>';
  html += '</div>';
  html += '<div id="auction-item-results" class="auction-item-results">' + empty("Загружаем список предметов…") + '</div>';
  html += '<div id="auction-item-profile" class="auction-item-profile">' + empty("Выбери предмет", "Здесь появятся текущие цены и история наблюдений; заточка отображается, когда она встречалась у предмета.") + '</div></section>';

  const revenueRanking = data.theoretical_revenue || {};
  html += '<section class="panel content-panel auction-revenue-ranking"><div class="panel-head"><div><h2>Теоретическая выручка игроков</h2><p>Сумма текущих активных лотов после комиссии, если все они будут куплены</p></div><span class="count-chip">Топ 10</span></div>';
  html += renderAuctionRevenueRanking(revenueRanking);
  html += '<p class="auction-history-note">Цена учитывается за весь лот. Комиссия с продажи вычитается отдельно для каждого лота по действующей ставке; невозвратный сбор за выставление не включён. Это потенциальная, а не фактически полученная выручка.</p></section>';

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
    markers += '<circle cx="' + x(index) + '" cy="' + y(point.value) + '" r="4" class="auction-chart-dot"><title>' +
      escapeHtml(dateText(point.at)) + ': ' + escapeHtml(numberText(point.value)) + escapeHtml(suffix) +
      '</title></circle>';
  });

  return '<section class="auction-chart-card">' +
    '<div class="auction-chart-head"><h4>' + escapeHtml(title) + '</h4><span>' + series.length + ' точек</span></div>' +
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

  html += '<p class="auction-history-note">Период «За неделю» включает последние 7 суток, «За день» — последние 24 часа. Средний уровень заточки рассчитан по лотам, для которых уровень известен; объявления без значения не считаются за +0. Это история наблюдений за выставленными лотами, а не история завершённых сделок. Одинаковые состояния не дублируются.</p></div>';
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

async function loadAuctionItemSearch(query, root) {
  const results = $("#auction-item-results", root);
  if (!results) return;
  const seq = ++state.seq.auctionSearch;
  results.innerHTML = '<div class="empty">Ищем предметы…</div>';
  try {
    const params = new URLSearchParams({ q: query || "", limit: "16" });
    const rarity = $("#auction-item-rarity", root)?.value || "";
    const slot = $("#auction-item-slot", root)?.value || "";
    if (rarity) params.set("rarity", rarity);
    if (slot) params.set("slot", slot);
    const response = await api("/api/modules/auction/items?" + params.toString());
    if (seq !== state.seq.auctionSearch || !root.isConnected) return;
    updateAuctionItemFilterOptions(response.filters, root);
    const items = response.items || [];
    if (!items.length) {
      results.innerHTML = empty(query ? "Ничего не найдено" : "Предметы пока не встречались", query ? "Попробуй другое название или ID." : "");
      return;
    }
    results.innerHTML = items.map(item => {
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
        '</small>' + priceHtml + '</span><span class="auction-item-result-meta"><b>' +
        numberText(item.active_lots) + '</b><small>активных лотов</small></span></button>';
    }).join("");
  } catch {
    if (seq === state.seq.auctionSearch && root.isConnected) results.innerHTML = empty("Не удалось найти предметы", "Обнови раздел и попробуй снова.");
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
  input.addEventListener("input", () => {
    clearTimeout(state.auctionItemTimer);
    const query = input.value;
    state.auctionItemTimer = setTimeout(() => loadAuctionItemSearch(query, root), 220);
  });
  ["#auction-item-rarity", "#auction-item-slot"].forEach(selector => {
    const select = $(selector, root);
    if (select) select.addEventListener("change", () => loadAuctionItemSearch(input.value, root));
  });
  if (!root.__auctionItemClickBound) {
    root.addEventListener("click", event => {
      const periodButton = event.target.closest("[data-auction-chart-period]");
      if (periodButton && root.contains(periodButton)) {
        const period = periodButton.dataset.auctionChartPeriod;
        const target = $("#auction-item-profile", root);
        if (target && target.__auctionProfile && ["all", "week", "day"].includes(period)) {
          target.dataset.auctionChartPeriod = period;
          target.innerHTML = renderAuctionItemProfile(target.__auctionProfile, period);
        }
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
    root.__auctionItemClickBound = true;
  }
  loadAuctionItemSearch("", root);
}

window.auctionItemStats = { render: renderAuction, bind: bindAuctionItemControls };
