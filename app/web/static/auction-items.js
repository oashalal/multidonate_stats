function renderAuction(data) {
  const lots = data.lots || [];
  const counts = data.counts || {};
  let html = '<section class="panel content-panel auction-item-browser">';
  html += '<div class="panel-head"><div><h2>Статистика предмета</h2><p>Поиск по предметам, которые хотя бы раз встречались в данных аукциона</p></div><span class="count-chip">' + numberText(counts.catalog_items || 0) + '</span></div>';
  html += '<label class="search auction-item-search"><span>⌕</span><input id="auction-item-search" type="search" placeholder="Название предмета или ID…" autocomplete="off"></label>';
  html += '<div class="auction-item-filters">';
  html += '<label><span>Редкость</span><select id="auction-item-rarity"><option value="">Все редкости</option></select></label>';
  html += '<label><span>Тип</span><select id="auction-item-slot"><option value="">Все типы</option></select></label>';
  html += '</div>';
  html += '<div id="auction-item-results" class="auction-item-results">' + empty("Загружаем список предметов…") + '</div>';
  html += '<div id="auction-item-profile" class="auction-item-profile">' + empty("Выбери предмет", "Здесь появятся текущие цены и история наблюдений; заточка отображается, когда она встречалась у предмета.") + '</div></section>';

  html += '<section class="panel content-panel"><div class="panel-head"><div><h2>Сейчас продаётся</h2><p>Текущие объявления игроков</p></div><span class="count-chip">' + numberText(counts.active_lots || 0) + '</span></div>';
  html += table([
    { label: "Предмет", render: r => '<button type="button" class="text-link" data-auction-item="' + escapeHtml(r.item_id || "") + '">' + escapeHtml(r.item_name || "Неизвестный предмет") + '</button>' },
    { label: "Продавец", render: r => r.seller_login ? '<button class="text-link" data-player="' + escapeHtml(r.seller_login) + '">' + escapeHtml(r.seller_name || r.seller_login) + '</button>' : "—" },
    { label: "Кол-во", render: r => numberText(r.quantity) },
    { label: "Цена", render: r => '<strong>' + numberText(r.price) + '</strong>' },
    { label: "Улучшение", render: r => r.enhancement == null ? "—" : "+" + escapeHtml(r.enhancement) },
  ], lots, "На аукционе пока нет объявлений.") + '</section>';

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

function renderAuctionItemProfile(profile) {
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
  html += '</p></div><span class="pill ' + (current.lot_count ? "pill-good" : "") + '">' +
    (current.lot_count ? "Есть лоты" : "Нет активных лотов") + '</span></div>';

  html += '<div class="metric-grid auction-current-metrics">';
  html += metric("Активных лотов", numberText(current.lot_count));
  html += metric("Средняя цена за штуку", numberText(current.average_price));
  html += metric("Минимальная цена за штуку", numberText(current.min_price));
  html += metric("Максимальная цена за штуку", numberText(current.max_price));
  html += metric("Единиц в лотах", numberText(current.total_quantity));
  html += metric("Точек истории", numberText(history.length));
  html += '</div>';

  if (hasEnhancement) {
    html += '<div class="auction-enhancements"><div class="section-heading"><span class="section-icon">✦</span><div><h3>Лоты по уровню заточки</h3><p>Количество активных объявлений на каждом уровне</p></div></div>';
    html += '<div class="auction-enhancement-grid">' + enhancementHtml + '</div></div>';
  }

  html += '<div class="auction-charts"><div class="section-heading"><span class="section-icon">⌁</span><div><h3>История аукциона</h3><p>Изменение наблюдаемой средней цены и количества лотов</p></div></div>';
  if (history.length) {
    const charts = [
      auctionLineChart(history, "average_price", "Средняя цена за штуку"),
      auctionLineChart(history, "active_lots", "Количество активных лотов", " лотов"),
    ];
    if (hasEnhancement) {
      charts.push(auctionLineChart(history, "average_enhancement", "Средний уровень заточки", " ур."));
    }
    html += '<div class="auction-chart-grid">' + charts.join("") + '</div>';
  } else {
    html += empty("Исторические срезы пока не накоплены", "Графики начнут строиться после первого успешного сбора этой версии. Старые наблюдения не содержали временных агрегатов.");
  }
  html += '<p class="auction-history-note">Средний уровень заточки рассчитан по лотам, для которых уровень известен; объявления без значения не считаются за +0. Это история наблюдений за выставленными лотами, а не история завершённых сделок. Одинаковые состояния не дублируются.</p></div></div>';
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
    results.innerHTML = items.map(item =>
      '<button type="button" class="auction-item-result" data-auction-item="' + escapeHtml(item.item_id) + '">' +
      '<span><strong>' + escapeHtml(item.name || item.item_id) + '</strong><small>' +
      escapeHtml(SLOT_LABELS[item.slot] || item.slot || "Тип не указан") + ' · ' +
      escapeHtml(RARITY_LABELS[item.rarity] || item.rarity || "Редкость не указана") +
      '</small></span><span class="auction-item-result-meta"><b>' +
      numberText(item.active_lots) + '</b><small>активных лотов</small></span></button>'
    ).join("");
  } catch {
    if (seq === state.seq.auctionSearch && root.isConnected) results.innerHTML = empty("Не удалось найти предметы", "Обнови раздел и попробуй снова.");
  }
}

async function loadAuctionItemProfile(itemId, root) {
  const target = $("#auction-item-profile", root);
  if (!target || !itemId) return;
  const seq = ++state.seq.auctionProfile;
  target.innerHTML = '<div class="empty">Загружаем статистику предмета…</div>';
  try {
    const profile = await api("/api/modules/auction/items/" + encodeURIComponent(itemId) + "?history_limit=1000");
    if (seq !== state.seq.auctionProfile || !root.isConnected) return;
    target.innerHTML = renderAuctionItemProfile(profile);
  } catch {
    if (seq === state.seq.auctionProfile && root.isConnected) target.innerHTML = empty("Не удалось загрузить статистику предмета", "Попробуй выбрать его ещё раз.");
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
      const button = event.target.closest("[data-auction-item]");
      if (button && root.contains(button)) loadAuctionItemProfile(button.dataset.auctionItem, root);
    });
    root.__auctionItemClickBound = true;
  }
  loadAuctionItemSearch("", root);
}

window.auctionItemStats = { render: renderAuction, bind: bindAuctionItemControls };
