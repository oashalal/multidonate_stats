(function (root) {
  "use strict";

  const STAT_FIELDS = [
    { key: "hp", label: "Здоровье" },
    { key: "atk", label: "Атака" },
    { key: "mag", label: "Магия" },
    { key: "def", label: "Защита" }
  ];
  const ROLE_LABELS = {
    legionary: "Легионер", archer: "Лучник", mage: "Маг", priest: "Жрец",
    necromancer: "Некромант", paladin: "Паладин", rogue: "Разбойник",
    recruit: "Новобранец"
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

  function valueFor(hero, key) {
    if (key.indexOf("stats.") === 0) {
      return hero.stats && hero.stats[key.slice(6)];
    }
    return hero[key];
  }

  function compare(left, right, key) {
    const a = valueFor(left, key);
    const b = valueFor(right, key);
    const missingA = a === null || a === undefined || a === "";
    const missingB = b === null || b === undefined || b === "";
    if (missingA !== missingB) return missingA ? 1 : -1;
    if (missingA && missingB) return 0;
    if (typeof a === "number" && typeof b === "number") return a - b;
    return String(a).localeCompare(String(b), "ru", {
      numeric: true, sensitivity: "base"
    });
  }

  function sortHeroes(heroes, sortKey, direction) {
    const multiplier = direction === "desc" ? -1 : 1;
    return (Array.isArray(heroes) ? heroes : []).slice().sort(function (left, right) {
      const primary = compare(left, right, sortKey);
      if (primary) {
        const leftValue = valueFor(left, sortKey);
        const rightValue = valueFor(right, sortKey);
        const oneMissing = leftValue == null || leftValue === "" ||
          rightValue == null || rightValue === "";
        return oneMissing ? primary : primary * multiplier;
      }
      return compare(left, right, "display_name") || compare(left, right, "login");
    });
  }

  function sortButton(label, key, currentKey, direction) {
    const active = key === currentKey;
    const arrow = active ? (direction === "asc" ? " ↑" : " ↓") : "";
    const aria = active ? (direction === "asc" ? "ascending" : "descending") : "none";
    return '<th scope="col" aria-sort="' + aria + '"><button type="button" class="guild-heroes-sort' +
      (active ? " active" : "") + '" data-heroes-sort="' + escapeHtml(key) + '">' +
      escapeHtml(label + arrow) + "</button></th>";
  }

  function render(data, options) {
    const opts = options || {};
    const heroes = Array.isArray(data && data.heroes) ? data.heroes : [];
    const sortKey = String(opts.sort || "power");
    const direction = opts.direction === "asc" ? "asc" : "desc";
    const sorted = sortHeroes(heroes, sortKey, direction);
    const counts = data && data.counts ? data.counts : {};
    const updatedAt = data && data.updated_at ? new Date(data.updated_at) : null;
    const updated = updatedAt && Number.isFinite(updatedAt.getTime())
      ? updatedAt.toLocaleString("ru-RU") : "ещё не обновлялось";

    const headers = [
      '<th scope="col" class="guild-heroes-index">№</th>',
      sortButton("Игрок", "display_name", sortKey, direction),
      sortButton("Гильдия", "guild_name", sortKey, direction),
      sortButton("Класс", "role_name", sortKey, direction),
      sortButton("Уровень", "level", sortKey, direction),
      sortButton("Сила", "power", sortKey, direction)
    ].concat(STAT_FIELDS.map(function (stat) {
      return sortButton(stat.label, "stats." + stat.key, sortKey, direction);
    })).join("");

    const body = sorted.length ? sorted.map(function (hero, index) {
      const login = String(hero.login || "");
      const displayName = hero.display_name || login || "Игрок";
      const role = hero.role_name || ROLE_LABELS[hero.role] || hero.role || "—";
      const stats = hero.stats && typeof hero.stats === "object" ? hero.stats : {};
      const statCells = STAT_FIELDS.map(function (stat) {
        return '<td class="guild-heroes-stat">' +
          escapeHtml(numberText(typeof stats[stat.key] === "number" ? stats[stat.key] : null)) +
          "</td>";
      }).join("");
      return "<tr>" +
        '<td class="guild-heroes-index">' + String(index + 1) + "</td>" +
        '<td class="guild-heroes-player"><button type="button" class="text-link" data-heroes-player="' +
          escapeHtml(login) + '">' + escapeHtml(displayName) + "</button>" +
          '<small>@' + escapeHtml(login) + "</small></td>" +
        "<td>" + escapeHtml(hero.guild_name || "—") + "</td>" +
        "<td>" + escapeHtml(role) + "</td>" +
        '<td class="guild-heroes-stat">' + escapeHtml(numberText(hero.level)) + "</td>" +
        '<td class="guild-heroes-power">' + escapeHtml(numberText(hero.power)) + "</td>" +
        statCells + "</tr>";
    }).join("") : '<tr><td colspan="10">Сохранённых профилей героев пока нет.</td></tr>';

    return '<div class="guild-heroes-summary">' +
      '<span>Героев: <strong>' + escapeHtml(numberText(counts.heroes == null ? heroes.length : counts.heroes)) + "</strong></span>" +
      '<span>Игроков: <strong>' + escapeHtml(numberText(counts.players == null ? heroes.length : counts.players)) + "</strong></span>" +
      '<span>Гильдий: <strong>' + escapeHtml(numberText(counts.guilds == null ? "—" : counts.guilds)) + "</strong></span>" +
      "<small>Последнее обновление: " + escapeHtml(updated) + "</small></div>" +
      '<div class="guild-heroes-table-wrap"><table class="data-table guild-heroes-table" aria-label="Текущие параметры героев участников гильдий">' +
      "<thead><tr>" + headers + "</tr></thead><tbody>" + body + "</tbody></table></div>" +
      '<p class="guild-heroes-note">Сортировка выполняется по нажатию на заголовок каждого столбца. В таблице показаны сохранённые актуальные данные; отсутствующие характеристики обозначены тире.</p>';
  }

  const api = { render: render, sortHeroes: sortHeroes, statFields: STAT_FIELDS };
  root.guildHeroesUI = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : globalThis);
