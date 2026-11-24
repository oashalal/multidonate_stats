const $ = (selector, root = document) => root.querySelector(selector);
const state = {
  modules: [], playersOffset: 0, playersTotal: 0, selectedLogin: null,
  selectedModule: null, search: "", playerTimer: null,
  // Счётчики запросов: ответ устаревшего запроса не должен перезаписать свежий экран.
  seq: { players: 0, profile: 0, module: 0, activity: 0, auctionSearch: 0, auctionProfile: 0 },
  guildItemsSeq: 0, guildHeroesSeq: 0,
  currentPage: "players", auctionItemTimer: null,
};

const MODULE_LABELS = {
  auction: "Аукцион", city: "Город", mine: "Шахта", quest: "Поход", chat: "Чаты",
  guilds: "Гильдии", twitch: "Twitch", arena: "Арена", crafts: "Ремёсла",
};
const SOURCE_LABELS = {
  auction: "Аукцион", city: "Город", mine: "Шахта", quest: "Поход", chat: "Чаты",
  guilds: "Гильдии", twitch: "Twitch", arena: "Арена", crafts: "Ремёсла",
};
const MODULE_ORDER = ["auction", "mine", "city", "quest", "chat", "guilds", "twitch", "arena", "crafts"];
const ICONS = { auction: "⚖", mine: "⛏", city: "🏘", quest: "🧭", chat: "💬", guilds: "🛡", twitch: "📺", arena: "🏟", crafts: "⚒" };
const SECTION_LABELS = {
  top: "Основные товары", mid: "Дополнительные товары", case: "Снаряжение",
  shelf1: "Товары", shelf2: "Дополнительные товары", mats: "Материалы",
  amulets: "Амулеты", booths: "Лавки", potions: "Зелья", food: "Еда",
};
const ROLE_LABELS = {
  legionary: "Легионер", archer: "Лучник", mage: "Маг", priest: "Жрец",
  necromancer: "Некромант", paladin: "Паладин", rogue: "Разбойник", recruit: "Новобранец",
};
const RARITY_LABELS = {
  common: "Обычный", uncommon: "Необычный", rare: "Редкий", epic: "Эпический",
  legendary: "Легендарный", mythic: "Мифический",
};
const SLOT_LABELS = {
  weapon: "Оружие", shield: "Вторая рука", armor: "Броня", helmet: "Голова",
  material: "Материал", consumable: "Расходник", potion: "Зелье", food: "Еда",
};
const STORE_LABELS = {
  forge: "Кузница", tent: "Лавка", rows: "Еда и зелья",
  forgeM: "Кузница магистра", tentM: "Лавка магистра", magic: "Магическая лавка",
};
const BIOME_LABELS = {
  meadow: "Луга", mount: "Горы", ash: "Пепел", forest: "Лес", taiga: "Тайга",
  ice: "Лёд", swamp: "Болото", blight: "Порча", coast: "Побережье",
  desert: "Пустыня", ruin: "Руины",
};
let guildItemsSnapshot = null;
let guildItemsView = { sort: "name", direction: "asc", rarity: "" };
let guildHeroesSnapshot = null;
let guildHeroesView = { sort: "power", direction: "desc" };

const GEM_LABELS = {
  topaz: "Топаз", emerald: "Изумруд", amber: "Янтарь", sapphire: "Сапфир",
  ruby: "Рубин", malachite: "Малахит", morion: "Морион", aquamarine: "Аквамарин",
  fire_opal: "Огненный опал", runestone: "Рунный камень",
};

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[c]);
}
function numberText(value) {
  if (value === null || value === undefined || value === "") return "—";
  const n = Number(value);
  return Number.isFinite(n) ? new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 }).format(n) : String(value);
}
function dateText(value) {
  if (!value) return "—";
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? String(value) : d.toLocaleString("ru-RU", { dateStyle: "medium", timeStyle: "short" });
}
function shortDate(value) {
  if (!value) return "—";
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? String(value) : d.toLocaleDateString("ru-RU", { day: "numeric", month: "short" });
}
async function api(path) {
  const response = await fetch(path, { headers: { Accept: "application/json" } });
  if (!response.ok) {
    throw new Error("Не удалось загрузить данные. Попробуйте обновить страницу.");
  }
  return response.json();
}
function empty(title, text = "") {
  return `<div class="empty"><strong>${escapeHtml(title)}</strong>${text ? `<span>${escapeHtml(text)}</span>` : ""}</div>`;
}
function metric(label, value, note = "") {
  return `<div class="metric"><span>${escapeHtml(label)}</span><strong>${escapeHtml(value)}</strong>${note ? `<small>${escapeHtml(note)}</small>` : ""}</div>`;
}
function table(headers, rows, emptyText = "Пока нет записей.") {
  if (!rows?.length) return empty(emptyText);
  return `<div class="table-wrap"><table class="data-table"><thead><tr>${headers.map(h => `<th>${escapeHtml(h.label)}</th>`).join("")}</tr></thead><tbody>${rows.map(row => `<tr>${headers.map(h => `<td>${h.render ? h.render(row) : escapeHtml(row[h.key] ?? "—")}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
}
function showPage(id) {
  state.currentPage = id;
  document.querySelectorAll(".page").forEach(el => el.classList.toggle("active", el.id === `page-${id}`));
  document.querySelectorAll(".nav-item[data-page]").forEach(el => el.classList.toggle("active", el.dataset.page === id));
  document.querySelectorAll(".nav-item[data-module]").forEach(el => el.classList.toggle("active", el.dataset.module === state.selectedModule && id === "module"));
}
function bindNavigation() {
  $(".nav-item[data-page='players']").addEventListener("click", () => {
    state.selectedModule = null;
    showPage("players");
  });
  $(".nav-item[data-page='activity']").addEventListener("click", () => {
    state.selectedModule = null;
    showPage("activity");
    loadActivity();
  });

  $(".nav-item[data-page='items']").addEventListener("click", () => {
    state.selectedModule = null;
    showPage("items");
    loadGuildItems(true);
  });

  $(".nav-item[data-page='heroes']").addEventListener("click", () => {
    state.selectedModule = null;
    showPage("heroes");
    loadGuildHeroes(true);
  });

  const heroesContainer = $("#guild-heroes-content");
  heroesContainer.addEventListener("click", event => {
    const sortButton = event.target.closest("[data-heroes-sort]");
    if (sortButton) {
      const key = sortButton.dataset.heroesSort;
      if (guildHeroesView.sort === key) {
        guildHeroesView.direction = guildHeroesView.direction === "asc" ? "desc" : "asc";
      } else {
        guildHeroesView.sort = key;
        guildHeroesView.direction = ["level", "power", "stats.hp", "stats.atk", "stats.mag", "stats.def"].includes(key)
          ? "desc" : "asc";
      }
      renderGuildHeroes();
      return;
    }
    const playerButton = event.target.closest("[data-heroes-player]");
    if (playerButton && heroesContainer.contains(playerButton)) {
      const login = playerButton.dataset.heroesPlayer;
      showPage("players");
      loadPlayers().then(() => openPlayer(login));
    }
  });

  const itemsContainer = $("#guild-items-content");
  itemsContainer.addEventListener("click", event => {
    const sortButton = event.target.closest("[data-items-sort]");
    if (sortButton) {
      const key = sortButton.dataset.itemsSort;
      if (guildItemsView.sort === key) {
        guildItemsView.direction = guildItemsView.direction === "asc" ? "desc" : "asc";
      } else {
        guildItemsView.sort = key;
        guildItemsView.direction = ["quantity", "player_count", "enhancement"].includes(key) ? "desc" : "asc";
      }
      renderGuildItems();
      return;
    }
    const playerButton = event.target.closest("[data-player]");
    if (playerButton && itemsContainer.contains(playerButton)) {
      const login = playerButton.dataset.player;
      showPage("players");
      loadPlayers().then(() => openPlayer(login));
    }
  });
  itemsContainer.addEventListener("change", event => {
    if (event.target.matches("[data-items-rarity]")) {
      guildItemsView.rarity = event.target.value;
      renderGuildItems();
    }
  });
}

async function loadStatus() {
  try {
    const data = await api("/api/status");
    const issues = data.modules?.with_issues || 0;
    $("#connection-dot").className = issues ? "dot warn" : "dot good";
    $("#status-text").textContent = issues ? "Часть разделов временно не обновляется" : "Сайт статистики работает";
  } catch {
    $("#connection-dot").className = "dot bad";
    $("#status-text").textContent = "Нет соединения с сайтом статистики";
  }
}

async function loadModules() {
  try {
    const response = await api("/api/modules");
    state.modules = (response.items || []).sort((a, b) => {
      const ai = MODULE_ORDER.indexOf(a.id), bi = MODULE_ORDER.indexOf(b.id);
      return (ai < 0 ? 99 : ai) - (bi < 0 ? 99 : bi);
    });
    $("#module-nav").innerHTML = state.modules.map(module => `
      <button class="nav-item ${module.enabled ? "" : "nav-disabled"}" data-module="${escapeHtml(module.id)}">
        <span class="nav-icon">${ICONS[module.id] || "◈"}</span>${escapeHtml(MODULE_LABELS[module.id] || module.name)}
        ${module.enabled ? "" : `<span class="nav-soon">скоро</span>`}
      </button>`).join("");
    $("#module-nav").querySelectorAll("[data-module]").forEach(button => {
      button.addEventListener("click", () => openModule(button.dataset.module));
    });
    showPage(state.selectedModule ? "module" : state.currentPage || "players");
  } catch {
    $("#module-nav").innerHTML = empty("Разделы пока недоступны.");
  }
}

function renderGuildItems() {
  if (!guildItemsSnapshot) return;
  $("#guild-items-content").innerHTML = window.guildItemsUI.render(
    guildItemsSnapshot, guildItemsView
  );
}

async function loadGuildItems(force = false) {
  const container = $("#guild-items-content");
  if (guildItemsSnapshot && !force) {
    renderGuildItems();
    return;
  }
  const seq = ++state.guildItemsSeq;
  container.innerHTML = '<div class="empty">Загружаем актуальные предметы игроков…</div>';
  try {
    const result = await api("/api/modules/guilds/items");
    if (seq !== state.guildItemsSeq) return;
    guildItemsSnapshot = result;
    renderGuildItems();
    if (!result.available) {
      container.innerHTML = empty(
        "Сохранённых предметов пока нет",
        "Сбор экипировки начнётся в ближайших циклах обновления гильдий."
      );
    }
  } catch {
    if (seq !== state.guildItemsSeq) return;
    container.innerHTML = empty(
      "Не удалось загрузить предметы",
      "Попробуйте обновить страницу или повторить запрос."
    );
  }
}


function renderGuildHeroes() {
  if (!guildHeroesSnapshot) return;
  $("#guild-heroes-content").innerHTML = window.guildHeroesUI.render(
    guildHeroesSnapshot, guildHeroesView
  );
}

async function loadGuildHeroes(force = false) {
  const container = $("#guild-heroes-content");
  if (guildHeroesSnapshot && !force) {
    renderGuildHeroes();
    return;
  }
  const seq = ++state.guildHeroesSeq;
  container.innerHTML = '<div class="empty">Загружаем актуальные профили героев…</div>';
  try {
    const result = await api("/api/modules/guilds/heroes");
    if (seq !== state.guildHeroesSeq) return;
    guildHeroesSnapshot = result;
    renderGuildHeroes();
    if (!result.available) {
      container.innerHTML = empty(
        "Сохранённых профилей героев пока нет",
        "Сбор данных начнётся в ближайших циклах обновления гильдий."
      );
    }
  } catch {
    if (seq !== state.guildHeroesSeq) return;
    container.innerHTML = empty(
      "Не удалось загрузить героев",
      "Попробуйте обновить страницу или повторить запрос."
    );
  }
}


async function loadPlayers(reset = true) {
  if (reset) state.playersOffset = 0;
  const container = $("#players-list");
  const seq = ++state.seq.players;
  if (reset) container.innerHTML = `<div class="empty">Загрузка списка…</div>`;
  try {
    const q = encodeURIComponent(state.search);
    const result = await api(`/api/players?q=${q}&limit=80&offset=${state.playersOffset}`);
    if (seq !== state.seq.players) return;
    state.playersTotal = result.total || 0;
    $("#players-total").textContent = numberText(state.playersTotal);
    $("#player-count").textContent = `${numberText(result.items.length)} из ${numberText(result.total)}`;
    if (reset) container.innerHTML = "";
    if (!result.items.length && reset) container.innerHTML = empty("Пока нет игроков", "Они появятся здесь, когда будут встречены в общих игровых данных.");
    result.items.forEach(player => {
      const button = document.createElement("button");
      button.className = `player-row ${state.selectedLogin === player.login ? "selected" : ""}`;
      const sources = (player.sources || []).map(source => SOURCE_LABELS[source] || source).slice(0, 3);
      button.innerHTML = `
        <span class="avatar">${escapeHtml((player.display_name || player.login).slice(0, 1).toUpperCase())}</span>
        <span class="player-ident"><strong>${escapeHtml(player.display_name || player.login)}</strong><small>@${escapeHtml(player.login)}</small></span>
        <span class="player-last">${escapeHtml(shortDate(player.last_seen_at))}</span>`;
      button.title = sources.length ? `Замечен в разделах: ${sources.join(", ")}` : "Профиль игрока";
      button.addEventListener("click", () => openPlayer(player.login));
      container.appendChild(button);
    });
    state.playersOffset += result.items.length;
    $("#players-more").hidden = state.playersOffset >= state.playersTotal || result.items.length === 0;
  } catch (error) {
    if (seq !== state.seq.players) return;
    container.innerHTML = empty("Не удалось загрузить игроков", "Попробуйте обновить страницу.");
  }
}

const AUCTION_TRADE_SETTINGS_PREFIX = "multidonate:auction-trade:v1:";

function readAuctionTradeSettings(login) {
  try {
    const raw = window.localStorage.getItem(AUCTION_TRADE_SETTINGS_PREFIX + login);
    const parsed = raw ? JSON.parse(raw) : {};
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
  } catch {
    return {};
  }
}

function writeAuctionTradeSettings(login, settings) {
  try {
    window.localStorage.setItem(
      AUCTION_TRADE_SETTINGS_PREFIX + login,
      JSON.stringify(settings),
    );
  } catch {
    // The estimate still works for the current render when browser storage is unavailable.
  }
}

function auctionTradeCashLabel(result) {
  if (result.cashResult !== null) return numberText(result.cashResult);
  if (!result.pricingComplete) return "Не все цены известны";
  if (result.purchaseQuantity > 0 && result.unitPurchasePrice === null) return "Укажите закупку";
  return "—";
}

function auctionTradePurchaseCostLabel(result) {
  return result.purchaseCost === null ? "Укажите закупку" : numberText(result.purchaseCost);
}

function renderAuctionTradeCalculator(section, login) {
  const items = Array.isArray(section.trade_items) ? section.trade_items : [];
  if (!items.length) {
    return '<section class="auction-cycle-section">' +
      '<h4>Оценка торгового цикла</h4>' +
      '<p class="auction-cycle-note">Пока нет сгруппированных лотов для расчёта.</p>' +
      '</section>';
  }

  const settings = readAuctionTradeSettings(login);
  const rows = items.map(item => {
    const itemId = String(item.item_id || "");
    if (!itemId) return "";
    const saved = settings[itemId] && typeof settings[itemId] === "object"
      ? settings[itemId]
      : {};
    const startingStock = saved.startingStock === undefined ? "0" : String(saved.startingStock);
    const purchasePrice = saved.purchasePrice === undefined ? "" : String(saved.purchasePrice);
    const disappearedQuantity = Number(item.disappeared_quantity) || 0;
    const activeQuantity = Number(item.active_quantity) || 0;
    const grossProceeds = Number(item.gross_proceeds) || 0;
    const pricingComplete = item.pricing_complete !== false;
    const estimate = window.auctionProfitUtils.calculateTradeResult({
      disappearedQuantity,
      activeQuantity,
      startingStock,
      purchasePrice,
      grossProceeds,
      pricingComplete,
    });
    const key = encodeURIComponent(itemId);
    const revenue = pricingComplete ? numberText(grossProceeds) : "—";
    const cash = auctionTradeCashLabel(estimate);
    const pricingNote = pricingComplete
      ? ""
      : ' <small class="cell-sub">цена есть не у всех исчезнувших лотов</small>';

    return '<tr data-auction-cycle-row="' + escapeHtml(key) + '"' +
      ' data-disappeared-quantity="' + disappearedQuantity + '"' +
      ' data-active-quantity="' + activeQuantity + '"' +
      ' data-gross-proceeds="' + grossProceeds + '"' +
      ' data-pricing-complete="' + (pricingComplete ? "1" : "0") + '">' +
      '<td><strong>' + escapeHtml(item.item_name || itemId) + '</strong>' +
        '<small class="cell-sub">' + escapeHtml(itemId) + '</small></td>' +
      '<td>' + numberText(disappearedQuantity) + '</td>' +
      '<td>' + numberText(activeQuantity) + '</td>' +
      '<td>' + numberText(item.active_asking_value) + '</td>' +
      '<td>' + (item.active_net_asking_value == null ? "—" : numberText(item.active_net_asking_value)) + '</td>' +
      '<td><input class="auction-cycle-input" type="number" min="0" step="1"' +
        ' value="' + escapeHtml(startingStock) + '"' +
        ' data-auction-cycle-field="starting-stock"' +
        ' aria-label="Начальный запас: ' + escapeHtml(item.item_name || itemId) + '"></td>' +
      '<td><input class="auction-cycle-input" type="number" min="0" step="1"' +
        ' value="' + escapeHtml(purchasePrice) + '" placeholder="—"' +
        ' data-auction-cycle-field="purchase-price"' +
        ' aria-label="Закупочная цена за штуку: ' + escapeHtml(item.item_name || itemId) + '"></td>' +
      '<td><span data-auction-cycle-output="purchase-quantity">' +
        numberText(estimate.purchaseQuantity) + '</span></td>' +
      '<td><span data-auction-cycle-output="purchase-cost">' +
        auctionTradePurchaseCostLabel(estimate) + '</span></td>' +
      '<td><span>' + revenue + '</span>' + pricingNote + '</td>' +
      '<td><strong data-auction-cycle-output="cash-result">' + cash + '</strong></td>' +
      '</tr>';
  }).join("");

  return '<section class="auction-cycle-section">' +
    '<div class="auction-cycle-head"><div><h4>Оценка торгового цикла</h4>' +
      '<p>Отдельный приблизительный расчёт по каждому предмету</p></div></div>' +
    '<p class="auction-cycle-note">Условно считаем исчезнувшие лоты продажами. Докупка = исчезнувшие единицы + текущий остаток − начальный запас. Укажите начальный запас и закупочную цену за штуку. Сумма активных цен — оценка текущей витрины, а значение после комиссии предполагает продажу каждого лота по текущей ставке. Денежный результат модели остаётся до комиссии и сбора за выставление; цены вводятся в тех же единицах, что и цена лота. Настройки сохраняются только в этом браузере.</p>' +
    '<div class="table-wrap"><table class="data-table auction-cycle-table">' +
      '<thead><tr><th>Предмет</th><th>Ушло*</th><th>Сейчас</th><th>Сумма активных цен</th><th>После комиссии</th><th>Начальный запас</th>' +
        '<th>Закупка / шт.</th><th>Докупить</th><th>Расходы</th><th>Поступления</th><th>Остаток по модели</th></tr></thead>' +
      '<tbody>' + rows + '</tbody></table></div>' +
    '<p class="auction-cycle-footnote">* Исчезновение объявления не подтверждает покупку: лот мог быть отменён или истечь. Поступления — сумма цены целых лотов, без умножения на количество. Не включены комиссии, сборы за размещение и другие расходы.</p>' +
    '</section>';
}

function bindAuctionTradeCalculator(root, login) {
  if (!root || !window.auctionProfitUtils) return;
  root.querySelectorAll("[data-auction-cycle-field]").forEach(input => {
    input.addEventListener("input", () => {
      const row = input.closest("[data-auction-cycle-row]");
      if (!row) return;
      let itemId = "";
      try {
        itemId = decodeURIComponent(row.dataset.auctionCycleRow || "");
      } catch {
        return;
      }
      if (!itemId) return;

      const settings = readAuctionTradeSettings(login);
      settings[itemId] = {
        startingStock: row.querySelector('[data-auction-cycle-field="starting-stock"]')?.value ?? "0",
        purchasePrice: row.querySelector('[data-auction-cycle-field="purchase-price"]')?.value ?? "",
      };
      writeAuctionTradeSettings(login, settings);

      const result = window.auctionProfitUtils.calculateTradeResult({
        disappearedQuantity: row.dataset.disappearedQuantity,
        activeQuantity: row.dataset.activeQuantity,
        startingStock: settings[itemId].startingStock,
        purchasePrice: settings[itemId].purchasePrice,
        grossProceeds: row.dataset.grossProceeds,
        pricingComplete: row.dataset.pricingComplete === "1",
      });
      const purchaseQuantity = row.querySelector('[data-auction-cycle-output="purchase-quantity"]');
      const purchaseCost = row.querySelector('[data-auction-cycle-output="purchase-cost"]');
      const cashResult = row.querySelector('[data-auction-cycle-output="cash-result"]');
      if (purchaseQuantity) purchaseQuantity.textContent = numberText(result.purchaseQuantity);
      if (purchaseCost) purchaseCost.textContent = auctionTradePurchaseCostLabel(result);
      if (cashResult) cashResult.textContent = auctionTradeCashLabel(result);
    });
  });
}

function renderAuctionProfile(section, login) {
  if (!section?.available) return "";
  const lots = section.lots || [];
  const stats = section.stats || {};
  const disappearedLots = Number(stats.disappeared_lots || 0);
  const pricedDisappearedLots = Number(stats.priced_disappeared_lots || 0);
  const commissionPercent = stats.sales_commission_percent;
  const commissionKnown = commissionPercent !== null && commissionPercent !== undefined;
  const netRevenue = stats.estimated_net_revenue;
  const revenueValue = disappearedLots > 0 &&
    (pricedDisappearedLots === 0 || netRevenue === null || netRevenue === undefined)
    ? "—"
    : numberText(netRevenue ?? 0);
  const revenueNote = !commissionKnown
    ? "Ставка комиссии с продажи пока неизвестна"
    : disappearedLots === 0
      ? "Исчезнувших объявлений пока нет"
      : 'по ' + numberText(pricedDisappearedLots) + ' из ' + numberText(disappearedLots) +
        ' исчезнувших лотов · комиссия ' + numberText(commissionPercent) +
        '% по последней известной ставке (удержано ' + numberText(stats.estimated_sales_commission) +
        ') · если куплены; без сбора за выставление';
  const activeValueNote = !commissionKnown
    ? "Комиссия не вычитается: её ставка неизвестна"
    : "Условная сумма при продаже всех активных лотов после комиссии " +
      numberText(commissionPercent) + "%; это не подтверждённая выручка";
  return '<section class="profile-section">' +
    '<div class="section-heading"><span class="section-icon">⚖</span><div><h3>Аукцион</h3>' +
      '<p>Объявления, выставленные этим игроком</p></div></div>' +
    '<div class="mini-metrics auction-profile-metrics">' +
      metric("Активных лотов", numberText(stats.active_lots ?? 0)) +
      metric("Единиц выставлено", numberText(stats.active_quantity ?? 0)) +
      metric("Сумма цен витрины", numberText(stats.active_asking_value ?? 0)) +
      metric("После комиссии при продаже", stats.active_net_asking_value == null ? "—" : numberText(stats.active_net_asking_value), activeValueNote) +
      metric("Средняя цена / шт.", numberText(stats.active_average_unit_price)) +
      metric("Всего известных лотов", numberText(stats.known_lots ?? 0)) +
      metric("Условная выручка исчезнувших", revenueValue, revenueNote) +
    '</div>' +
    renderAuctionTradeCalculator(section, login) +
    table([
      { label: "Предмет", render: r => escapeHtml(r.item_name || r.item_id || "—") },
      { label: "Количество", render: r => numberText(r.quantity) },
      { label: "Цена", render: r => numberText(r.price) },
      { label: "Улучшение", render: r => r.enhancement == null ? "—" : "+" + escapeHtml(r.enhancement) },
      { label: "Статус", render: r => '<span class="pill ' + (r.active ? "pill-good" : "") + '">' +
        (r.active ? "На аукционе" : "Завершён") + '</span>' },
    ], lots) +
    '</section>';
}

function renderMineProfile(section) {
  if (!section?.available) return "";
  const p = section.profile || {};
  const contributionRows = section.contributions || [];
  const rankingRows = section.leaderboard || [];
  return `<section class="profile-section">
    <div class="section-heading"><span class="section-icon">⛏</span><div><h3>Шахта</h3><p>Публичные сведения и участие в общих этажах</p></div></div>
    <div class="mini-metrics">${metric("Уровень персонажа", p.level == null ? "—" : numberText(p.level))}${metric("Ячеек с участием", numberText(section.stats?.known_mine_cells ?? 0))}${metric("Этажей", numberText(section.stats?.floors_seen ?? 0))}${metric("Уровень кирки", p.pickaxe_level == null ? "—" : numberText(p.pickaxe_level))}</div>
    ${contributionRows.length ? table([
      { label: "Этаж", render: r => r.floor_number == null ? "—" : `№ ${numberText(r.floor_number)}` },
      { label: "Ячеек", render: r => numberText(r.cells) },
      { label: "Последнее участие", render: r => dateText(r.last_seen_at) },
    ], contributionRows) : empty("Пока нет истории участия", "Данные появятся после сбора общих сведений об этажах.")}
    ${rankingRows.length ? `<h4 class="group-title">Результаты рейтинга</h4>${table([
      { label: "Этаж", render: r => r.floor_number == null ? (r.board_kind === "history" ? "Прошлая" : "Текущая") : `№ ${numberText(r.floor_number)}` },
      { label: "Место", render: r => numberText(r.best_place) },
      { label: "Вклад", render: r => numberText(r.work_value) },
      { label: "Обновлено", render: r => shortDate(r.last_seen_at) },
    ], rankingRows)}` : ""}
  </section>`;
}

function renderChatProfile(section) {
  if (!section?.available) return "";
  const stats = section.stats || {};
  const roomLabel = room => room === "mine" ? "Шахта" : "Город";
  const messageCards = (section.messages || []).map(item => `
    <article class="chat-profile-message">
      <div class="chat-profile-message-meta"><span>${escapeHtml(roomLabel(item.room))}</span><time>${escapeHtml(dateText(item.sent_at || item.received_at))}</time></div>
      <p>${escapeHtml(item.message_text)}</p>
    </article>`).join("");
  const pingCards = (section.pings || []).map(item => `
    <article class="chat-profile-message">
      <div class="chat-profile-message-meta"><span>${escapeHtml(item.sender_name || item.sender_login)} · ${escapeHtml(roomLabel(item.room))}</span><time>${escapeHtml(dateText(item.sent_at || item.received_at))}</time></div>
      <p>${escapeHtml(item.message_text)}</p>
    </article>`).join("");
  return `<section class="profile-section chat-profile-section">
    <div class="section-heading"><span class="section-icon">💬</span><div><h3>Публичные чаты</h3><p>Сообщения и упоминания в городском чате и чате шахты</p></div></div>
    <div class="mini-metrics">
      ${metric("Сообщений отправлено", numberText(stats.messages_sent ?? 0))}
      ${metric("Получено упоминаний", numberText(stats.pings_received ?? 0))}
      ${metric("Отправлено упоминаний", numberText(stats.pings_sent ?? 0))}
    </div>
    <div class="chat-profile-columns">
      <section class="chat-profile-block"><h4>Последние сообщения</h4>${messageCards ? `<div class="chat-profile-list">${messageCards}</div>` : empty("Сообщений пока нет.")}</section>
      <section class="chat-profile-block"><h4>Последние упоминания</h4>${pingCards ? `<div class="chat-profile-list">${pingCards}</div>` : empty("Игрока пока не упоминали.")}</section>
    </div>
  </section>`;
}


function renderGuildsProfile(section) {
  if (!section?.available) return "";
  const stats = section.stats || {};
  const roleNames = {
    leader: "Глава", lead: "Руководство", officer: "Руководство",
    trusted: "Доверенное лицо", novice: "Новичок", member: "Участник",
  };
  const eventNames = {
    first_seen: "Впервые замечен в составе",
    role_changed: "Изменилась роль",
    reappeared: "Повторно появился в составе",
    missing_from_roster: "Не найден в полном составе",
  };
  const memberships = section.memberships || [];
  const events = section.events || [];
  return `<section class="profile-section">
    <div class="section-heading"><span class="section-icon">🛡</span><div><h3>Гильдии</h3><p>Известное членство и изменения публичного состава</p></div></div>
    <div class="mini-metrics">
      ${metric("Гильдий замечено", numberText(stats.guilds_seen ?? 0))}
      ${metric("Активных членств", numberText(stats.active_guilds ?? 0))}
      ${metric("Смен ролей", numberText(stats.role_changes ?? 0))}
      ${metric("Отсутствий в полном составе", numberText(stats.missing_from_roster ?? 0))}
    </div>
    ${table([
      { label: "Гильдия", render: r => `<strong>${escapeHtml(r.guild_name || r.guild_id)}</strong>${r.guild_tag ? ` <span class="muted">[${escapeHtml(r.guild_tag)}]</span>` : ""}` },
      { label: "Роль", render: r => escapeHtml(roleNames[r.role] || r.role) },
      { label: "В гильдии с", render: r => r.joined_at_ms ? dateText(r.joined_at_ms) : "—" },
      { label: "Статус", render: r => r.active ? "В составе" : "Не замечен в последнем полном составе" },
      { label: "Последнее наблюдение", render: r => dateText(r.last_seen_at) },
    ], memberships, "Публичный состав пока не обнаружил игрока.")}
    <h4 class="group-title">История членства</h4>
    ${table([
      { label: "Гильдия", render: r => escapeHtml(r.guild_name || r.guild_id) },
      { label: "Событие", render: r => escapeHtml(eventNames[r.event_type] || r.event_type) },
      { label: "Роль", render: r => escapeHtml([r.old_role, r.new_role].filter(Boolean).map(x => roleNames[x] || x).join(" → ") || "—") },
      { label: "Обнаружено", render: r => dateText(r.observed_at) },
    ], events, "История изменений пока не накоплена.")}
    <p class="muted">Даты наблюдений не равны точному времени вступления или выхода. Отсутствие фиксируется только при совпадении размера состава с заявленным числом участников.</p>
  </section>`;
}

// --- Twitch -----------------------------------------------------------------------------
// Ссылки строятся только из логина, прошедшего проверку; значения API экранируются.
const TWITCH_LOGIN_RE = /^[a-z0-9_]{1,25}$/i;
const TWITCH_BROADCASTER_LABELS = { partner: "Партнёр", affiliate: "Аффилиат", "": "Обычный канал" };

function twitchChannelUrl(login) {
  const text = String(login ?? "");
  return TWITCH_LOGIN_RE.test(text) ? `https://www.twitch.tv/${encodeURIComponent(text.toLowerCase())}` : "";
}
function twitchLink(login, label) {
  const url = twitchChannelUrl(login);
  const text = escapeHtml(label ?? login);
  return url ? `<a class="text-link" href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${text}</a>` : text;
}
function pluralRu(count, one, few, many) {
  const n = Math.abs(Math.trunc(Number(count)));
  const lastTwo = n % 100, last = n % 10;
  if (lastTwo >= 11 && lastTwo <= 14) return many;
  if (last === 1) return one;
  if (last >= 2 && last <= 4) return few;
  return many;
}
function twitchLiveBadge(viewers) {
  const n = Number(viewers);
  return `<span class="live-badge">В ЭФИРЕ${Number.isFinite(n) ? ` · ${numberText(n)}` : ""}</span>`;
}
function twitchDuration(startedAt, now = Date.now()) {
  const started = new Date(startedAt).getTime();
  if (!startedAt || Number.isNaN(started) || now < started) return "—";
  const minutes = Math.floor((now - started) / 60000);
  return minutes < 60 ? `${minutes} мин` : `${Math.floor(minutes / 60)} ч ${minutes % 60} мин`;
}
function withCompetitionRank(rows, key) {
  // Одинаковые значения делят место, как и «место среди игроков» в профиле.
  let rank = 0, previous;
  return rows.map((row, index) => {
    if (index === 0 || row[key] !== previous) rank = index + 1;
    previous = row[key];
    return { ...row, rank };
  });
}

function renderTwitchChip(section) {
  if (!section?.available) return "";
  const followers = Number(section.stats?.followers);
  const url = twitchChannelUrl(section.channel?.login);
  if (!url) return "";
  const label = followers > 0
    ? `Twitch · ${numberText(followers)} ${pluralRu(followers, "фолловер", "фолловера", "фолловеров")}`
    : "Twitch";
  const chip = `<a class="tag twitch-chip" href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(label)}</a>`;
  return `<div class="profile-chips">${chip}${section.live ? twitchLiveBadge(section.live.viewer_count) : ""}</div>`;
}

function renderTwitchProfile(section) {
  if (!section?.available) return "";
  const stats = section.stats || {};
  const channel = section.channel || {};
  const live = section.live;
  const liveBlock = live ? `
    <div class="twitch-live-banner">
      ${twitchLiveBadge(live.viewer_count)}
      <div><strong class="twitch-title">${escapeHtml(live.title || "Трансляция без названия")}</strong>
      <small>${escapeHtml(live.game_name || "Категория не указана")} · в эфире ${escapeHtml(twitchDuration(live.started_at))}</small></div>
    </div>` : "";
  const followerMetric = Number(stats.followers) > 0
    ? metric("Фолловеров", numberText(stats.followers))
    : "";
  const rankMetric = stats.rank
    ? metric("Место среди игроков", `${numberText(stats.rank)} из ${numberText(stats.ranked_players)}`)
    : "";
  return `<section class="profile-section">
    <div class="section-heading"><span class="section-icon">📺</span><div><h3>Twitch</h3><p>Канал игрока на twitch.tv: ник в игре совпадает с ником на Twitch</p></div></div>
    ${liveBlock}
    <div class="mini-metrics">
      ${followerMetric}
      ${rankMetric}
      ${metric("Тип канала", TWITCH_BROADCASTER_LABELS[channel.broadcaster_type] || TWITCH_BROADCASTER_LABELS[""])}
    </div>
    <p>${twitchLink(channel.login, "Открыть канал на Twitch")}</p>
    <p class="muted">Канал показывается после подтверждения совпадения ника. Счётчик фолловеров и место в рейтинге отображаются, если у канала есть хотя бы один фолловер; последняя проверка: ${escapeHtml(dateText(section.followers_checked_at))}.</p>
  </section>`;
}


async function loadPlayerHero(panel, login, profileSequence) {
  const heroPanel = panel.querySelector('[data-profile-panel="hero"]');
  if (!heroPanel || heroPanel.dataset.heroLoaded === "true" || heroPanel.dataset.heroLoading === "true") return;
  heroPanel.dataset.heroLoading = "true";
  heroPanel.innerHTML = empty("Загружаем сведения о герое…");
  try {
    const result = await api("/api/players/" + encodeURIComponent(login) + "/hero");
    if (profileSequence !== state.seq.profile || state.selectedLogin !== login) return;
    if (!result || !result.hero) throw new Error("Hero response is empty");
    heroPanel.innerHTML = window.heroProfile.render(result.hero);
    heroPanel.dataset.heroLoaded = "true";
  } catch {
    if (profileSequence !== state.seq.profile || state.selectedLogin !== login) return;
    heroPanel.innerHTML = empty(
      "Не удалось загрузить героя",
      "Данные могут быть недоступны для текущей гильдии. Попробуйте открыть вкладку ещё раз."
    );
  } finally {
    if (profileSequence === state.seq.profile) heroPanel.dataset.heroLoading = "false";
  }
}


async function openPlayer(login) {
  state.selectedLogin = login;
  $("#players-list").querySelectorAll(".player-row").forEach(row => {
    row.classList.toggle("selected", row.querySelector(".player-ident small")?.textContent === "@" + login);
  });
  const panel = $("#player-profile");
  const seq = ++state.seq.profile;
  panel.innerHTML = `<div class="empty">Загружаем профиль ${escapeHtml(login)}…</div>`;
  try {
    const result = await api(`/api/players/${encodeURIComponent(login)}`);
    if (seq !== state.seq.profile) return;
    const player = result.player || {};
    const moduleSections = result.modules || {};
    const sourceTags = (player.sources || []).map(source =>
      `<span class="tag">${escapeHtml(SOURCE_LABELS[source.source] || source.source)}</span>`
    ).join("");
    const activity = result.activity || {};
    const estimatedMinutes = activity.estimated_playtime_minutes;
    const estimatedText = estimatedMinutes == null
      ? "Недостаточно данных"
      : estimatedMinutes < 60
        ? `${numberText(estimatedMinutes)} мин`
        : `${Math.floor(estimatedMinutes / 60)} ч ${estimatedMinutes % 60} мин`;
    const activityEvents = Array.isArray(activity.events) ? activity.events : [];
    const activityTimeline = activityEvents.slice(0, 100).map(event => {
      const source = SOURCE_LABELS[event.source] || event.source;
      const label = event.kind === "interaction"
        ? (event.source === "mine"
          ? "Обнаружен среди копающих"
          : event.source === "auction"
            ? "Выставил новый лот"
            : "Публичное сообщение")
        : "Обнаружен в разделе";
      const time = event.first_seen_at === event.last_seen_at
        ? dateText(event.first_seen_at)
        : `${dateText(event.first_seen_at)} — ${dateText(event.last_seen_at)}`;
      const count = Number(event.seen_count) > 1 ? ` · ${numberText(event.seen_count)} наблюдений` : "";
      return `<li class="player-activity-event"><span class="player-activity-marker"></span><div><strong>${escapeHtml(label)} · ${escapeHtml(source)}</strong><small>${escapeHtml(time)}${escapeHtml(count)}</small></div></li>`;
    }).join("");
    const activityHtml = `
      <section class="player-activity">
        <div class="player-activity-head"><div><h3>Активность</h3><p>Когда игрок появлялся в общих данных модулей</p></div>
          <div class="player-activity-estimate"><strong>${escapeHtml(estimatedText)}</strong><small>оценка по чату и присутствию в шахте</small></div>
        </div>
        <p class="player-activity-note">Это приблизительная оценка, а не фактическое время онлайн. Учитываются промежутки между публичными сообщениями и повторными обнаружениями игрока в текущем списке копающих шахты, если разрыв не превышает 30 минут. Недельный рейтинг, история этажей, карточки игроков и обнаружения в аукционе в оценку не входят.</p>
        ${activityTimeline ? `<ol class="player-activity-timeline">${activityTimeline}</ol>` : `<div class="muted">Наблюдений пока нет.</div>`}
      </section>`;
    const overview = `
      <div class="profile-overview">
        <div class="profile-meta"><span>Впервые замечен: <b>${escapeHtml(dateText(player.first_seen_at))}</b></span><span>Последняя активность: <b>${escapeHtml(dateText(player.last_seen_at))}</b></span></div>
        <div class="profile-sources">${sourceTags || `<span class="muted">Пока нет дополнительных данных.</span>`}</div>
        ${activityHtml}
      </div>`;
    const tabs = [{ id: "overview", label: "Обзор", content: overview }];
    if (moduleSections.auction?.available) tabs.push({ id: "auction", label: "Аукцион", content: renderAuctionProfile(moduleSections.auction, login) });
    if (moduleSections.mine?.available) tabs.push({ id: "mine", label: "Шахта", content: renderMineProfile(moduleSections.mine) });
    if (moduleSections.guilds?.available) tabs.push({ id: "guilds", label: "Гильдии", content: renderGuildsProfile(moduleSections.guilds) });
    const hasActiveGuildMembership = Array.isArray(moduleSections.guilds?.memberships)
      && moduleSections.guilds.memberships.some(member => member.active === true || Number(member.active) === 1);
    if (hasActiveGuildMembership) tabs.push({
      id: "hero", label: "Герой",
      content: '<div class="empty">Выберите вкладку, чтобы загрузить данные героя.</div>'
    });
    if (moduleSections.chat?.available) tabs.push({ id: "chat", label: "Чаты", content: renderChatProfile(moduleSections.chat) });
    if (moduleSections.twitch?.available) tabs.push({ id: "twitch", label: "Twitch", content: renderTwitchProfile(moduleSections.twitch) });
    if (moduleSections.arena?.available) tabs.push({ id: "arena", label: "Арена", content: renderArenaProfile(moduleSections.arena) });

    panel.innerHTML = `
      <div class="profile-head">
        <span class="avatar avatar-large">${escapeHtml((player.display_name || login).slice(0, 1).toUpperCase())}</span>
        <div><div class="eyebrow">ПРОФИЛЬ ИГРОКА</div><h2>${escapeHtml(player.display_name || login)}</h2><p class="profile-login">@${escapeHtml(login)}</p>${renderTwitchChip(moduleSections.twitch)}</div>
      </div>
      <div class="profile-source-tabs" role="tablist" aria-label="Источники данных профиля">
        ${tabs.map((tab, index) => `<button type="button" class="profile-source-tab ${index === 0 ? "active" : ""}" data-profile-tab="${tab.id}" role="tab" aria-selected="${index === 0}">${tab.label}</button>`).join("")}
      </div>
      <div class="profile-source-panels">
        ${tabs.map((tab, index) => `<section class="profile-source-panel" data-profile-panel="${tab.id}" role="tabpanel"${index ? " hidden" : ""}>${tab.content}</section>`).join("")}
      </div>`;

    panel.querySelectorAll("[data-profile-tab]").forEach(button => {
      button.addEventListener("click", () => {
        const selected = button.dataset.profileTab;
        panel.querySelectorAll("[data-profile-tab]").forEach(tab => {
          const active = tab.dataset.profileTab === selected;
          tab.classList.toggle("active", active);
          tab.setAttribute("aria-selected", String(active));
        });
        panel.querySelectorAll("[data-profile-panel]").forEach(section => {
          section.hidden = section.dataset.profilePanel !== selected;
        });
        if (selected === "hero") loadPlayerHero(panel, login, seq);
      });
    });
    const arenaProfilePanel = panel.querySelector('[data-profile-panel="arena"]');
    if (arenaProfilePanel) {
      arenaProfilePanel.addEventListener("click", event => {
        const link = event.target.closest("[data-player]");
        if (link && arenaProfilePanel.contains(link)) openPlayer(link.dataset.player);
      });
    }
    const auctionProfilePanel = panel.querySelector('[data-profile-panel="auction"]');
    if (auctionProfilePanel) bindAuctionTradeCalculator(auctionProfilePanel, login);
    if (window.matchMedia("(max-width: 800px)").matches) {
      panel.scrollIntoView({ block: "start" });
    }
  } catch (error) {
    if (seq !== state.seq.profile) return;
    panel.innerHTML = empty("Не удалось открыть профиль", "Попробуйте обновить страницу.");
  }
}
function friendlyModuleStatus(summary) {
  if (!summary?.enabled) return `<div class="notice">Новые данные этого раздела пока не поступают.</div>`;
  if (summary.has_issue) return `<div class="notice">Раздел временно не получил новые данные. Уже собранная статистика сохранена.</div>`;
  if (!summary.last_success_at) return `<div class="notice">Ожидаем первые данные из игры.</div>`;
  return `<div class="updated-at">Последнее обновление: ${escapeHtml(dateText(summary.last_success_at))}</div>`;
}

function renderAuction(data) {
  return window.auctionItemStats.render(data);
}

function renderCity(data) {
  const stores = data.stores || [];
  const items = data.items || [];
  const sections = data.sections || [];
  const grouped = new Map();
  for (const item of items) {
    const key = item.store_key || "other";
    if (!grouped.has(key)) grouped.set(key, []);
    grouped.get(key).push(item);
  }
  let html = `<section class="store-grid">${stores.map(store => {
    const title = store.title || store.place || STORE_LABELS[store.store_key] || store.store_key;
    const count = sections.filter(s => s.store_key === store.store_key).reduce((n, s) => n + Number(s.item_count || 0), 0);
    return `<article class="store-card"><span class="store-icon">🏪</span><div><strong>${escapeHtml(title)}</strong><small>${numberText(count)} позиций</small></div></article>`;
  }).join("")}</section>`;
  for (const store of stores) {
    const rows = grouped.get(store.store_key) || [];
    const title = store.title || store.place || STORE_LABELS[store.store_key] || store.store_key;
    html += `<section class="panel content-panel"><div class="panel-head"><div><h2>${escapeHtml(title)}</h2><p>Ассортимент городской витрины</p></div><span class="count-chip">${numberText(rows.length)}</span></div>`;
    const bySection = new Map();
    rows.forEach(row => { const key = row.section || "items"; if (!bySection.has(key)) bySection.set(key, []); bySection.get(key).push(row); });
    for (const [key, group] of bySection) {
      html += `<h3 class="group-title">${escapeHtml(SECTION_LABELS[key] || "Товары")}</h3>`;
      html += `<div class="city-items">${group.map(item => `<article class="city-item">
        <div class="city-item-main"><strong>${escapeHtml(item.name || item.item_id)}</strong><small>${escapeHtml([RARITY_LABELS[item.rarity] || item.rarity, ROLE_LABELS[item.role] || item.role, item.stand_name].filter(Boolean).join(" · "))}</small></div>
        <div class="city-price">${escapeHtml(item.price_text || numberText(item.price ?? item.coins))}</div>
        ${item.description ? `<p>${escapeHtml(item.description)}</p>` : ""}
      </article>`).join("")}</div>`;
    }
    html += `</section>`;
  }
  if (!stores.length) html += `<section class="panel content-panel">${empty("Городские витрины пока не загружены.")}</section>`;
  return html;
}

function mineTable(headers, rows, emptyText = "Пока нет записей.") {
  if (!rows?.length) return empty(emptyText);
  const visibleLimit = 20;
  const renderedRows = rows.map((row, index) => {
    const extra = index >= visibleLimit ? " hidden data-mine-extra" : "";
    const cells = headers.map(h => "<td>" + (h.render ? h.render(row) : escapeHtml(row[h.key] ?? "—")) + "</td>").join("");
    return "<tr" + extra + ">" + cells + "</tr>";
  }).join("");
  const headerCells = headers.map(h => "<th>" + escapeHtml(h.label) + "</th>").join("");
  const hiddenCount = Math.max(0, rows.length - visibleLimit);
  const expand = hiddenCount
    ? '<button type="button" class="button secondary mine-table-expand" data-mine-expand>Показать ещё ' + numberText(hiddenCount) + " строк</button>"
    : "";
  return '<div class="mine-table-block"><div class="table-wrap"><table class="data-table"><thead><tr>'
    + headerCells + "</tr></thead><tbody>" + renderedRows + "</tbody></table></div>" + expand + "</div>";
}
function renderMine(data) {
  const latest = data.global || {};
  const floor = data.floor || {};
  const players = data.players || [];
  const contributors = data.current_floor_contributors || [];
  const leaderboard = data.leaderboard || [];
  const biomeKey = floor.biome || latest.biome;
  const biome = BIOME_LABELS[biomeKey] || biomeKey || "—";
  const danger = floor.danger ?? latest.danger;
  const floorNumber = floor.floor_number ?? latest.floor_number;
  let html = `<section class="mine-hero panel">
    <div class="mine-hero-title"><span class="mine-emblem">⛏</span><div><div class="eyebrow">ОБЩАЯ АКТИВНОСТЬ</div><h2>${escapeHtml(latest.mine_name || "Шахта")}</h2><p>${escapeHtml(latest.district || "Общая статистика шахты")}</p></div></div>
    <div class="mine-metrics">
      ${metric("Игроков в шахте", latest.players_here == null ? "—" : numberText(latest.players_here))}
      ${metric("Сейчас копают", latest.players_digging == null ? "—" : numberText(latest.players_digging))}
      ${metric("Гуляют по шахте", latest.players_walking == null ? "—" : numberText(latest.players_walking))}
    </div>
  </section>
  <div class="chat-charts-grid">
    <section class="panel content-panel chat-chart-panel">
      <div class="panel-head"><div><h2>Копающие по дням</h2><p>Максимум одновременно копающих · последние 30 дней</p></div><span class="count-chip">30 дней</span></div>
      ${renderActivityChart(data.digging_timeline, "day", "diggers", "Максимум одновременно копающих")}
    </section>
    <section class="panel content-panel chat-chart-panel">
      <div class="panel-head"><div><h2>Копающие по часам</h2><p>Максимум одновременно копающих · последние 24 часа</p></div><span class="count-chip">24 часа</span></div>
      ${renderActivityChart(data.digging_hourly_timeline, "hour", "diggers", "Максимум одновременно копающих")}
    </section>
  </div>`;
  if (floor.floor_key || floorNumber != null) {
    html += `<section class="panel content-panel"><div class="panel-head"><div><h2>Текущий этаж</h2><p>${escapeHtml(biome)}${danger != null ? ` · опасность ${escapeHtml(danger)}` : ""}</p></div><span class="count-chip">№ ${escapeHtml(floorNumber ?? "—")}</span></div>
      <div class="floor-details"><span><small>Самоцвет</small><b>${escapeHtml(GEM_LABELS[floor.gem || latest.gem] || floor.gem || latest.gem || "—")}</b></span><span><small>Копают</small><b>${numberText(floor.workers ?? latest.floor_workers)}</b></span><span><small>Выкопано клеток</small><b>${numberText(floor.dug_cells)}</b></span></div></section>`;
  }
  html += `<section class="panel content-panel"><div class="panel-head"><div><h2>Лучшие копатели недели</h2><p>Общий рейтинг вклада в шахту</p></div></div>
    ${mineTable([
      { label: "Место", render: r => numberText(r.place) },
      { label: "Игрок", render: r => `<button class="text-link" data-player="${escapeHtml(r.login)}">${escapeHtml(r.login)}</button>` },
      { label: "Вклад", render: r => numberText(r.work_value) },
    ], leaderboard, "Рейтинг появится после первых обновлений шахты.")}
  </section>`;
  html += `<div class="mine-table-grid">`;
  html += `<section class="panel content-panel"><div class="panel-head"><div><h2>Участники шахты</h2><p>Игроки, замеченные в общих данных шахты</p></div><span class="count-chip">${numberText(data.counts?.players_known ?? players.length)}</span></div>
    ${mineTable([
      { label: "Игрок", render: r => `<button class="text-link" data-player="${escapeHtml(r.login)}">${escapeHtml(r.display_name || r.login)}</button>` },
      { label: "Уровень", render: r => numberText(r.level) },
      { label: "Кирка", render: r => numberText(r.pickaxe_level) },
      { label: "Последнее участие", render: r => shortDate(r.last_seen_at) },
    ], players, "Пока нет карточек участников. Игроки появятся после сбора общего рейтинга или публичных карточек.")}
  </section>`;
  html += `<section class="panel content-panel"><div class="panel-head"><div><h2>Вклад в текущий этаж</h2><p>Сколько клеток отмечено за каждым участником</p></div></div>
    ${mineTable([
      { label: "Игрок", render: r => `<button class="text-link" data-player="${escapeHtml(r.login)}">${escapeHtml(r.login)}</button>` },
      { label: "Клеток", render: r => numberText(r.cells) },
      { label: "Последнее участие", render: r => shortDate(r.last_seen_at) },
    ], contributors, "Пока нет данных о вкладе в текущий этаж.")}
  </section>`;
  html += `</div>`;
  return html;
}

function questKindLabel(kind) {
  const labels = {
    map: "Карта", battle: "Бой", gather: "Сбор", rest: "Привал",
    travel: "Переход", town: "Город", trap: "Ловушка",
    treasure: "Сокровищница", event: "Событие",
  };
  return labels[kind] || kind || "Неизвестный этап";
}

function questRowTitle(row) {
  if (!row || typeof row !== "object") return "";
  return row.b?.title || row.tr?.name || row.ev?.name || row.pz?.name || "";
}

function renderQuest(data) {
  const s = data.state || { active: false };
  const details = [];
  // metric() already escapes its arguments; escaping here as well would show "&amp;".
  if (s.event_type) details.push(metric("Тип этапа", questKindLabel(s.event_type)));
  if (s.title) details.push(metric("Событие", s.title));
  if (s.territory) details.push(metric("Местность", s.territory));
  if (s.participant_count !== null && s.participant_count !== undefined) {
    details.push(metric("Участников", numberText(s.participant_count)));
  }
  if (s.delay_seconds !== null && s.delay_seconds !== undefined) {
    details.push(metric("Задержка", `${numberText(s.delay_seconds)} с`));
  }
  const history = Array.isArray(data.history) ? data.history : [];
  const historyHtml = history.length ? `<section class="panel content-panel">
    <div class="panel-head"><div><h2>Изменения похода</h2><p>Сохраняются только новые состояния, без повторяющихся heartbeat-сообщений</p></div><span class="count-chip">${numberText(data.counts?.state_changes ?? history.length)}</span></div>
    <div class="quest-history-list">${history.map(item => {
      const label = questRowTitle(item.row);
      const subtitle = [item.title, item.territory].filter(Boolean).join(" · ");
      return `<div class="quest-history-item"><div><strong>${escapeHtml(label || item.title || questKindLabel(item.event_type))}</strong><p>${escapeHtml(subtitle || questKindLabel(item.event_type))}</p></div><span class="muted">${escapeHtml(dateText(item.event_at || item.received_at))}</span></div>`;
    }).join("")}</div>
  </section>` : "";
  return `<section class="panel content-panel quest-card">
    <div class="quest-status"><span class="quest-symbol">🧭</span><div><h2>${s.active ? "Поход активен" : "Поход сейчас не активен"}</h2><p>Состояние обновлено: ${escapeHtml(dateText(s.updated_at))}</p></div><span class="pill ${s.active ? "pill-good" : ""}">${s.active ? "Идёт" : "Не активен"}</span></div>
    ${s.active && details.length ? `<div class="mini-metrics">${details.join("")}</div>` : ""}
    ${s.active && s.event_at ? `<p class="muted">Время этапа: ${escapeHtml(dateText(s.event_at))}</p>` : ""}
  </section>${historyHtml}`;
}

function renderActivityChart(points, mode = "day", valueKey = "messages", subject = "Значения") {
  const values = Array.isArray(points) ? points : [];
  if (!values.length) return empty("Истории за этот период пока нет.");
  const numeric = values.map(point => {
    const raw = point?.[valueKey];
    if (raw == null || raw === "") return null;
    const number = Number(raw);
    return Number.isFinite(number) ? number : null;
  });
  if (!numeric.some(value => value != null)) {
    return empty("Наблюдений за этот период пока нет.", "График заполнится после следующих сборов.");
  }
  const max = Math.max(1, ...numeric.filter(value => value != null));
  const width = 600, height = 210, left = 42, right = 12, top = 14, bottom = 30;
  const hasGap = numeric.some(value => value == null);
  const coords = values.map((point, index) => ({
    x: left + (values.length <= 1 ? 0 : index * (width - left - right) / (values.length - 1)),
    y: numeric[index] == null ? null : top + (1 - numeric[index] / max) * (height - top - bottom),
    value: numeric[index],
    label: mode === "hour" ? point.hour : point.date,
  }));
  const grid = [0, 0.5, 1].map(fraction => {
    const y = top + fraction * (height - top - bottom);
    const value = Math.round(max * (1 - fraction));
    return `<line x1="${left}" y1="${y}" x2="${width - right}" y2="${y}" class="chat-chart-grid"/><text x="${left - 9}" y="${y + 4}" text-anchor="end" class="chat-chart-axis">${numberText(value)}</text>`;
  }).join("");
  const label = value => {
    if (!value) return "—";
    if (mode === "day") {
      // YYYY-MM-DD is a calendar date, not a UTC instant. Parse it at local noon
      // to avoid browser time-zone offsets shifting the label to the previous day.
      const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(value));
      if (match) {
        const parsedDay = new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]), 12);
        const options = { day: "numeric", month: "short" };
        if (Number(match[1]) !== new Date().getFullYear()) options.year = "numeric";
        return parsedDay.toLocaleDateString("ru-RU", options);
      }
      const parsedDay = new Date(value);
      return Number.isNaN(parsedDay.getTime()) ? String(value) : parsedDay.toLocaleDateString("ru-RU", { day: "numeric", month: "short", year: "numeric" });
    }
    const parsedHour = new Date(value);
    return Number.isNaN(parsedHour.getTime())
      ? String(value)
      : parsedHour.toLocaleString("ru-RU", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  };
  const segments = [];
  let current = [];
  coords.forEach(point => {
    if (point.value == null) {
      if (current.length) segments.push(current);
      current = [];
      return;
    }
    current.push(point);
  });
  if (current.length) segments.push(current);
  const lines = segments.filter(segment => segment.length > 1).map(segment =>
    `<polyline class="chat-chart-line" points="${segment.map(point => `${point.x.toFixed(1)},${point.y.toFixed(1)}`).join(" ")}"/>`
  ).join("");
  const dots = coords.filter((point, index) => {
    if (point.value == null) return false;
    if (hasGap) return true;
    return point.value > 0 && (index === 0 || index === coords.length - 1 || point.value === max);
  }).map(point =>
    `<circle class="chat-chart-dot" cx="${point.x}" cy="${point.y}" r="3.5"><title>${escapeHtml(label(point.label))}: ${escapeHtml(numberText(point.value))}</title></circle>`
  ).join("");
  const tickIndices = window.activityChartUtils.getTimeTickIndices(coords.length, 6);
  const axisLabel = value => {
    if (mode !== "hour") return label(value);
    const parsedHour = new Date(value);
    return Number.isNaN(parsedHour.getTime())
      ? String(value)
      : parsedHour.toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
  };
  const timeGrid = tickIndices.slice(1, -1).map(index => {
    const x = coords[index].x;
    return `<line x1="${x}" y1="${top}" x2="${x}" y2="${height - bottom}" class="chat-chart-time-grid"/>`;
  }).join("");
  const timeLabels = tickIndices.map((index, tickPosition) => {
    const point = coords[index];
    const anchor = tickPosition === 0 ? "start" : tickPosition === tickIndices.length - 1 ? "end" : "middle";
    return `<line x1="${point.x}" y1="${height - bottom}" x2="${point.x}" y2="${height - bottom + 5}" class="chat-chart-time-tick"/><text x="${point.x}" y="${height - 7}" text-anchor="${anchor}" class="chat-chart-axis">${escapeHtml(axisLabel(point.label))}</text>`;
  }).join("");
  const period = mode === "hour" ? "по часам за последние 24 часа" : "по дням за последние 30 дней";
  return `<div class="chat-chart-wrap">
    <svg class="chat-chart-svg" viewBox="0 0 ${width} ${height}" role="img" aria-label="${escapeHtml(subject)} ${period}">
      ${grid}
      ${timeGrid}
      ${lines}
      ${dots}
      ${timeLabels}
    </svg>
  </div>`;
}

function renderChat(data) {
  const counts = data.counts || {};
  const wordRows = data.top_words || [];
  const wordIndex = data.word_index || {};
  const senderRows = data.top_senders || [];
  const pingRows = data.top_pinged || [];
  const recentRows = data.recent_messages || [];
  return `
    <section class="chat-hero-metrics metric-grid">
      ${metric("Сообщений в хранилище", numberText(counts.messages ?? 0))}
      ${metric("Авторов", numberText(counts.senders ?? 0))}
      ${metric("Упоминаний", numberText(counts.mentions ?? 0))}
    </section>
    <div class="chat-charts-grid">
      <section class="panel content-panel chat-chart-panel">
        <div class="panel-head"><div><h2>Активность по дням</h2><p>Количество публичных сообщений · последние 30 дней</p></div><span class="count-chip">30 дней</span></div>
        ${renderActivityChart(data.timeline, "day", "messages", "Количество публичных сообщений")}
      </section>
      <section class="panel content-panel chat-chart-panel">
        <div class="panel-head"><div><h2>Активность по часам</h2><p>Количество публичных сообщений · последние 24 часа</p></div><span class="count-chip">24 часа</span></div>
        ${renderActivityChart(data.hourly_timeline, "hour", "messages", "Количество публичных сообщений")}
      </section>
    </div>
    <section class="panel content-panel chat-word-panel">
      <div class="panel-head">
        <div><h2>Наиболее частые слова</h2><p>Предлоги, местоимения, частицы и частые наречия исключены · регистр не учитывается</p></div>
        <span class="count-chip">${wordIndex.indexed_at ? `Индекс: ${escapeHtml(dateText(wordIndex.indexed_at))}` : "Индекс ещё не создан"}</span>
      </div>
      <div class="chat-word-search">
        <input id="chat-word-search-input" class="chat-word-search-input" type="search" maxlength="128"
          placeholder="Начните вводить слово для подсказок и поиска" autocomplete="off" spellcheck="false">
        <div id="chat-word-suggestions" class="chat-word-suggestions" role="listbox" aria-label="Подходящие слова"></div>
        <div id="chat-word-search-result" class="chat-word-search-result" aria-live="polite">
          ${wordIndex.indexed_at ? "Введите начало слова или выберите его из таблицы." : "Индекс будет создан после очередного успешного цикла сбора чата."}
        </div>
        <div id="chat-word-messages" class="chat-word-messages" aria-live="polite"></div>
      </div>
      ${table([
        { label: "Слово", render: row => `<button type="button" class="text-link chat-word-pick" data-chat-word="${escapeHtml(row.word)}">${escapeHtml(row.word)}</button>` },
        { label: "Вхождений", render: row => numberText(row.total_count) },
        { label: "Город", render: row => numberText(row.city_count) },
        { label: "Шахта", render: row => numberText(row.mine_count) },
        { label: "Сообщений", render: row => numberText(row.message_count) },
      ], wordRows, "Слова появятся после первой индексации.")}
      <p class="chat-word-index-note">Индекс обновляется примерно раз в ${numberText(Math.round((wordIndex.interval_seconds || 900) / 60))} мин. Поиск читает готовые счётчики и не пересчитывает историю сообщений.</p>
    </section>
    <div class="chat-ranking-grid">
      <section class="panel content-panel">
        <div class="panel-head"><div><h2>Самые активные авторы</h2><p>Игроки по количеству отправленных сообщений</p></div></div>
        ${table([
          { label: "Игрок", render: row => `<button class="text-link" data-player="${escapeHtml(row.sender_login)}">${escapeHtml(row.display_name || row.sender_login)}</button>` },
          { label: "Сообщений", render: row => numberText(row.message_count) },
          { label: "Последнее", render: row => shortDate(row.last_message_at) },
        ], senderRows, "Пока нет публичных сообщений.")}
      </section>
      <section class="panel content-panel">
        <div class="panel-head"><div><h2>Кого чаще упоминают</h2><p>Уникальные упоминания по сообщениям</p></div></div>
        ${table([
          { label: "Игрок", render: row => row.known_player
            ? `<button class="text-link" data-player="${escapeHtml(row.login)}">${escapeHtml(row.display_name || row.login)}</button>`
            : escapeHtml("@" + row.login) },
          { label: "Пингов", render: row => numberText(row.ping_count) },
          { label: "Последний", render: row => shortDate(row.last_ping_at) },
        ], pingRows, "Упоминаний пока нет.")}
      </section>
    </div>
    <section class="panel content-panel">
      <div class="panel-head"><div><h2>Последние сообщения</h2><p>Только публичные чаты города и шахты</p></div></div>
      ${table([
        { label: "Время", render: row => dateText(row.sent_at || row.received_at) },
        { label: "Чат", render: row => row.room === "mine" ? "Шахта" : "Город" },
        { label: "Игрок", render: row => `<button class="text-link" data-player="${escapeHtml(row.sender_login)}">${escapeHtml(row.display_name || row.sender_login)}</button>` },
        { label: "Сообщение", render: row => `<span class="chat-message-text">${escapeHtml(row.message_text)}</span>` },
      ], recentRows, "Пока нет сохранённых сообщений.")}
    </section>
  `;
}

function bindChatWordMessageLinks(container) {
  if (!container) return;
  // Message cards are rendered after the initial module markup. Delegate the
  // click from their stable parent so dynamically inserted player links work.
  container.addEventListener("click", event => {
    const button = event.target.closest?.("[data-player]");
    if (!button || !container.contains(button)) return;
    const login = button.dataset.player;
    if (!login) return;
    showPage("players");
    loadPlayers().then(() => openPlayer(login));
  });
}

function bindChatWordSearch(root) {
  const input = $("#chat-word-search-input", root);
  const result = $("#chat-word-search-result", root);
  const suggestions = $("#chat-word-suggestions", root);
  const messageResults = $("#chat-word-messages", root);
  if (!input || !result || !suggestions || !messageResults) return;
  bindChatWordMessageLinks(messageResults);

  let searchTimer = null;
  let suggestionTimer = null;
  let searchSequence = 0;
  let suggestionSequence = 0;

  const renderSuggestions = rows => {
    if (!rows.length) {
      suggestions.innerHTML = "";
      return;
    }
    suggestions.innerHTML = rows.map(row => `
      <button type="button" class="chat-word-suggestion" role="option"
        data-chat-word-suggestion="${escapeHtml(row.word)}">
        <span>${escapeHtml(row.word)}</span>
        <small>${numberText(row.total_count)}</small>
      </button>
    `).join("");
  };

  const renderMessages = (rows, total) => {
    if (!rows.length) {
      messageResults.innerHTML = "";
      return;
    }
    messageResults.innerHTML = `
      <div class="chat-word-messages-head">Последние ${numberText(rows.length)} из ${numberText(total)} сообщений</div>
      <div class="chat-word-message-list">${rows.map(row => {
        const room = row.room === "mine" ? "Шахта" : "Город";
        const sender = row.display_name || row.sender_login;
        return `
          <article class="chat-word-message">
            <div class="chat-word-message-meta">
              <time>${escapeHtml(dateText(row.sent_at || row.received_at))}</time>
              <span class="chat-word-room">${room}</span>
              <button type="button" class="text-link" data-player="${escapeHtml(row.sender_login)}">${escapeHtml(sender)}</button>
            </div>
            <p class="chat-word-message-text">${escapeHtml(row.message_text)}</p>
          </article>`;
      }).join("")}</div>`;
  };

  const loadSuggestions = async () => {
    const value = input.value.trim();
    const requestSequence = ++suggestionSequence;
    if (!value || /\s/.test(value)) {
      suggestions.innerHTML = "";
      return;
    }
    try {
      const data = await api(`/api/modules/chat/words/suggest?q=${encodeURIComponent(value)}&limit=10`);
      if (requestSequence !== suggestionSequence) return;
      renderSuggestions(data.suggestions || []);
    } catch {
      if (requestSequence === suggestionSequence) suggestions.innerHTML = "";
    }
  };

  const search = async () => {
    const value = input.value.trim();
    const requestSequence = ++searchSequence;
    if (!value) {
      result.textContent = "Введите одно слово для поиска.";
      messageResults.innerHTML = "";
      return;
    }
    result.textContent = "Ищем в готовом индексе…";
    messageResults.innerHTML = "";
    try {
      const found = await api(`/api/modules/chat/words?word=${encodeURIComponent(value)}`);
      if (requestSequence !== searchSequence) return;
      if (!found.indexed_at) {
        result.textContent = "Индекс ещё не построен. Он появится после очередного цикла сбора.";
      } else if (found.excluded) {
        result.textContent = `«${found.word}» — служебное слово, оно исключено из индекса.`;
      } else if (!found.found) {
        result.textContent = `Слово «${found.word}» не найдено в сохранённых сообщениях (на момент индексации).`;
      } else {
        result.textContent = `«${found.word}»: ${numberText(found.total_count)} вхождений · город: ${numberText(found.city_count)} · шахта: ${numberText(found.mine_count)} · в ${numberText(found.message_count)} сообщениях.`;
        renderMessages(found.messages || [], found.message_count);
      }
    } catch (error) {
      if (requestSequence === searchSequence) {
        result.textContent = error.message || "Не удалось выполнить поиск.";
        messageResults.innerHTML = "";
      }
    }
  };

  input.addEventListener("input", () => {
    clearTimeout(suggestionTimer);
    clearTimeout(searchTimer);
    suggestionTimer = setTimeout(loadSuggestions, 180);
    searchTimer = setTimeout(search, 300);
  });
  input.addEventListener("keydown", event => {
    if (event.key === "Enter") {
      clearTimeout(searchTimer);
      search();
    }
  });
  suggestions.addEventListener("click", event => {
    const button = event.target.closest("[data-chat-word-suggestion]");
    if (!button) return;
    input.value = button.dataset.chatWordSuggestion || "";
    suggestions.innerHTML = "";
    clearTimeout(searchTimer);
    search();
  });
  root.querySelectorAll("[data-chat-word]").forEach(button => {
    button.addEventListener("click", () => {
      input.value = button.dataset.chatWord || "";
      suggestions.innerHTML = "";
      clearTimeout(searchTimer);
      search();
    });
  });
}

function renderActivityOverview(data) {
  const periods = data.periods || {};
  const lastDay = periods["24h"] || {};
  const lastMonth = periods["30d"] || {};
  const totals = (period, title, description) => {
    const values = period.totals || {};
    return `<section class="panel content-panel">
      <div class="panel-head"><div><h2>${title}</h2><p>${description}</p></div></div>
      <div class="mini-metrics activity-metrics">
        ${metric("Игроков замечено", numberText(values.active_players ?? 0))}
        ${metric("Активных интервалов", numberText(values.active_windows ?? 0), "уникальные интервалы по 30 минут")}
        ${metric("Публичных сообщений", numberText(values.public_interactions ?? 0))}
        ${metric("Обнаружений копающих", numberText(values.mine_presence_count ?? 0))}
        ${metric("Наблюдений модулей", numberText(values.observation_buckets ?? 0))}
        ${metric("Разделов-источников", numberText(values.source_count ?? 0))}
      </div>
    </section>`;
  };
  const ranking = (rows, emptyText) => table([
    { label: "Игрок", render: row => `<button class="text-link" data-player="${escapeHtml(row.login)}">${escapeHtml(row.display_name || row.login)}</button><small class="cell-sub">@${escapeHtml(row.login)}</small>` },
    { label: "Интервалы", render: row => numberText(row.active_windows) },
    { label: "Сообщения", render: row => numberText(row.public_interactions) },
    { label: "В шахте", render: row => numberText(row.mine_presence_count) },
    { label: "Разделов", render: row => numberText(row.source_count) },
    { label: "Последняя активность", render: row => dateText(row.last_seen_at) },
  ], rows || [], emptyText);
  return `
    <div class="activity-period-grid">
      ${totals(lastDay, "Последние 24 часа", "Сводка по временным интервалам за последние часы")}
      ${totals(lastMonth, "Последние 30 дней", "Сводка по календарным дням в выбранном часовом поясе")}
    </div>
    <p class="activity-overview-note">Рейтинг сортируется по числу уникальных 30-минутных интервалов, в которых игрок встречался в общих данных. Публичные сообщения и текущие копающие в шахте учитываются раздельно. Недельный рейтинг шахты, история этажей, карточки и обнаружения в аукционе не считаются подтверждением времени онлайн.</p>
    <div class="chat-charts-grid">
      <section class="panel content-panel chat-chart-panel">
        <div class="panel-head"><div><h2>Игроки по часам</h2><p>Уникальные игроки в каждом часовом интервале · последние 24 часа</p></div><span class="count-chip">24 часа</span></div>
        ${renderActivityChart(lastDay.timeline, "hour", "active_players", "Число замеченных игроков")}
      </section>
      <section class="panel content-panel chat-chart-panel">
        <div class="panel-head"><div><h2>Игроки по дням</h2><p>Уникальные игроки в каждом календарном дне · последние 30 дней</p></div><span class="count-chip">30 дней</span></div>
        ${renderActivityChart(lastMonth.timeline, "day", "active_players", "Число замеченных игроков")}
      </section>
    </div>
    <div class="chat-ranking-grid">
      <section class="panel content-panel">
        <div class="panel-head"><div><h2>Самые активные · 24 часа</h2><p>По числу уникальных получасовых интервалов</p></div></div>
        ${ranking(lastDay.top_players, "За последние 24 часа игроков пока не обнаружено.")}
      </section>
      <section class="panel content-panel">
        <div class="panel-head"><div><h2>Самые активные · 30 дней</h2><p>По числу уникальных получасовых интервалов</p></div></div>
        ${ranking(lastMonth.top_players, "За последние 30 дней игроков пока не обнаружено.")}
      </section>
    </div>
  `;
}

async function loadActivity() {
  const container = $("#activity-overview");
  const seq = ++state.seq.activity;
  container.innerHTML = `<div class="empty">Обновляем сводную активность…</div>`;
  const tz = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  try {
    const data = await api(`/api/activity?limit=15&tz=${encodeURIComponent(tz)}`);
    if (seq !== state.seq.activity) return;
    container.innerHTML = renderActivityOverview(data);
    container.querySelectorAll("[data-player]").forEach(button => {
      button.addEventListener("click", () => {
        const login = button.dataset.player;
        showPage("players");
        loadPlayers().then(() => openPlayer(login));
      });
    });
  } catch {
    if (seq !== state.seq.activity) return;
    container.innerHTML = empty("Не удалось загрузить активность", "Попробуйте обновить данные.");
  }
}


function guildRankingRow(row) {
  const levels = row.total_player_levels == null
    ? "—"
    : `${numberText(row.total_player_levels)}<small class="cell-sub">${numberText(row.players_with_level)} с известным уровнем</small>`;
  const averageLevel = row.average_player_level == null
    ? `—<small class="cell-sub">нет известных уровней</small>`
    : `${numberText(row.average_player_level)}<small class="cell-sub">${numberText(row.players_with_level)} из ${numberText(row.known_member_count)} с уровнем</small>`;
  const followers = row.followers_total == null
    ? `—<small class="cell-sub">${row.roster_complete === false ? "состав неполный" : "нет полного набора данных"}</small>`
    : numberText(row.followers_total);
  const arenaRating = row.arena_rating_total == null
    ? `—<small class="cell-sub">${numberText(row.players_with_arena_rating)} из ${numberText(row.known_member_count)} с рейтингом</small>`
    : `${numberText(row.arena_rating_total)}<small class="cell-sub">${numberText(row.players_with_arena_rating)} из ${numberText(row.known_member_count)} участников</small>`;
  const heroPower = row.hero_power_total == null
    ? `—<small class="cell-sub">профили ещё не собраны</small>`
    : `${numberText(row.hero_power_total)}<small class="cell-sub">${numberText(row.players_with_hero_power)} из ${numberText(row.known_member_count)} с данными</small>`;
  const tag = row.tag ? ` <span class="muted">[${escapeHtml(row.tag)}]</span>` : "";
  const listed = row.is_listed === false ? `<small class="cell-sub">Не в текущем каталоге</small>` : "";
  return `<tr>
    <td><button type="button" class="guild-detail-link" data-guild-detail-id="${escapeHtml(row.guild_id)}">
      <strong>${escapeHtml(row.name || row.guild_id)}</strong>${tag}<small>Открыть карточку ↗</small>
    </button>${listed}</td>
    <td>${numberText(row.guild_level)}</td>
    <td>${numberText(row.guild_xp)}</td>
    <td>${numberText(row.member_count)}</td>
    <td>${averageLevel}</td>
    <td>${heroPower}</td>
    <td>${followers}</td>
    <td>${arenaRating}</td>
    <td>${numberText(row.activity_windows_7d ?? row.activity_windows)}</td>
    <td>${numberText(row.activity_windows_24h)}</td>
    <td>${numberText(row.active_lots)}</td>
    <td>${numberText(row.mine_cells)}</td>
    <td>${numberText(row.chat_messages)}</td>
    <td>${levels}</td>
  </tr>`;
}

function sortGuildMembers(members, sortBy = "activity_windows_7d", direction = "desc") {
  const allowed = ["hero_power", "arena_rating", "activity_windows_7d", "activity_windows_24h"];
  const key = allowed.includes(sortBy) ? sortBy : "activity_windows_7d";
  const multiplier = direction === "asc" ? 1 : -1;
  const roleOrder = { leader: 0, lead: 1, officer: 2 };

  const compareMetric = (left, right, field, sign = -1) => {
    const a = left?.[field], b = right?.[field];
    const aMissing = a === null || a === undefined || !Number.isFinite(Number(a));
    const bMissing = b === null || b === undefined || !Number.isFinite(Number(b));
    if (aMissing !== bMissing) return aMissing ? 1 : -1;
    if (aMissing) return 0;
    return Number(a) === Number(b) ? 0 : (Number(a) - Number(b)) * sign;
  };

  const tieFields = key === "activity_windows_7d"
    ? ["activity_windows_24h"]
    : ["activity_windows_7d", "activity_windows_24h"];
  return [...(Array.isArray(members) ? members : [])].sort((left, right) => {
    const primary = compareMetric(left, right, key, multiplier);
    if (primary) return primary;
    for (const field of tieFields) {
      const tied = compareMetric(left, right, field, -1);
      if (tied) return tied;
    }
    const roleDiff = (roleOrder[left?.role] ?? 3) - (roleOrder[right?.role] ?? 3);
    if (roleDiff) return roleDiff;
    return String(left?.login || "").localeCompare(String(right?.login || ""), "ru");
  });
}

function renderGuildMembersTable(members) {
  const headers = [
    {
      label: "Участник",
      render: member => `<button type="button" class="text-link" data-player="${escapeHtml(member.login)}">${escapeHtml(member.display_name || member.login)}</button><small class="cell-sub">@${escapeHtml(member.login)}</small>`,
    },
    { label: "Сила героя", render: member => `<strong class="guild-member-power">${numberText(member.hero_power)}</strong>` },
    {
      label: "Рейтинг арены",
      render: member => member.arena_rating == null
        ? "—"
        : `${numberText(member.arena_rating)}<small class="cell-sub">после боя · ${escapeHtml(shortDate(member.arena_rating_at_ms))}</small>`,
    },
    { label: "Активность · 7 дней", render: member => `${numberText(member.activity_windows_7d ?? member.activity_windows)}<small class="cell-sub">уникальных интервалов</small>` },
    { label: "Активность · 24 часа", render: member => `${numberText(member.activity_windows_24h)}<small class="cell-sub">уникальных интервалов</small>` },
    { label: "Роль", render: member => escapeHtml(({ leader: "Глава", lead: "Заместитель", officer: "Офицер", trusted: "Доверенный", novice: "Новичок", member: "Участник" })[member.role] || member.role || "—") },
    { label: "Фолловеры Twitch", render: member => numberText(member.followers) },
    { label: "Вступил", render: member => dateText(member.joined_at_ms) },
    { label: "Последнее наблюдение", render: member => dateText(member.last_observed_at) },
  ];
  return table(headers, members, "В сохранённом публичном составе пока нет участников.");
}

function renderGuildSquadPlayers(rows, includeDetails = true) {
  if (!Array.isArray(rows) || !rows.length) return "—";
  const roleLabels = {
    warrior: "Воин", mage: "Маг", priest: "Жрец", rogue: "Разбойник",
    ranger: "Лучник", paladin: "Паладин", druid: "Друид", necromancer: "Некромант",
  };
  return '<div class="guild-squad-roster">' + rows.map(member => {
    const label = escapeHtml(member.display_name || member.login || "Неизвестный боец");
    const name = member.login
      ? '<button type="button" class="text-link" data-player="' + escapeHtml(member.login) + '">' + label + '</button>'
      : '<span>' + label + '</span>';
    const detail = includeDetails
      ? [roleLabels[member.role] || member.role, member.level != null ? "ур. " + numberText(member.level) : null]
          .filter(Boolean).join(" · ")
      : "";
    return '<span class="guild-squad-player">' + name +
      (detail ? '<small>' + escapeHtml(detail) + '</small>' : '') + '</span>';
  }).join("") + '</div>';
}

function renderGuildLatestSquads(squads, unavailableText) {
  return table([
    {
      label: "Последний бой",
      render: squad => '<strong>#' + numberText(squad.fight_id) + '</strong>' +
        '<small class="cell-sub">' + escapeHtml(dateText(squad.at_ms)) + '</small>',
    },
    {
      label: "Сторона / исход",
      render: squad => {
        const side = squad.side === "atk" ? "Атака" : squad.side === "def" ? "Защита" : "—";
        const result = squad.result == null
          ? "Исход неизвестен"
          : ({ 1: "Победа", 0: "Поражение", 2: "Ничья" })[Number(squad.result)] || "Исход неизвестен";
        return escapeHtml(side) + '<small class="cell-sub">' + escapeHtml(result) + '</small>';
      },
    },
    {
      label: "Участники гильдии",
      render: squad => renderGuildSquadPlayers(squad.guild_members, false),
    },
    {
      label: "Состав отряда",
      render: squad => {
        const members = Array.isArray(squad.members) ? squad.members : [];
        return '<strong>' + numberText(squad.participant_count ?? members.length) + ' бойца</strong>' +
          renderGuildSquadPlayers(members, true);
      },
    },
  ], squads, unavailableText);
}

function renderGuildDetail(data) {
  const guild = data.guild || {};
  const members = Array.isArray(data.members) ? data.members : [];
  const latestSquads = Array.isArray(data.latest_squads) ? data.latest_squads : [];
  const latestSquadsEmptyText = data.latest_squads == null
    ? (data.sources?.arena
      ? "Не удалось прочитать архив арены. Остальные данные карточки доступны."
      : "Архив арены выключен или не подключён.")
    : "В архиве пока нет сохранённых рейтинговых боёв участников.";
  const rosterStatus = guild.roster_complete === true
    ? "Состав подтверждён полным публичным снимком."
    : guild.roster_complete === false
      ? "Последний снимок состава неполный. Сумма фолловеров не рассчитывается."
      : "Полнота состава пока не подтверждена.";
  const followerNote = data.followers_total == null
    ? (data.sources?.twitch
      ? "Сумма неизвестна: проверка Twitch ещё не завершена для всех участников."
      : "Сумма недоступна: модуль Twitch выключен или не подключён.")
    : "Сумма рассчитана по полному составу и подтверждённым счётчикам Twitch.";
  const ratingNote = data.sources?.arena
    ? "Рейтинг арены — значение после последнего сохранённого рейтингового боя; он может отставать от текущего."
    : "Рейтинг арены недоступен: архив арены выключен или не подключён.";
  const heroPowerNote = guild.hero_power_total == null
    ? "Показатель силы пока не собран ни для одного участника."
    : `Сила суммируется по последним сохранённым профилям: ${numberText(guild.players_with_hero_power)} из ${numberText(members.length)} участников имеют данные.`;
  const memberRows = renderGuildMembersTable(sortGuildMembers(members));
  const squadsTable = renderGuildLatestSquads(latestSquads, latestSquadsEmptyText);
  const description = guild.description
    ? `<p class="guild-detail-description">${escapeHtml(guild.description)}</p>`
    : "";
  const visibility = guild.is_open == null ? "Неизвестно" : (guild.is_open ? "Открыта для вступления" : "По заявке");
  return `
    <div class="guild-detail-overview">
      <div class="mini-metrics">
        ${metric("Уровень", numberText(guild.level))}
        ${metric("Опыт гильдии", numberText(guild.xp))}
        ${metric("Участников по карточке", numberText(guild.member_count))}
        ${metric("Известно в снимке", numberText(data.known_member_count))}
        ${metric("Сумма фолловеров", numberText(data.followers_total))}
        ${metric("Сила героев Σ", numberText(guild.hero_power_total))}
      </div>
      <div class="guild-detail-meta">
        <span>${escapeHtml(visibility)}</span>
        <span>${escapeHtml(guild.is_listed ? "Есть в текущем каталоге" : "Не найдена в последнем каталоге")}</span>
        <span>Обновлена: ${escapeHtml(dateText(guild.last_detail_at || guild.last_seen_at))}</span>
      </div>
      ${description}
      <p class="guild-ranking-note">${escapeHtml(rosterStatus)} ${escapeHtml(followerNote)}</p>
      <p class="guild-ranking-note">${escapeHtml(ratingNote)}</p>
      <p class="guild-ranking-note">${escapeHtml(heroPowerNote)}</p>
      <div class="panel-head guild-detail-members-head guild-detail-squads-head">
        <div><h3>Последние отряды участников</h3><p>Последний публичный рейтинговый бой каждого участника; одинаковые составы сведены в одну строку</p></div>
        <span class="count-chip">${numberText(latestSquads.length)}</span>
      </div>
      <p class="guild-ranking-note">Показан полный состав стороны, включая союзников не из этой гильдии. В колонке слева указаны участники гильдии, чей последний бой соответствует этому отряду.</p>
      <div class="guild-detail-squads">${squadsTable}</div>
      <div class="panel-head guild-detail-members-head">
        <div><h3>Участники</h3><p>Можно сортировать по рейтингу арены, силе героя или активности</p></div>
        <span class="count-chip">${numberText(members.length)}</span>
      </div>
      <div class="guild-detail-members-controls">
        <label for="guild-member-sort">Сортировать участников по
          <select id="guild-member-sort" data-guild-member-sort>
            <option value="hero_power">Силе героя</option>
            <option value="activity_windows_7d" selected>Активности · 7 дней</option>
            <option value="activity_windows_24h">Активности · 24 часа</option>
            <option value="arena_rating">Рейтингу арены</option>
          </select>
        </label>
      </div>
      <div data-guild-members-table>${memberRows}</div>
    </div>`;
}

function renderGuildRanking(ranking) {
  const rows = Array.isArray(ranking?.items) ? ranking.items : [];
  const sources = ranking?.sources || {};
  const unavailable = [];
  if (!sources.auction) unavailable.push("аукцион");
  if (!sources.mine) unavailable.push("шахта и уровни персонажей");
  if (!sources.chat) unavailable.push("чат");
  if (!sources.twitch) unavailable.push("Twitch");
  if (!sources.arena) unavailable.push("арена и рейтинги участников");
  const sourceNote = unavailable.length
    ? `Нет данных: ${escapeHtml(unavailable.join(", "))} (соответствующие модули выключены или недоступны).`
    : "Все источники доступны.";
  const options = [
    ["guild_xp", "Опыт гильдии"],
    ["guild_level", "Уровень гильдии"],
    ["member_count", "Количество участников"],
    ["average_player_level", "Средний уровень участников"],
    ["hero_power_total", "Сумма силы героев участников"],
    ["followers_total", "Сумма фолловеров участников"],
    ["arena_rating_total", "Суммарный рейтинг участников арены"],
    ["activity_windows_7d", "Суммарная активность участников · 7 дней"],
    ["activity_windows_24h", "Суммарная активность участников · 24 часа"],
    ["active_lots", "Активные лоты аукциона"],
    ["mine_cells", "Участие в шахте · ячейки"],
    ["chat_messages", "Сообщения в чате"],
    ["total_player_levels", "Сумма уровней персонажей"],
  ];
  return `
    <section class="panel content-panel guild-ranking-panel" data-guild-ranking>
      <div class="panel-head">
        <div><h2>Гильдии</h2><p>Каталог и рейтинг в одной таблице · поиск, сортировка и карточки гильдий</p></div>
        <span class="count-chip">${numberText(rows.length)}</span>
      </div>
      <div class="guild-ranking-controls">
        <label class="guild-ranking-search-label" for="guild-ranking-search">Поиск гильдии
          <input id="guild-ranking-search" type="search" maxlength="120" placeholder="Название или тег гильдии" autocomplete="off">
        </label>
        <label for="guild-ranking-sort">Сортировать по
          <select id="guild-ranking-sort">
            ${options.map(([value, label]) => `<option value="${value}">${label}</option>`).join("")}
          </select>
        </label>
        <button type="button" class="guild-ranking-order" data-guild-ranking-order aria-label="Сортировка по убыванию">↓ По убыванию</button>
        <span class="guild-ranking-count" data-guild-ranking-count aria-live="polite">${numberText(Math.min(15, rows.length))} из ${numberText(rows.length)} гильдий</span>
      </div>
      <div class="table-wrap">
        <table class="data-table guild-ranking-table">
          <thead><tr>
            <th scope="col">Гильдия</th><th scope="col">Уровень</th><th scope="col">Опыт</th>
            <th scope="col">Участники</th><th scope="col">Средний уровень</th><th scope="col">Сила героев Σ</th><th scope="col">Фолловеры Σ</th><th scope="col">Рейтинг арены Σ</th>
            <th scope="col">Активность Σ · 7 дней</th><th scope="col">Активность Σ · 24 ч</th>
            <th scope="col">Активные лоты</th>
            <th scope="col">Ячейки шахты</th><th scope="col">Сообщения</th><th scope="col">Сумма уровней персонажей Σ</th>
          </tr></thead>
          <tbody data-guild-ranking-rows>
            ${rows.length ? rows.slice(0, 15).map(guildRankingRow).join("") : '<tr><td colspan="14">Пока нет гильдий. Данные появятся после первого успешного опроса каталога.</td></tr>'}
          </tbody>
        </table>
      </div>
      <p class="guild-ranking-note">В таблице показываются первые 15 гильдий после применения поиска и сортировки. Средний уровень — среднее арифметическое известных уровней участников; рядом указано число учтённых игроков, неизвестные уровни не считаются нулевыми. Сила героев — сумма последних сохранённых показателей силы; число игроков с загруженными профилями указано под значением, поэтому до завершения обхода гильдии сумма может быть частичной. Активность — сумма уникальных 30-минутных интервалов участников за скользящие 7 дней и 24 часа. Рейтинг арены — сумма последних известных рейтингов после боя; под ней указано число участников, вошедших в расчёт. При неполном архиве или составе это сумма по известным участникам, а не по всей гильдии. Число участников берётся из публичной карточки; при отсутствии значения используется известный активный состав. Фолловеры суммируются только по полному составу, если проверены все каналы.</p>
      <p class="guild-ranking-note" data-guild-ranking-sources>${sourceNote} Значение «—» означает, что источник или данные недоступны; ноль означает подтверждённое отсутствие записей.</p>
      <dialog class="guild-detail-dialog" data-guild-dialog aria-labelledby="guild-detail-title">
        <div class="guild-detail-dialog-head">
          <div><span class="eyebrow">ПУБЛИЧНАЯ КАРТОЧКА</span><h2 id="guild-detail-title" data-guild-detail-title>Карточка гильдии</h2></div>
          <button type="button" class="guild-detail-close" data-guild-dialog-close aria-label="Закрыть карточку">×</button>
        </div>
        <div class="guild-detail-dialog-content" data-guild-detail-content>${empty("Выберите гильдию в таблице.")}</div>
      </dialog>
    </section>`;
}

function bindGuildRanking(root, ranking) {
  const section = root.querySelector("[data-guild-ranking]");
  if (!section) return;
  const rows = Array.isArray(ranking?.items) ? ranking.items : [];
  const select = section.querySelector("#guild-ranking-sort");
  const search = section.querySelector("#guild-ranking-search");
  const orderButton = section.querySelector("[data-guild-ranking-order]");
  const tbody = section.querySelector("[data-guild-ranking-rows]");
  const count = section.querySelector("[data-guild-ranking-count]");
  if (!select || !orderButton || !tbody) return;
  let descending = true;

  const render = () => {
    const query = String(search?.value || "").trim().toLocaleLowerCase("ru-RU");
    const filtered = rows.filter(row => `${row.name || ""} ${row.tag || ""}`
      .toLocaleLowerCase("ru-RU").includes(query));
    const sorted = filtered.sort((left, right) => {
      const a = left[select.value], b = right[select.value];
      const aMissing = a === null || a === undefined || !Number.isFinite(Number(a));
      const bMissing = b === null || b === undefined || !Number.isFinite(Number(b));
      if (aMissing !== bMissing) return aMissing ? 1 : -1;
      if (!aMissing && Number(a) !== Number(b)) {
        return (Number(a) - Number(b)) * (descending ? -1 : 1);
      }
      return String(left.name || left.guild_id).localeCompare(
        String(right.name || right.guild_id), "ru",
      );
    });
    const visible = sorted.slice(0, 15);
    tbody.innerHTML = visible.length
      ? visible.map(guildRankingRow).join("")
      : '<tr><td colspan="11">По вашему запросу гильдии не найдены.</td></tr>';
    orderButton.textContent = descending ? "↓ По убыванию" : "↑ По возрастанию";
    orderButton.setAttribute("aria-label",
      descending ? "Сортировка по убыванию" : "Сортировка по возрастанию");
    if (count) count.textContent = `Показано ${numberText(visible.length)} из ${numberText(sorted.length)} гильдий`;
  };

  select.addEventListener("change", render);
  search?.addEventListener("input", render);
  orderButton.addEventListener("click", () => {
    descending = !descending;
    render();
  });

  const dialog = section.querySelector("[data-guild-dialog]");
  const dialogTitle = section.querySelector("[data-guild-detail-title]");
  const dialogContent = section.querySelector("[data-guild-detail-content]");
  let detailSequence = 0;
  let currentGuildMembers = [];
  const closeDialog = () => {
    if (typeof dialog?.close === "function" && dialog.open) dialog.close();
    else dialog?.removeAttribute("open");
  };
  dialogContent?.addEventListener("click", event => {
    const button = event.target.closest?.("[data-player]");
    if (!button) return;
    const login = button.dataset.player;
    closeDialog();
    showPage("players");
    loadPlayers().then(() => openPlayer(login));
  });
  dialogContent?.addEventListener("change", event => {
    const select = event.target.closest?.("[data-guild-member-sort]");
    if (!select) return;
    const tableRoot = dialogContent.querySelector("[data-guild-members-table]");
    if (tableRoot) {
      tableRoot.innerHTML = renderGuildMembersTable(
        sortGuildMembers(currentGuildMembers, select.value),
      );
    }
  });
  const openGuild = async guildId => {
    if (!dialog || !dialogContent || !dialogTitle) return;
    const sequence = ++detailSequence;
    dialogTitle.textContent = "Загрузка карточки гильдии…";
    dialogContent.innerHTML = empty("Загружаем карточку и состав…");
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.setAttribute("open", "");
    try {
      const data = await api(`/api/modules/guilds/${encodeURIComponent(guildId)}`);
      if (sequence !== detailSequence) return;
      dialogTitle.textContent = data.guild?.name || `Гильдия ${guildId}`;
      currentGuildMembers = Array.isArray(data.members) ? data.members : [];
      dialogContent.innerHTML = renderGuildDetail(data);
    } catch {
      if (sequence !== detailSequence) return;
      dialogTitle.textContent = "Карточка гильдии";
      dialogContent.innerHTML = empty("Не удалось загрузить карточку", "Попробуйте открыть её ещё раз.");
    }
  };

  tbody.addEventListener?.("click", event => {
    const button = event.target.closest?.("[data-guild-detail-id]");
    if (button) openGuild(button.dataset.guildDetailId);
  });
  section.querySelector("[data-guild-dialog-close]")?.addEventListener("click", closeDialog);
  dialog?.addEventListener("click", event => {
    if (event.target === dialog) closeDialog();
  });
  render();
}

function renderGuilds(data) {
  const counts = data.counts || {};
  const guilds = Array.isArray(data.ranking?.items) ? data.ranking.items : [];
  const events = Array.isArray(data.member_events) ? data.member_events : [];
  const board = data.war_board;
  const contractRows = board?.contracts || [];
  const contracts = table([
    { label: "Контракт", render: r => `<strong>${escapeHtml(r.title || r.kind)}</strong>${r.name ? `<br><span class="muted">${escapeHtml(r.name)}</span>` : ""}` },
    { label: "Тип", render: r => escapeHtml(({ hunt: "Охота", caravan: "Караван", fort: "Форт", rival: "Соперник" })[r.kind] || r.kind) },
    { label: "Место", render: r => escapeHtml(r.place || "—") },
    { label: "Соперник", render: r => escapeHtml(r.enemy === "guild" ? "Гильдия" : r.enemy === "npc" ? "Отряд NPC" : (r.enemy || "—")) },
    { label: "Время боя", render: r => dateText(r.battle_at_ms) },
    { label: "Взяли гильдий", render: r => numberText(r.taken) },
    { label: "Награда за победу", render: r => `Опыт: ${numberText(r.win_xp)} · бронза: ${numberText(r.win_coins)} · опыт гильдии: ${numberText(r.win_gxp)}` },
    { label: "Награда за поражение", render: r => `Опыт: ${numberText(r.lose_xp)} · бронза: ${numberText(r.lose_coins)}` },
  ], contractRows, "Общая доска контрактов пока недоступна.");
  const eventLabels = {
    first_seen: "Впервые замечен в составе",
    role_changed: "Изменилась роль",
    reappeared: "Повторно появился в составе",
    missing_from_roster: "Не найден в полном составе",
  };
  const memberEvents = table([
    { label: "Игрок", render: r => `<button class="text-link" data-player="${escapeHtml(r.login)}">${escapeHtml(r.login)}</button>` },
    { label: "Гильдия", render: r => escapeHtml(guilds.find(g => g.guild_id === r.guild_id)?.name || r.guild_id) },
    { label: "Событие", render: r => escapeHtml(eventLabels[r.event_type] || r.event_type) },
    { label: "Роль", render: r => escapeHtml([r.old_role, r.new_role].filter(Boolean).join(" → ") || "—") },
    { label: "Наблюдалось", render: r => dateText(r.observed_at) },
  ], events, "История состава появится после следующих снимков.");
  const boardHead = board ? `
    <div class="mini-metrics">
      ${metric("Ближайшее сражение", dateText(board.battle_at_ms))}
      ${metric("Запись до", dateText(board.close_at_ms))}
      ${metric("Статус доски", board.closed ? "Закрыта" : "Открыта")}
      ${metric("Минимум участников", numberText(board.rules?.min))}
      ${metric("Минимальный уровень", numberText(board.rules?.minLevel))}
      ${metric("Время в гильдии", board.rules?.joinHours == null ? "—" : `${numberText(board.rules.joinHours)} ч`)}
    </div>` : empty("Доска контрактов пока не получена.");
  return `
    <section class="panel content-panel">
      <div class="mini-metrics">
        ${metric("Гильдий", numberText(counts.guilds ?? 0))}
        ${metric("В каталоге", numberText(counts.listed_guilds ?? 0))}
        ${metric("Активных членств", numberText(counts.active_memberships ?? 0))}
        ${metric("Известных участников", numberText(counts.known_members ?? 0))}
        ${metric("Изменений состава", numberText(counts.member_events ?? 0))}
        ${metric("Контрактов", numberText(counts.contracts ?? 0))}
      </div>
    </section>
    ${renderGuildRanking(data.ranking)}
    <section class="panel content-panel">
      <div class="panel-head"><div><h2>Доска контрактов</h2><p>Общие условия заданий наёмников</p></div></div>
      ${boardHead}
      ${contracts}
    </section>
    <section class="panel content-panel">
      <div class="panel-head"><div><h2>История состава</h2><p>События выводятся из последовательных полных снимков</p></div></div>
      ${memberEvents}
    </section>
    <section class="panel content-panel">
      <p class="muted">Сборы и бои citymon не поступают через разрешённый GET/SSE интерфейс игры. Отсутствие участника считается только выводом по полному снимку состава, а не подтверждённым выходом.</p>
    </section>`;
}

function renderTwitch(data) {
  if (data.configured === false) {
    return `<section class="panel content-panel">${empty("Twitch пока не подключён", "Администратору нужно задать TWITCH_CLIENT_ID и TWITCH_CLIENT_SECRET в настройках сервера.")}</section>`;
  }
  const counts = data.counts || {};
  const live = withCompetitionRank(Array.isArray(data.live) ? data.live : [], "viewer_count");
  const top = withCompetitionRank(Array.isArray(data.top) ? data.top : [], "followers");
  const streamer = r => `<button class="text-link" data-player="${escapeHtml(r.login)}">${escapeHtml(r.display_name || r.login)}</button> <span class="muted">${twitchLink(r.login, "↗")}</span>`;
  const liveNotice = data.live_stale
    ? `<div class="notice">Данные об эфирах устарели (последнее обновление: ${escapeHtml(dateText(data.live_updated_at))}). Список «в эфире» скрыт до следующей успешной проверки.</div>`
    : !data.live_updated_at
      ? `<div class="notice">Эфиры ещё не проверялись: данные появятся после первого цикла сбора.</div>` : "";
  const liveTable = table([
    { label: "#", render: r => numberText(r.rank) },
    { label: "Стример", render: streamer },
    { label: "Зрители", render: r => `<strong>${numberText(r.viewer_count)}</strong>` },
    { label: "Категория", render: r => escapeHtml(r.game_name || "—") },
    { label: "Название", render: r => `<span class="twitch-title">${escapeHtml(r.title || "—")}</span>` },
    { label: "В эфире", render: r => escapeHtml(twitchDuration(r.started_at)) },
    { label: "Фолловеры", render: r => numberText(r.followers) },
  ], live, data.live_stale || !data.live_updated_at ? "Нет актуальных данных об эфирах." : "Сейчас никто из игроков не стримит.");
  const topTable = table([
    { label: "#", render: r => numberText(r.rank) },
    { label: "Стример", render: streamer },
    { label: "Фолловеры", render: r => `<strong>${numberText(r.followers)}</strong>` },
    { label: "Тип канала", render: r => escapeHtml(TWITCH_BROADCASTER_LABELS[r.broadcaster_type] || TWITCH_BROADCASTER_LABELS[""]) },
    { label: "Статус", render: r => r.live_viewers == null ? "—" : twitchLiveBadge(r.live_viewers) },
  ], top, "Пока нет игроков с фолловерами на Twitch. Данные появятся после проверки ников.");
  return `
    <section class="panel content-panel">
      <div class="mini-metrics">
        ${metric("Каналов найдено", numberText(counts.found ?? 0), "ник в игре совпал с ником на Twitch")}
        ${metric("С фолловерами", numberText(counts.with_followers ?? 0))}
        ${metric("Сейчас в эфире", numberText(counts.live ?? 0))}
        ${metric("Ников проверено", numberText((counts.tracked ?? 0) - (counts.pending ?? 0)), `из ${numberText(counts.tracked ?? 0)}`)}
      </div>
    </section>
    <section class="panel content-panel">
      <div class="panel-head"><div><h2>Сейчас в эфире</h2><p>Игроки, которые стримят прямо сейчас, по числу зрителей</p></div><span class="count-chip">${numberText(live.length)}</span></div>
      ${liveNotice}
      ${liveTable}
    </section>
    <section class="panel content-panel">
      <div class="panel-head"><div><h2>Топ стримеров по фолловерам</h2><p>Игроки, чей ник в игре совпадает с каналом на Twitch</p></div><span class="count-chip">${numberText(top.length)}</span></div>
      ${topTable}
      <p class="muted">Фолловеры обновляются по расписанию, поэтому могут отставать от Twitch. Совпадение определяется по нику, а не по подтверждённой привязке аккаунта.</p>
    </section>`;
}

function arenaPercent(value) {
  return value == null ? "—" : numberText(value) + "%";
}
function arenaRole(value) {
  return ROLE_LABELS[value] || value || "—";
}
function arenaPlayerButton(login, displayName = null) {
  if (!login) return escapeHtml(displayName || "Неизвестный боец");
  return '<button type="button" class="text-link" data-player="' + escapeHtml(login) + '">' + escapeHtml(displayName || login) + '</button>';
}
function arenaFighterList(rows) {
  return (Array.isArray(rows) ? rows : []).map(row => {
    const detail = [arenaRole(row.role), row.level != null ? "ур. " + numberText(row.level) : null,
      row.damage_dealt != null ? "урон " + numberText(row.damage_dealt) : null,
      Number(row.healing_done) > 0 ? "лечение " + numberText(row.healing_done) : null,
      Number(row.kills) > 0 ? "убийства " + numberText(row.kills) : null].filter(Boolean).join(" · ");
    return '<div class="arena-fighter-line">' + arenaPlayerButton(row.login, row.display_name) +
      ' <span class="muted">' + escapeHtml(detail) + '</span></div>';
  }).join("");
}
function renderArena(data) {
  return window.arenaUI.render(data);
}
function renderArenaProfile(section) {
  return window.arenaUI.renderProfile(section);
}

function renderGenericModule(moduleId, data) {
  if (moduleId === "arena") return renderArena(data);
  if (moduleId === "crafts") return `<section class="panel content-panel">${empty("Статистика ремёсел появится позже", "Здесь появятся общие сведения о создании предметов и мастерах.")}</section>`;
  return `<section class="panel content-panel">${empty("Данные появятся позже.")}</section>`;
}

function renderModuleContent(moduleId, data) {
  if (moduleId === "auction") return renderAuction(data);
  if (moduleId === "city") return renderCity(data);
  if (moduleId === "mine") return renderMine(data);
  if (moduleId === "quest") return renderQuest(data);
  if (moduleId === "chat") return renderChat(data);
  if (moduleId === "guilds") return renderGuilds(data);
  if (moduleId === "twitch") return renderTwitch(data);
  if (moduleId === "arena") return renderArena(data);
  return renderGenericModule(moduleId, data);
}

async function openModule(moduleId) {
  state.selectedModule = moduleId;
  showPage("module");
  const module = state.modules.find(x => x.id === moduleId);
  $("#module-title").textContent = MODULE_LABELS[moduleId] || module?.name || moduleId;
  $("#module-description").textContent = module?.description || "Статистика игрового раздела.";
  await loadModuleData(moduleId);
}

async function loadModuleData(moduleId) {
  const summaryBox = $("#module-summary");
  const contentBox = $("#module-content");
  const seq = ++state.seq.module;
  summaryBox.innerHTML = "";
  contentBox.innerHTML = `<div class="empty">Обновляем данные…</div>`;
  try {
    const [view, data] = await Promise.all([
      api(`/api/modules/${encodeURIComponent(moduleId)}/view`),
      api(`/api/modules/${encodeURIComponent(moduleId)}/normalized?limit=100${moduleId === "chat" || moduleId === "mine" ? `&tz=${encodeURIComponent(Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC")}` : ""}`),
    ]);
    if (seq !== state.seq.module) return;
    const summary = view.summary || {};
    summaryBox.innerHTML = "";
    let html = friendlyModuleStatus(summary);
    html += renderModuleContent(moduleId, data);
    contentBox.innerHTML = html;
    if (moduleId === "arena") {
      window.arenaUI.mount(contentBox, login => {
        showPage("players");
        loadPlayers().then(() => openPlayer(login));
      });
    }
    if (moduleId === "auction") window.auctionItemStats.bind(contentBox);
    if (moduleId === "chat") bindChatWordSearch(contentBox);
    if (moduleId === "guilds") bindGuildRanking(contentBox, data.ranking || {});
    if (moduleId === "mine") {
      contentBox.querySelectorAll("[data-mine-expand]").forEach(button => {
        button.addEventListener("click", () => {
          button.closest(".mine-table-block")
            ?.querySelectorAll("[data-mine-extra][hidden]")
            .forEach(row => { row.hidden = false; });
          button.remove();
        });
      });
    }
    if (moduleId !== "arena") {
      contentBox.querySelectorAll("[data-player]").forEach(button => {
        button.addEventListener("click", () => {
          const login = button.dataset.player;
          showPage("players");
          loadPlayers().then(() => openPlayer(login));
        });
      });
    }
  } catch (error) {
    if (seq !== state.seq.module) return;
    contentBox.innerHTML = empty("Не удалось загрузить раздел", "Попробуйте обновить страницу.");
  }
}

function bindControls() {
  $("#refresh").addEventListener("click", async () => {
    await Promise.all([loadStatus(), loadModules(), loadPlayers()]);
    if (state.selectedLogin) await openPlayer(state.selectedLogin);
    if (state.selectedModule) await loadModuleData(state.selectedModule);
    if (state.currentPage === "activity") await loadActivity();
    if (state.currentPage === "items") await loadGuildItems(true);
    if (state.currentPage === "heroes") await loadGuildHeroes(true);
  });
  $("#module-reload").addEventListener("click", () => state.selectedModule && loadModuleData(state.selectedModule));
  $("#activity-reload").addEventListener("click", () => loadActivity());
  $("#guild-items-reload").addEventListener("click", () => loadGuildItems(true));
  $("#guild-heroes-reload").addEventListener("click", () => loadGuildHeroes(true));
  $("#players-more").addEventListener("click", () => loadPlayers(false));
  $("#player-search").addEventListener("input", event => {
    state.search = event.target.value;
    clearTimeout(state.playerTimer);
    state.playerTimer = setTimeout(() => loadPlayers(true), 220);
  });
}

async function init() {
  bindNavigation();
  bindControls();
  await loadStatus();
  await loadModules();
  await loadPlayers();
}
init();
