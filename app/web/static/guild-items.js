(function (root) {
  "use strict";
  const STAT_KEYS = ["atk", "mag", "def", "hp", "crit", "critDmg", "luck", "resist", "dodge", "healPow"];
  const STAT_LABELS = {
    atk: "Атака", mag: "Магия", def: "Защита", hp: "Здоровье",
    crit: "Критический шанс", critDmg: "Критический урон", luck: "Удача",
    resist: "Сопротивление", dodge: "Уклонение", healPow: "Сила лечения"
  };
  const SLOT_LABELS = {
    weapon: "Оружие", shield: "Вторая рука", armor: "Броня",
    helmet: "Голова", trinket: "Аксессуар"
  };
  const RARITY_LABELS = {
    common: "Обычный", uncommon: "Необычный", rare: "Редкий",
    epic: "Эпический", legendary: "Легендарный", mythic: "Мифический",
    unknown: "Неизвестно"
  };
  const RARITY_ORDER = {
    common: 0, uncommon: 1, rare: 2, epic: 3, legendary: 4, mythic: 5, unknown: -1
  };
  function escapeHtml(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, function (char) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[char];
    });
  }
  function numberText(value) {
    if (value === null || value === undefined || value === "") return "—";
    const number = Number(value);
    return Number.isFinite(number)
      ? new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 }).format(number)
      : "—";
  }
  function valueFor(item, key) {
    if (key.startsWith("stats.")) return item.stats && item.stats[key.slice(6)];
    if (key === "rarity") return RARITY_ORDER[item.rarity] ?? -1;
    return item[key];
  }
  function compare(left, right, key) {
    const a = valueFor(left, key), b = valueFor(right, key);
    if (typeof a === "number" && typeof b === "number") return a - b;
    return String(a ?? "").localeCompare(String(b ?? ""), "ru", {
      numeric: true, sensitivity: "base"
    });
  }
  function sortItems(items, sortKey, direction) {
    const multiplier = direction === "desc" ? -1 : 1;
    return [...items].sort(function (left, right) {
      const primary = compare(left, right, sortKey);
      if (primary) return primary * multiplier;
      const secondary = compare(left, right, "name");
      if (secondary) return secondary;
      return compare(left, right, "enhancement") || 0;
    });
  }
  function sortButton(label, key, currentKey, direction) {
    const active = key === currentKey;
    const arrow = active ? (direction === "asc" ? " ↑" : " ↓") : "";
    const aria = active ? (direction === "asc" ? "ascending" : "descending") : "none";
    return '<th aria-sort="' + aria + '"><button type="button" class="guild-items-sort' +
      (active ? " active" : "") + '" data-items-sort="' + escapeHtml(key) + '">' +
      escapeHtml(label + arrow) + "</button></th>";
  }
  function renderOwners(owners) {
    if (!Array.isArray(owners) || !owners.length) return "—";
    const names = owners.map(function (owner) {
      const display = owner.display_name || owner.login || "Игрок";
      return '<li><button type="button" class="text-link" data-player="' +
        escapeHtml(owner.login) + '">' + escapeHtml(display) + "</button>" +
        (owner.guild ? '<small>' + escapeHtml(owner.guild) + "</small>" : "") +
        (Number(owner.quantity) > 1 ? '<small>×' + numberText(owner.quantity) + "</small>" : "") +
        "</li>";
    }).join("");
    return '<details class="guild-items-owners"><summary>' +
      numberText(owners.length) + " игроков</summary><ul>" + names + "</ul></details>";
  }
  function render(data, options) {
    const opts = options || {};
    const items = Array.isArray(data && data.items) ? data.items : [];
    const rarity = String(opts.rarity || "");
    const sortKey = String(opts.sort || "name");
    const direction = opts.direction === "desc" ? "desc" : "asc";
    const filtered = items.filter(function (item) {
      return !rarity || String(item.rarity || "unknown") === rarity;
    });
    const sorted = sortItems(filtered, sortKey, direction);
    const rarities = Array.isArray(data && data.rarities) ? data.rarities : [];
    const optionsHtml = ['<option value="">Все редкости</option>'].concat(
      rarities.map(function (entry) {
        const value = String(entry.value || "unknown");
        const selected = value === rarity ? " selected" : "";
        return '<option value="' + escapeHtml(value) + '"' + selected + ">" +
          escapeHtml(RARITY_LABELS[value] || value) + " (" + numberText(entry.count) + ")</option>";
      })
    ).join("");
    const counts = data && data.counts ? data.counts : {};
    const updated = data && data.updated_at
      ? new Date(data.updated_at).toLocaleString("ru-RU") : "ещё не обновлялось";
    const statsHeaders = STAT_KEYS.map(function (key) {
      return sortButton(STAT_LABELS[key], "stats." + key, sortKey, direction);
    }).join("");
    const headers = [
      sortButton("Предмет", "name", sortKey, direction),
      sortButton("Слот", "slot", sortKey, direction),
      sortButton("Количество", "quantity", sortKey, direction),
      sortButton("Заточка", "enhancement", sortKey, direction),
      sortButton("Редкость", "rarity", sortKey, direction)
    ].join("") + statsHeaders + sortButton("Игроки", "player_count", sortKey, direction);
    const body = sorted.length ? sorted.map(function (item) {
      const stats = item.stats && typeof item.stats === "object" ? item.stats : {};
      const statsCells = STAT_KEYS.map(function (key) {
        return "<td>" + escapeHtml(typeof stats[key] === "number" ? numberText(stats[key]) : "—") + "</td>";
      }).join("");
      const rarityValue = String(item.rarity || "unknown");
      const rarityLabel = RARITY_LABELS[rarityValue] || rarityValue;
      const rarityClass = /^[a-z0-9_-]+$/i.test(rarityValue) ? rarityValue : "unknown";
      return "<tr>" +
        '<td><strong>' + escapeHtml(item.name || "Без названия") + "</strong>" +
          (item.item_id ? '<small class="cell-sub">' + escapeHtml(item.item_id) + "</small>" : "") + "</td>" +
        "<td>" + escapeHtml(SLOT_LABELS[item.slot] || item.slot || "—") + "</td>" +
        '<td><strong class="guild-items-quantity">' + numberText(item.quantity) + "</strong></td>" +
        "<td>" + (item.enhancement == null ? "—" : "+" + numberText(item.enhancement)) + "</td>" +
        '<td><span class="hero-rarity hero-rarity-' + escapeHtml(rarityClass) + '">' +
          escapeHtml(rarityLabel) + "</span></td>" + statsCells + "<td>" + renderOwners(item.owners) + "</td></tr>";
    }).join("") : '<tr><td colspan="' + (6 + STAT_KEYS.length) +
      '">Нет предметов для выбранной редкости.</td></tr>';
    return '<div class="guild-items-toolbar">' +
      '<label>Редкость<select data-items-rarity>' + optionsHtml + "</select></label>" +
      '<div class="guild-items-count">Показано ' + numberText(sorted.length) +
      " из " + numberText(items.length) + " вариантов</div></div>" +
      '<div class="guild-items-summary"><span><strong>' + numberText(counts.instances || 0) +
      '</strong> предметов</span><span><strong>' + numberText(counts.variants || 0) +
      '</strong> вариантов</span><span><strong>' + numberText(counts.players || 0) +
      '</strong> игроков</span><small>Обновлено: ' + escapeHtml(updated) + "</small></div>" +
      '<div class="table-wrap guild-items-table-wrap"><table class="data-table guild-items-table">' +
      "<thead><tr>" + headers + "</tr></thead><tbody>" + body + "</tbody></table></div>" +
      '<p class="guild-items-note">Одинаковые предметы объединены. Предметы с разной заточкой, редкостью или набором характеристик считаются отдельными вариантами. Количество — число экземпляров в текущих сохранённых профилях игроков.</p>';
  }
  const api = { render, sortItems, statKeys: STAT_KEYS };
  root.guildItemsUI = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : globalThis);
