(function (root) {
  "use strict";

  const STAT_LABELS = {
    hp: "Здоровье", atk: "Атака", mag: "Магия", def: "Защита",
    crit: "Критический шанс", critDmg: "Критический урон", luck: "Удача",
    resist: "Сопротивление", dodge: "Уклонение", healPow: "Сила лечения"
  };
  const SLOT_LABELS = {
    weapon: "Оружие", shield: "Щит", armor: "Броня",
    helmet: "Голова", trinket: "Аксессуар"
  };
  const RARITY_LABELS = {
    common: "Обычный", uncommon: "Необычный", rare: "Редкий",
    epic: "Эпический", legendary: "Легендарный", mythic: "Мифический"
  };
  const KIND_LABELS = { key: "Ключевой навык", cap: "Вершина ветки" };

  function escapeHtml(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, function (char) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[char];
    });
  }

  function numberText(value) {
    if (typeof value !== "number" || !Number.isFinite(value)) return "—";
    return new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 }).format(value);
  }

  function renderStats(stats, keys) {
    const available = keys.filter(function (key) {
      return stats && typeof stats[key] === "number" && Number.isFinite(stats[key]);
    });
    if (!available.length) return '<div class="hero-muted">Характеристики не указаны.</div>';
    return '<div class="hero-stat-grid">' + available.map(function (key) {
      return '<div class="hero-stat-card"><span>' + escapeHtml(STAT_LABELS[key] || key) +
        '</span><strong>' + escapeHtml(numberText(stats[key])) + '</strong></div>';
    }).join("") + "</div>";
  }

  function renderItems(items) {
    if (!Array.isArray(items) || !items.length) {
      return '<div class="hero-muted">Экипировка не найдена.</div>';
    }
    return '<div class="hero-equipment-list">' + items.map(function (item) {
      const slot = SLOT_LABELS[item.slot] || item.slot || "Предмет";
      const rarity = RARITY_LABELS[item.rarity] || item.rarity || "";
      const itemName = String(item.name || "Без названия");
      const enhancementSuffix = typeof item.en === "number" && !/\+\s*\d+\s*$/.test(itemName)
        ? " +" + numberText(item.en) : "";
      const stats = item.stats && typeof item.stats === "object" ? item.stats : {};
      const statRows = Object.keys(STAT_LABELS).filter(function (key) {
        return typeof stats[key] === "number" && Number.isFinite(stats[key]);
      });
      const statHtml = statRows.length
        ? '<div class="hero-item-stats">' + statRows.map(function (key) {
          return '<div><span>' + escapeHtml(STAT_LABELS[key]) + '</span><strong>' +
            escapeHtml(numberText(stats[key])) + '</strong></div>';
        }).join("") + "</div>"
        : '<div class="hero-muted">Дополнительные характеристики не указаны.</div>';
      const look = item.look && typeof item.look === "object"
        ? Object.keys(item.look).map(function (key) {
          return escapeHtml(key) + ": " + escapeHtml(item.look[key]);
        }).join(" · ")
        : "";
      const role = item.role ? '<span class="hero-item-meta">role: ' + escapeHtml(item.role) + "</span>" : "";
      const id = item.id ? '<span class="hero-item-meta">ID: ' + escapeHtml(item.id) + "</span>" : "";
      const base = item.baseName ? '<div class="hero-item-base">Основа: ' + escapeHtml(item.baseName) + "</div>" : "";
      return '<details class="hero-item"><summary>' +
        '<span class="hero-item-slot">' + escapeHtml(slot) + '</span>' +
        '<span class="hero-item-name">' + escapeHtml(itemName) + escapeHtml(enhancementSuffix) + '</span>' +
        (rarity ? '<span class="hero-rarity hero-rarity-' + escapeHtml(item.rarity || "unknown") + '">' + escapeHtml(rarity) + "</span>" : "") +
        '<span class="hero-item-expand">Характеристики</span></summary>' +
        '<div class="hero-item-body">' + base + statHtml +
        (look ? '<div class="hero-item-meta">Визуальная модель: ' + look + "</div>" : "") +
        '<div class="hero-item-meta-row">' + role + id + "</div></div></details>";
    }).join("") + "</div>";
  }

  function renderSkills(skills) {
    const tree = skills && skills.tree;
    const branches = tree && Array.isArray(tree.branches) ? tree.branches : [];
    const trained = skills && skills.t && typeof skills.t === "object" ? skills.t : {};
    if (!branches.length) return '<div class="hero-muted">Древо навыков не предоставлено.</div>';
    return '<div class="hero-tree-title">' + escapeHtml(tree.name || "Древо навыков") +
      (skills.lv != null ? '<span>Уровень дерева: ' + escapeHtml(numberText(skills.lv)) + "</span>" : "") +
      '</div><div class="hero-skill-branches">' + branches.map(function (branch) {
        const nodes = Array.isArray(branch.nodes) ? branch.nodes : [];
        return '<section class="hero-skill-branch"><h4>' +
          (branch.icon ? '<span>' + escapeHtml(branch.icon) + "</span>" : "") +
          escapeHtml(branch.name || "Ветка") + '</h4><div class="hero-skill-grid">' +
          nodes.map(function (node) {
            const rankValue = Number(trained[node.id] || 0);
            const maxValue = typeof node.max === "number" ? node.max : 0;
            const rank = Number.isFinite(rankValue) ? Math.max(0, rankValue) : 0;
            const progress = maxValue > 0 ? Math.min(100, Math.round(rank / maxValue * 100)) : 0;
            const kind = KIND_LABELS[node.kind] || "";
            return '<article class="hero-skill-node' + (rank > 0 ? " learned" : "") + '">' +
              '<div class="hero-skill-node-head"><strong>' + escapeHtml(node.name || node.id) +
              '</strong><span>' + escapeHtml(numberText(rank)) + "/" + escapeHtml(numberText(maxValue)) + "</span></div>" +
              '<div class="hero-skill-track"><span style="width:' + progress + '%"></span></div>' +
              '<div class="hero-skill-meta">' +
              (node.req != null ? "req: " + escapeHtml(numberText(node.req)) : "") +
              (kind ? (node.req != null ? " · " : "") + escapeHtml(kind) : "") +
              "</div><code>" + escapeHtml(node.id || "") + "</code></article>";
          }).join("") + "</div></section>";
      }).join("") + "</div>";
  }

  function renderAbilities(abilities) {
    if (!abilities || typeof abilities !== "object") return "";
    const entries = [["ab", "Способность"], ["ult", "Ультимативная способность"]]
      .filter(function (entry) {
        return abilities[entry[0]] && typeof abilities[entry[0]] === "object";
      });
    if (!entries.length) return "";
    return '<section class="profile-section hero-subsection"><div class="section-heading"><span class="section-icon">✨</span>' +
      '<div><h3>Способности</h3><p>Данные из ответа API гильдии</p></div></div><div class="hero-ability-grid">' +
      entries.map(function (entry) {
        const ability = abilities[entry[0]];
        const meta = [
          ability.br ? "Ветка: " + ability.br : "",
          ability.bi != null ? "bi: " + numberText(ability.bi) : "",
          ability.lock != null ? "lock: " + numberText(ability.lock) : "",
          ability.id ? "ID: " + ability.id : ""
        ].filter(Boolean).join(" · ");
        return '<article class="hero-ability"><div class="hero-ability-title">' +
          (ability.icon ? '<span>' + escapeHtml(ability.icon) + "</span>" : "") +
          '<div><small>' + escapeHtml(entry[1]) + '</small><strong>' + escapeHtml(ability.name || "—") +
          '</strong></div></div>' +
          (ability.text ? '<p>' + escapeHtml(ability.text) + "</p>" : "") +
          (meta ? '<div class="hero-item-meta">' + escapeHtml(meta) + "</div>" : "") +
          "</article>";
      }).join("") + "</div></section>";
  }

  function renderAppearance(hero) {
    const look = hero.look && typeof hero.look === "object" ? hero.look : {};
    const gear = hero.gear && typeof hero.gear === "object" ? hero.gear : {};
    const lookEntries = Object.keys(look).map(function (key) {
      const value = Array.isArray(look[key]) ? look[key].join(", ") :
        typeof look[key] === "boolean" ? (look[key] ? "да" : "нет") : look[key];
      return '<div><span>' + escapeHtml(key) + '</span><strong>' + escapeHtml(value) + "</strong></div>";
    });
    const gearEntries = Object.keys(gear).map(function (key) {
      return '<div><span>' + escapeHtml(key) + '</span><strong>' + escapeHtml(gear[key]) + "</strong></div>";
    });
    if (!lookEntries.length && !gearEntries.length) return "";
    return '<details class="hero-technical"><summary>Внешний вид и коды экипировки</summary>' +
      (lookEntries.length ? '<h4>Внешний вид</h4><div class="hero-technical-grid">' + lookEntries.join("") + "</div>" : "") +
      (gearEntries.length ? '<h4>Коды экипировки</h4><div class="hero-technical-grid">' + gearEntries.join("") + "</div>" : "") +
      "</details>";
  }

  function render(hero) {
    if (!hero || typeof hero !== "object") {
      return '<div class="empty">Сведения о герое не предоставлены.</div>';
    }
    const role = hero.roleName || hero.role || "Класс не указан";
    const basics = [["Уровень", hero.level], ["Класс", role], ["Сила", hero.power]];
    const basicHtml = basics.map(function (entry) {
      const value = typeof entry[1] === "number" ? numberText(entry[1]) : String(entry[1] || "—");
      return '<div class="hero-primary-card"><span>' + escapeHtml(entry[0]) +
        '</span><strong>' + escapeHtml(value) + "</strong></div>";
    }).join("");
    return '<div class="hero-profile">' +
      '<section class="profile-section hero-subsection"><div class="section-heading"><span class="section-icon">♙</span>' +
      '<div><h3>Герой ' + escapeHtml(hero.name || "") + '</h3><p>Сводные параметры персонажа</p></div></div>' +
      '<div class="hero-primary-grid">' + basicHtml + "</div></section>" +
      '<section class="profile-section hero-subsection"><div class="section-heading"><span class="section-icon">📊</span>' +
      '<div><h3>Точные характеристики</h3><p>Значения из поля st игрового API</p></div></div>' +
      renderStats(hero.st, ["hp", "atk", "mag", "def"]) + "</section>" +
      '<section class="profile-section hero-subsection"><div class="section-heading"><span class="section-icon">🛡</span>' +
      '<div><h3>Экипировка</h3><p>Предметы и их характеристики — нажмите на предмет для раскрытия</p></div></div>' +
      renderItems(hero.items) + "</section>" +
      '<section class="profile-section hero-subsection"><div class="section-heading"><span class="section-icon">🌳</span>' +
      '<div><h3>Древо навыков</h3><p>Изученные уровни узлов показаны по отношению к максимуму</p></div></div>' +
      renderSkills(hero.sk) + "</section>" +
      renderAbilities(hero.ab) + renderAppearance(hero) + "</div>";
  }

  const api = { render: render, escapeHtml: escapeHtml };
  root.heroProfile = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : globalThis);
