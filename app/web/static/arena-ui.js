"use strict";

(() => {
  const ROLE_NAMES = {
    warrior: "Воин", mage: "Маг", priest: "Жрец", archer: "Лучник",
    rogue: "Разбойник", necromancer: "Некромант", paladin: "Паладин",
    druid: "Друид", warlock: "Чернокнижник", hunter: "Охотник",
    recruit: "Новобранец", legionary: "Легионер",
    tank: "Танк", healer: "Лекарь", damage: "Урон",
  };
  const NUMBER = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 1 });
  const COLUMNS = [
    ["rank", "№", "rank"], ["display_name", "Игрок", "text"],
    ["primary_role", "Класс", "text"], ["fights", "Бои", "number"],
    ["wins", "Поб.", "number"], ["losses", "Пор.", "number"],
    ["draws", "Нич.", "number"], ["win_rate", "ВР", "percent"],
    ["damage_dealt", "Урон", "number"], ["avg_damage", "Урон/б", "number"],
    ["damage_received", "Получено", "number"], ["healing_done", "Лечение", "number"],
    ["avg_healing", "Леч./б", "number"], ["kills", "Уб.", "number"],
    ["deaths", "Смерти", "number"], ["avg_hp", "HP", "number"],
    ["attack_fights", "Атака", "number"], ["defense_fights", "Защита", "number"],
    ["max_damage", "Макс. ур.", "number"], ["rating_delta", "Рейтинг Δ", "signed"],
    ["usefulness", "Полезность", "score"],
  ];
  const COLUMN_HINTS = {
    display_name: "Игрок", primary_role: "Основной класс",
    fights: "Рейтинговые бои", wins: "Победы", losses: "Поражения", draws: "Ничьи",
    win_rate: "Винрейт (без ничьих)", damage_dealt: "Общий нанесённый урон",
    avg_damage: "Средний нанесённый урон за бой", damage_received: "Общий полученный урон",
    healing_done: "Общее лечение", avg_healing: "Среднее лечение за бой",
    kills: "Убийства", deaths: "Смерти", avg_hp: "Средний максимальный HP",
    attack_fights: "Участия в атаке", defense_fights: "Участия в защите",
    max_damage: "Максимальный урон за один бой", rating_delta: "Суммарное изменение рейтинга",
    usefulness: "Составная оценка полезности от 0 до 100",
  };
  const PLAYER_COLUMN_WIDTHS = [
    34, 130, 65, 75, 42, 42, 42, 55, 65, 58, 66, 65, 58, 42, 50, 48, 48, 48, 65, 60, 82,
  ];
  const RECORDS = [
    ["fights", "Больше всего боёв", "fights", "боёв"],
    ["wins", "Больше всего побед", "wins", "побед"],
    ["win_rate", "Лучший винрейт", "win_rate", "%"],
    ["damage_dealt", "Общий урон", "damage_dealt", "урона"],
    ["max_damage", "Урон за один бой", "max_damage", "урона"],
    ["healing_done", "Общее лечение", "healing_done", "лечения"],
    ["kills", "Больше всего убийств", "kills", "убийств"],
    ["rating_delta", "Наибольшая прибавка рейтинга", "rating_delta", "рейтинга"],
  ];

  function esc(value) {
    return String(value ?? "").replace(/[&<>"']/g, char => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    })[char]);
  }
  function numeric(value) {
    const parsed = Number(value);
    return value == null || value === "" || !Number.isFinite(parsed) ? null : parsed;
  }
  function number(value) {
    const parsed = numeric(value);
    return parsed == null ? "—" : NUMBER.format(parsed);
  }
  function signed(value) {
    const parsed = numeric(value);
    if (parsed == null) return "—";
    return `${parsed > 0 ? "+" : ""}${NUMBER.format(parsed)}`;
  }
  function percent(value) {
    const parsed = numeric(value);
    return parsed == null ? "—" : `${NUMBER.format(parsed)}%`;
  }
  function winRate(value) {
    const parsed = numeric(value);
    if (parsed == null) return '<span class="arena-winrate is-unknown">—</span>';
    const hue = Math.round(Math.max(0, Math.min(100, parsed)) * 1.2);
    return '<strong class="arena-winrate" style="color:hsl(' + hue + ' 70% 62%)">' + esc(percent(parsed)) + '</strong>';
  }
  function coloredNumber(value, kind) {
    return '<span class="arena-value-' + kind + '">' + number(value) + '</span>';
  }
  function outcomeCell(wins, losses, draws = 0) {
    return '<div class="arena-outcome-cell"><span>' + number(wins) + ' / ' + number(losses) + ' / ' + number(draws) + '</span>' + winLossBar(wins, losses, draws) + '</div>';
  }
  function role(value) {
    return ROLE_NAMES[value] || value || "Неизвестен";
  }
  function date(value) {
    const parsed = numeric(value);
    const d = new Date(parsed != null ? (parsed > 1e12 ? parsed : parsed * 1000) : value);
    return Number.isNaN(d.getTime()) ? "Дата не указана" : new Intl.DateTimeFormat("ru-RU", {
      day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit",
    }).format(d);
  }
  function playerLink(rowOrLogin, displayName) {
    const login = typeof rowOrLogin === "object" && rowOrLogin ? rowOrLogin.login : rowOrLogin;
    const label = (typeof rowOrLogin === "object" && rowOrLogin ? rowOrLogin.display_name : displayName) || login;
    if (!login) return esc(label || "—");
    return `<button class="arena-player-link" type="button" data-player="${esc(login)}">${esc(label || login)}</button>`;
  }
  function metric(label, value, detail = "") {
    return `<article class="arena-metric"><span>${esc(label)}</span><strong>${esc(value)}</strong>${detail ? `<small>${esc(detail)}</small>` : ""}</article>`;
  }
  function barRow(label, value, max, suffix = "") {
    const n = numeric(value) ?? 0;
    const ceiling = Math.max(1, numeric(max) ?? 1);
    const width = Math.max(0, Math.min(100, n / ceiling * 100));
    return `<div class="arena-bar-row"><div class="arena-bar-label"><span>${esc(label)}</span><b>${esc(number(value))}${esc(suffix)}</b></div><div class="arena-bar-track" aria-hidden="true"><span style="width:${width.toFixed(2)}%"></span></div></div>`;
  }
  function winLossBar(wins, losses, draws) {
    const w = Math.max(0, numeric(wins) ?? 0);
    const l = Math.max(0, numeric(losses) ?? 0);
    const d = Math.max(0, numeric(draws) ?? 0);
    const total = Math.max(1, w + l + d);
    return `<div class="arena-result-bar" role="img" aria-label="Победы ${number(w)}, поражения ${number(l)}, ничьи ${number(d)}"><span class="win" style="width:${(w / total * 100).toFixed(2)}%"></span><span class="loss" style="width:${(l / total * 100).toFixed(2)}%"></span><span class="draw" style="width:${(d / total * 100).toFixed(2)}%"></span></div>`;
  }
  function empty(title, body) {
    return `<div class="arena-empty"><strong>${esc(title)}</strong><span>${esc(body)}</span></div>`;
  }
  function renderPlayerTable() {
    const headers = COLUMNS.map(([key, label]) => {
      if (key === "rank") return `<th scope="col" class="arena-rank-heading" title="Место в текущей сортировке">${esc(label)}</th>`;
      const hint = COLUMN_HINTS[key] || label;
      return `<th scope="col" title="${esc(hint)}"><button type="button" class="arena-sort-button" data-arena-sort="${key}" aria-label="Сортировать по полю: ${esc(hint)}" aria-sort="${key === "fights" ? "descending" : "none"}">${esc(label)}<span aria-hidden="true">${key === "fights" ? " ↓" : " ↕"}</span></button></th>`;
    }).join("");
    const colgroup = `<colgroup>${PLAYER_COLUMN_WIDTHS.map(width => `<col style="width:${width}px">`).join("")}</colgroup>`;
    return `<section class="arena-table-card"><div class="arena-table-tools"><label class="arena-search"><span aria-hidden="true">⌕</span><input type="search" data-arena-search placeholder="Поиск по нику или имени" autocomplete="off" aria-label="Найти игрока на арене"></label><div class="arena-table-filters"><label class="arena-filter">Минимум боёв <select data-arena-min-fights aria-label="Минимальное число рейтинговых боёв"><option value="1">1</option><option value="5">5</option><option value="10">10</option><option value="25">25</option><option value="50">50</option><option value="100">100</option></select></label><label class="arena-page-size">Строк на странице <select data-arena-page-size><option>10</option><option selected>25</option><option>50</option><option>100</option></select></label></div></div><details class="arena-usefulness-info"><summary>Как рассчитывается полезность игрока</summary><div data-arena-usefulness-formula-body><p>Показатель рассчитывается по всем найденным игрокам после применения фильтров.</p></div></details><div class="arena-table-scroll"><table class="arena-data-table arena-player-table">${colgroup}<thead><tr>${headers}</tr></thead><tbody data-arena-player-tbody><tr><td colspan="${COLUMNS.length}" class="arena-table-empty">Загружаем рейтинг игроков…</td></tr></tbody></table></div><div class="arena-table-footer"><span data-arena-results>Загрузка рейтинга…</span><nav class="arena-pagination" data-arena-pagination aria-label="Страницы рейтинга"></nav></div></section>`;
  }
  function renderRecords(records) {
    const cards = RECORDS.map(([key, title, field, suffix]) => {
      const rows = Array.isArray(records[key]) ? records[key].slice(0, 5) : [];
      const first = rows[0];
      if (!first) return `<article class="arena-record-card is-empty"><div class="arena-record-title">${esc(title)}</div><p>Недостаточно данных</p></article>`;
      const best = field === "win_rate" ? percent(first[field]) : field === "rating_delta" ? signed(first[field]) : number(first[field]);
      const top = rows.map((row, index) => `<li><span class="arena-record-rank">${index + 1}</span>${playerLink(row)}<b>${esc(field === "win_rate" ? percent(row[field]) : field === "rating_delta" ? signed(row[field]) : number(row[field]))}</b></li>`).join("");
      return `<article class="arena-record-card"><div class="arena-record-title">${esc(title)}</div><div class="arena-record-best"><strong>${esc(best)}</strong><span>${esc(suffix)}</span></div><ol>${top}</ol></article>`;
    }).join("");
    return `<div class="arena-section-intro"><div><h2>Рекорды арены</h2><p>Лидеры среди рейтинговых боёв. Для винрейта учитываются игроки минимум с пятью боями.</p></div></div><div class="arena-record-grid">${cards}</div>`;
  }
  function renderClasses(classes, matchups) {
    if (!classes.length) return empty("Статистика классов пока пуста", "Она появится после сохранения первых рейтинговых боёв.");
    const maxAppearances = Math.max(1, ...classes.map(item => numeric(item.appearances) ?? 0));
    const popularClasses = [...classes].sort((a, b) => (numeric(b.appearances) ?? 0) - (numeric(a.appearances) ?? 0));
    const bars = popularClasses.map(item => barRow(role(item.role), item.appearances, maxAppearances, " участий")).join("");
    const rows = classes.map(item => `<tr><th scope="row">${esc(role(item.role))}</th><td>${number(item.players)}</td><td>${number(item.appearances)}</td><td>${outcomeCell(item.wins, item.losses, item.draws)}</td><td>${winRate(item.win_rate)}</td><td>${number(item.attack_appearances)}</td><td>${number(item.defense_appearances)}</td><td>${coloredNumber(item.avg_damage, "damage")}</td><td>${coloredNumber(item.avg_healing, "healing")}</td><td>${number(item.avg_hp)}</td><td>${number(item.avg_level)}</td><td>${signed(item.rating_delta)}</td></tr>`).join("");
    const maxMatchups = Math.max(1, ...matchups.map(item => numeric(item.matchups) ?? 0));
    const matchupBars = matchups.slice(0, 12).map(item => barRow(`${role(item.role)} → ${role(item.opponent_role)}`, item.matchups, maxMatchups, " встреч")).join("");
    return `<div class="arena-chart-grid"><section class="arena-chart-card"><div class="arena-card-heading"><div><h3>Распределение участия</h3><p>Количество появлений каждого класса</p></div><span class="arena-chart-icon">▥</span></div>${bars}</section><section class="arena-chart-card"><div class="arena-card-heading"><div><h3>Популярные матчапы</h3><p>Класс игрока против класса соперника</p></div><span class="arena-chart-icon">⇄</span></div>${matchupBars || empty("Матчапов пока нет", "Нужно больше боёв с разными классами.")}</section></div><section class="arena-table-card"><div class="arena-section-intro"><div><h3>Сравнение классов</h3><p>Агрегаты по рейтинговым появлениям игроков</p></div></div><div class="arena-table-scroll"><table class="arena-data-table"><thead><tr><th>Класс</th><th>Игроков</th><th>Участий</th><th>П / П / Н</th><th>Винрейт</th><th>Атака</th><th>Защита</th><th>Урон / бой</th><th>Лечение / бой</th><th>Макс. HP</th><th>Уровень</th><th>Рейтинг Δ</th></tr></thead><tbody>${rows}</tbody></table></div></section>`;
  }
  function squadPlayers(players) {
    return (Array.isArray(players) ? players : []).map(login => playerLink(login)).join(", ") || "—";
  }
  function renderSquads(squads, compositions) {
    if (!squads.length && !compositions.length) return empty("История отрядов пока пуста", "Повторяющиеся сочетания будут выделены автоматически по мере накопления боёв.");
    const maxFights = Math.max(1, ...squads.map(item => numeric(item.fights) ?? 0));
    const topBars = squads.slice(0, 10).map(item => barRow((item.players || []).join(" · ") || "Состав не указан", item.fights, maxFights, " боёв")).join("");
    const squadRows = squads.map((item, index) => `<tr><td><span class="arena-table-rank">${index + 1}</span>${squadPlayers(item.players)}</td><td>${number(item.fights)}</td><td>${outcomeCell(item.wins, item.losses, item.draws)}</td><td>${winRate(item.win_rate)}</td><td>${number(item.avg_rounds)}</td></tr>`).join("");
    const compositionRows = compositions.map((item, index) => {
      const label = String(item.composition_key || "").split("|").filter(Boolean).map(part => {
        const [classId, count] = part.split("x");
        return `${role(classId)} × ${count || 1}`;
      }).join(", ") || "Состав не указан";
      return `<tr><td><span class="arena-table-rank">${index + 1}</span>${esc(label)}</td><td>${number(item.fights)}</td><td>${outcomeCell(item.wins, item.losses, item.draws)}</td><td>${winRate(item.win_rate)}</td><td>${number(item.avg_rounds)}</td></tr>`;
    }).join("");
    return `<div class="arena-chart-grid"><section class="arena-chart-card"><div class="arena-card-heading"><div><h3>Чаще всего встречающиеся отряды</h3><p>Одинаковый набор игроков независимо от расстановки</p></div><span class="arena-chart-icon">♟</span></div>${topBars || empty("Повторяющихся отрядов пока нет", "Список заполнится по мере накопления истории.")}</section><section class="arena-chart-card arena-squad-note"><div class="arena-card-heading"><div><h3>Как считается отряд</h3><p>Состав определяется по набору логинов</p></div><span class="arena-chart-icon">◎</span></div><p>Победы и поражения относятся к стороне, на которой играл конкретный состав. Разные позиции игроков не создают новый отряд.</p><div class="arena-squad-legend"><span><i class="win"></i> Победа</span><span><i class="loss"></i> Поражение</span><span><i class="draw"></i> Ничья</span></div></section></div><section class="arena-table-card"><div class="arena-section-intro"><div><h3>Рейтинг отрядов</h3><p>Точные повторяющиеся составы игроков</p></div></div><div class="arena-table-scroll"><table class="arena-data-table"><thead><tr><th>Игроки</th><th>Бои</th><th>П / П</th><th>Винрейт</th><th>Раундов</th></tr></thead><tbody>${squadRows || `<tr><td colspan="5">Нет данных.</td></tr>`}</tbody></table></div></section><section class="arena-table-card"><div class="arena-section-intro"><div><h3>Составы по классам</h3><p>Агрегация по сочетанию классов на стороне</p></div></div><div class="arena-table-scroll"><table class="arena-data-table"><thead><tr><th>Классы в составе</th><th>Бои</th><th>П / П</th><th>Винрейт</th><th>Раундов</th></tr></thead><tbody>${compositionRows || `<tr><td colspan="5">Нет данных.</td></tr>`}</tbody></table></div></section>`;
  }
  function render(data) {
    const counts = data?.counts || {};
    const coverage = data?.coverage || {};
    const classes = Array.isArray(data?.classes) ? data.classes : [];
    const matchups = Array.isArray(data?.class_matchups) ? data.class_matchups : [];
    const squads = Array.isArray(data?.squads) ? data.squads : [];
    const compositions = Array.isArray(data?.compositions) ? data.compositions : [];
    const range = coverage.first_fight_id == null ? "Диапазон ID пока неизвестен" : `ID ${number(coverage.first_fight_id)}—${number(coverage.latest_fight_id)}`;
    const checked = coverage.last_scan_at ? ` · обновлено ${date(coverage.last_scan_at)}` : "";
    return `<div class="arena-dashboard"><section class="arena-overview"><div class="arena-overview-copy"><span class="arena-kicker">БОЕВАЯ АНАЛИТИКА</span><h2>Арена</h2><p>Статистика рейтинговых сражений, рекорды игроков и эффективность команд.</p><div class="arena-coverage">${esc(range)} · следующий ID: ${number(coverage.next_fight_id)}${esc(checked)}</div></div><div class="arena-overview-emblem" aria-hidden="true">⚔</div></section><div class="arena-metrics-grid">${metric("Рейтинговых боёв", number(counts.ranked_fights ?? counts.fights))}${metric("Игроков", number(counts.players))}${metric("Событий боя", number(counts.events))}${metric("Средняя длина", number(counts.avg_rounds), "раундов")}</div><nav class="arena-tabs" role="tablist" aria-label="Разделы статистики арены"><button type="button" class="arena-tab is-active" data-arena-tab="players" role="tab" aria-selected="true">Игроки <span>${number(counts.players)}</span></button><button type="button" class="arena-tab" data-arena-tab="records" role="tab" aria-selected="false">Рекорды</button><button type="button" class="arena-tab" data-arena-tab="classes" role="tab" aria-selected="false">Классы</button><button type="button" class="arena-tab" data-arena-tab="squads" role="tab" aria-selected="false">Отряды</button></nav><section class="arena-tab-panel is-active" data-arena-panel="players" role="tabpanel">${renderPlayerTable()}</section><section class="arena-tab-panel" data-arena-panel="records" role="tabpanel" hidden>${renderRecords(data?.records || {})}</section><section class="arena-tab-panel" data-arena-panel="classes" role="tabpanel" hidden>${renderClasses(classes, matchups)}</section><section class="arena-tab-panel" data-arena-panel="squads" role="tabpanel" hidden>${renderSquads(squads, compositions)}</section></div>`;
  }
  function renderProfile(section) {
    if (!section?.available) return empty("Статистика арены пока отсутствует", "Игрок появится после сохранения его первого рейтингового боя.");
    const stats = section.stats || {};
    const roles = Array.isArray(section.roles) ? section.roles : [];
    const actions = Array.isArray(section.actions) ? section.actions : [];
    const opponents = Array.isArray(section.opponents) ? section.opponents : [];
    const fights = Array.isArray(section.fights) ? section.fights : [];
    const latestTeam = section.latest_team && typeof section.latest_team === "object" ? section.latest_team : null;
    const win = numeric(stats.wins) ?? 0;
    const loss = numeric(stats.losses) ?? 0;
    const draw = numeric(stats.draws) ?? 0;
    const totalResults = Math.max(1, win + loss + draw);
    const winAngle = win / totalResults * 360;
    const lossAngle = (win + loss) / totalResults * 360;
    const donut = `conic-gradient(var(--arena-win) 0deg ${winAngle}deg,var(--arena-loss) ${winAngle}deg ${lossAngle}deg,var(--arena-draw) ${lossAngle}deg 360deg)`;
    const maxRoleDamage = Math.max(1, ...roles.map(item => numeric(item.avg_damage) ?? 0));
    const roleRows = roles.map(item => `<tr><th scope="row">${esc(role(item.role))}</th><td>${number(item.fights)}</td><td>${outcomeCell(item.wins, item.losses)}</td><td>${winRate(item.win_rate)}</td><td>${number(item.attack_fights)}</td><td>${number(item.defense_fights)}</td><td>${coloredNumber(item.avg_damage, "damage")}</td><td>${coloredNumber(item.avg_healing, "healing")}</td><td>${signed(item.rating_delta)}</td></tr>`).join("");
    const roleBars = roles.map(item => barRow(role(item.role), item.avg_damage, maxRoleDamage, " урона / бой")).join("");
    const maxUses = Math.max(1, ...actions.map(item => numeric(item.uses) ?? 0));
    const actionRows = actions.map(item => `<tr><td><strong>${esc(item.action_name || item.action_code)}</strong><small class="arena-cell-sub">${esc(item.event_type || "Действие")}</small></td><td>${number(item.uses)}</td><td>${number(item.damage)}</td><td>${number(item.healing)}</td><td><div class="arena-mini-track"><span style="width:${Math.max(0, Math.min(100, (numeric(item.uses) ?? 0) / maxUses * 100)).toFixed(2)}%"></span></div></td></tr>`).join("");
    const opponentRows = opponents.map(item => `<tr><td>${playerLink(item)}</td><td>${number(item.fights)}</td><td>${outcomeCell(item.wins, item.losses)}</td><td>${winRate(item.win_rate)}</td></tr>`).join("");
    const latestTeamMembers = Array.isArray(latestTeam?.members) ? latestTeam.members : [];
    const latestTeamSide = latestTeam?.side === "atk" ? "Атака" : latestTeam?.side === "def" ? "Защита" : "Сторона не указана";
    const latestTeamResult = latestTeam?.result === "win"
      ? { label: "Победа", kind: "win" }
      : latestTeam?.result === "loss"
        ? { label: "Поражение", kind: "loss" }
        : latestTeam?.result === "draw"
          ? { label: "Ничья", kind: "draw" }
          : { label: "Результат неизвестен", kind: "draw" };
    const latestTeamRows = latestTeamMembers.map((member, index) => {
      const details = [
        role(member.role),
        member.level != null ? `Ур. ${number(member.level)}` : null,
        member.line != null ? `Линия ${number(member.line)}` : null,
      ].filter(Boolean).map(esc).join(" · ");
      const personalStats = [
        `Урон: ${number(member.damage_dealt)}`,
        `Лечение: ${number(member.healing_done)}`,
        `У/С: ${number(member.kills)} / ${number(member.deaths)}`,
      ].join(" · ");
      return `<article class="arena-team-member${member.is_current ? " is-current" : ""}"><span class="arena-team-member-index">${index + 1}</span><div class="arena-team-member-main"><div class="arena-team-member-name">${playerLink(member)}${member.is_current ? '<small>Вы</small>' : ""}</div><div class="arena-team-member-role">${details || "Класс не указан"}</div><div class="arena-team-member-stats">${esc(personalStats)}</div></div></article>`;
    }).join("");
    const latestTeamHtml = latestTeam && latestTeamMembers.length
      ? `<section class="arena-chart-card arena-last-team"><div class="arena-card-heading"><div><h4>Команда последнего боя</h4><p>Матч #${number(latestTeam.fight_id)} · ${esc(date(latestTeam.at))} · ${latestTeamSide}</p></div><span class="arena-result-pill ${latestTeamResult.kind}">${latestTeamResult.label}</span></div><div class="arena-last-team-grid">${latestTeamRows}</div></section>`
      : "";
    const fightRows = fights.map(item => {
      const result = item.result === "win" ? "Победа" : item.result === "loss" ? "Поражение" : item.result === "draw" ? "Ничья" : "—";
      const resultClass = item.result === "win" ? "win" : item.result === "loss" ? "loss" : "draw";
      const rivalNames = (item.opponents || []).map(login => playerLink(login)).join(", ") || "—";
      return `<tr><td><strong>#${number(item.fight_id)}</strong><small class="arena-cell-sub">${esc(date(item.at))}</small></td><td><span class="arena-result-pill ${resultClass}">${result}</span></td><td>${esc(role(item.role))}</td><td>${signed(item.my_rating_delta)}</td><td>${number(item.damage_dealt)}</td><td>${number(item.damage_received)}</td><td>${number(item.healing_done)}</td><td>${number(item.kills)} / ${number(item.deaths)}</td><td>${rivalNames}</td></tr>`;
    }).join("");
    return `<div class="arena-profile"><section class="arena-profile-hero"><div><span class="arena-kicker">БОЕВОЙ ПРОФИЛЬ</span><h3>Статистика арены</h3><p>Ур. ${number(stats.level)} · ${number(stats.fights)} рейтинговых боёв · в среднем ${number(stats.avg_rounds)} раундов</p></div><div class="arena-profile-rating"><strong>${signed(stats.rating_delta)}</strong><span>изменение рейтинга</span></div></section>${latestTeamHtml}<div class="arena-profile-metrics">${metric("Уровень", number(stats.level))}${metric("Винрейт", percent(stats.win_rate), `${number(stats.wins)} побед · ${number(stats.losses)} поражений`)}${metric("Атака / защита", `${number(stats.attack_fights)} / ${number(stats.defense_fights)}`, "боёв")}${metric("Урон всего", number(stats.damage_dealt), `максимум за бой ${number(stats.max_damage)}`)}${metric("Лечение", number(stats.healing_done), `получено ${number(stats.healing_received)}`)}${metric("Убийства", number(stats.kills), `смерти ${number(stats.deaths)}`)}${metric("Критические удары", number(stats.critical_hits))}${metric("Уклонения", number(stats.dodges))}${metric("Способности", number(stats.abilities), `действий ${number(stats.actions)}`)}${metric("Попадания", `${number(stats.hits_landed)} / ${number(stats.hits)}`)}</div><div class="arena-profile-grid"><section class="arena-chart-card arena-profile-results"><div class="arena-card-heading"><div><h4>Результаты боёв</h4><p>Соотношение побед, поражений и ничьих</p></div></div><div class="arena-result-layout"><div class="arena-donut" style="background:${donut}"><div><strong>${esc(percent(stats.win_rate))}</strong><span>побед</span></div></div><div class="arena-result-legend"><span><i class="win"></i> Победы <b>${number(win)}</b></span><span><i class="loss"></i> Поражения <b>${number(loss)}</b></span><span><i class="draw"></i> Ничьи <b>${number(draw)}</b></span></div></div>${winLossBar(win, loss, draw)}</section><section class="arena-chart-card"><div class="arena-card-heading"><div><h4>Роль в бою</h4><p>Средний урон в каждом классе</p></div></div>${roleBars || empty("Нет истории классов", "Данные появятся после новых боёв.")}</section></div><section class="arena-table-card"><div class="arena-section-intro"><div><h4>Классы игрока</h4><p>Сравнение эффективности и результата по каждому классу</p></div></div><div class="arena-table-scroll"><table class="arena-data-table"><thead><tr><th>Класс</th><th>Бои</th><th>П / П</th><th>Винрейт</th><th>Атака</th><th>Защита</th><th>Урон / бой</th><th>Лечение / бой</th><th>Рейтинг Δ</th></tr></thead><tbody>${roleRows || `<tr><td colspan="9">Нет данных.</td></tr>`}</tbody></table></div></section><section class="arena-table-card"><div class="arena-section-intro"><div><h4>Действия и способности</h4><p>Использования, нанесённый урон и лечение</p></div></div><div class="arena-table-scroll arena-profile-compact-scroll"><table class="arena-data-table arena-profile-compact-table arena-profile-actions-table"><thead><tr><th>Действие</th><th>Использовано</th><th>Урон</th><th>Лечение</th><th>Частота</th></tr></thead><tbody>${actionRows || `<tr><td colspan="5">Журнал действий пока пуст.</td></tr>`}</tbody></table></div></section><section class="arena-table-card"><div class="arena-section-intro"><div><h4>Соперники</h4><p>Результаты встреч с другими игроками</p></div></div><div class="arena-table-scroll arena-profile-compact-scroll"><table class="arena-data-table arena-profile-compact-table arena-profile-opponents-table"><thead><tr><th>Игрок</th><th>Встреч</th><th>П / П</th><th>Винрейт</th></tr></thead><tbody>${opponentRows || `<tr><td colspan="4">Соперники пока не определены.</td></tr>`}</tbody></table></div></section><section class="arena-table-card"><div class="arena-section-intro"><div><h4>История боёв</h4><p>Последние сохранённые рейтинговые матчи</p></div></div><div class="arena-table-scroll"><table class="arena-data-table arena-history-table"><thead><tr><th>Матч</th><th>Результат</th><th>Класс</th><th>Рейтинг Δ</th><th>Урон</th><th>Получено</th><th>Лечение</th><th>У / С</th><th>Соперники</th></tr></thead><tbody>${fightRows || `<tr><td colspan="9">История боёв пока пуста.</td></tr>`}</tbody></table></div></section></div>`;
  }

  function usefulnessCell(value) {
    const score = numeric(value);
    if (score == null) return "—";
    const bounded = Math.max(0, Math.min(100, score));
    return `<div class="arena-usefulness-cell" title="Полезность: ${esc(number(bounded))} из 100"><strong>${esc(number(bounded))}</strong><span class="arena-usefulness-track" aria-hidden="true"><i style="width:${bounded.toFixed(1)}%"></i></span></div>`;
  }
  function renderPlayerRows(items, offset = 0) {
    if (!items.length) return `<tr><td class="arena-table-empty" colspan="${COLUMNS.length}">Игроки по вашему запросу не найдены.</td></tr>`;
    return items.map((item, index) => `<tr><td class="arena-row-number"><span class="arena-table-rank">${offset + index + 1}</span></td><td>${playerLink(item)}</td><td>${esc(role(item.primary_role))}</td><td>${number(item.fights)}${winLossBar(item.wins, item.losses, item.draws)}</td><td>${number(item.wins)}</td><td>${number(item.losses)}</td><td>${number(item.draws)}</td><td>${winRate(item.win_rate)}</td><td>${coloredNumber(item.damage_dealt, "damage")}</td><td>${coloredNumber(item.avg_damage, "damage")}</td><td>${number(item.damage_received)}</td><td>${coloredNumber(item.healing_done, "healing")}</td><td>${coloredNumber(item.avg_healing, "healing")}</td><td>${number(item.kills)}</td><td>${number(item.deaths)}</td><td>${number(item.avg_hp)}</td><td>${number(item.attack_fights)}</td><td>${number(item.defense_fights)}</td><td>${coloredNumber(item.max_damage, "damage")}</td><td class="${(numeric(item.rating_delta) ?? 0) < 0 ? "is-negative" : "is-positive"}">${signed(item.rating_delta)}</td><td>${usefulnessCell(item.usefulness)}</td></tr>`).join("");
  }
  function renderUsefulnessFormula(formula) {
    if (!Array.isArray(formula) || !formula.length) {
      return "<p>Формула пока недоступна.</p>";
    }
    const rows = formula.map(part => `<li><strong>${esc(part.weight)}%</strong> — ${esc(part.label)}: ${esc(part.basis)}${part.higher_is_better ? "" : " (меньше — лучше)"}</li>`).join("");
    return `<p>Каждый компонент переводится в процентиль от 0 до 100 среди игроков, попавших в текущую выборку. Итог: сумма процентилей, умноженных на указанные веса.</p><ul>${rows}</ul><p>Урон, лечение, убийства, смерти и изменение рейтинга учитываются в расчёте на бой. При равных значениях используется средний ранг; отсутствующее значение получает нейтральные 50 баллов. Поэтому оценка сравнительная и может меняться при поиске или смене минимального числа боёв.</p>`;
  }
  function mount(root, onPlayer) {
    // The module-content container is reused when navigating between sections.
    // Bind to the replaceable arena dashboard, not to that persistent container.
    const dashboard = root?.querySelector(".arena-dashboard");
    if (!dashboard || dashboard.dataset.arenaMounted === "true") return;
    dashboard.dataset.arenaMounted = "true";
    const state = { page: 1, pageSize: 25, minFights: 1, sort: "fights", direction: "desc", query: "", sequence: 0, timer: null };
    const tbody = dashboard.querySelector("[data-arena-player-tbody]");
    const results = dashboard.querySelector("[data-arena-results]");
    const pager = dashboard.querySelector("[data-arena-pagination]");
    const searchInput = dashboard.querySelector("[data-arena-search]");
    const pageSizeInput = dashboard.querySelector("[data-arena-page-size]");
    const formulaBody = dashboard.querySelector("[data-arena-usefulness-formula-body]");

    function updateSortHeaders() {
      dashboard.querySelectorAll("[data-arena-sort]").forEach(button => {
        const key = button.dataset.arenaSort;
        const active = key === state.sort;
        button.setAttribute("aria-sort", active ? (state.direction === "asc" ? "ascending" : "descending") : "none");
        const marker = button.querySelector("span");
        if (marker) marker.textContent = active ? (state.direction === "asc" ? " ↑" : " ↓") : " ↕";
      });
    }
    function renderPager(total, pages) {
      const start = total ? (state.page - 1) * state.pageSize + 1 : 0;
      const end = Math.min(total, state.page * state.pageSize);
      results.textContent = `Показано ${number(start)}–${number(end)} из ${number(total)} игроков`;
      const buttons = [];
      buttons.push(`<button type="button" data-arena-page="${Math.max(1, state.page - 1)}" ${state.page <= 1 ? "disabled" : ""} aria-label="Предыдущая страница">←</button>`);
      const low = Math.max(1, state.page - 2);
      const high = Math.min(pages, state.page + 2);
      if (low > 1) buttons.push(`<button type="button" data-arena-page="1">1</button>${low > 2 ? `<span>…</span>` : ""}`);
      for (let page = low; page <= high; page += 1) buttons.push(`<button type="button" data-arena-page="${page}" class="${page === state.page ? "is-current" : ""}" aria-current="${page === state.page ? "page" : "false"}">${page}</button>`);
      if (high < pages) buttons.push(`${high < pages - 1 ? `<span>…</span>` : ""}<button type="button" data-arena-page="${pages}">${pages}</button>`);
      buttons.push(`<button type="button" data-arena-page="${Math.min(pages, state.page + 1)}" ${state.page >= pages ? "disabled" : ""} aria-label="Следующая страница">→</button>`);
      pager.innerHTML = pages > 1 ? buttons.join("") : "";
    }
    async function load() {
      const sequence = ++state.sequence;
      tbody.innerHTML = `<tr><td colspan="${COLUMNS.length}" class="arena-table-empty">Обновляем рейтинг…</td></tr>`;
      results.textContent = "Загрузка рейтинга…";
      const params = new URLSearchParams({
        page: String(state.page), page_size: String(state.pageSize),
        sort: state.sort, direction: state.direction, q: state.query,
        min_fights: String(state.minFights),
      });
      try {
        const response = await fetch(`/api/modules/arena/players?${params}`, { headers: { Accept: "application/json" } });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const payload = await response.json();
        if (sequence !== state.sequence) return;
        const total = numeric(payload.total) ?? 0;
        const pages = Math.max(1, Math.ceil(total / state.pageSize));
        if (state.page > pages) {
          state.page = pages;
          return load();
        }
        tbody.innerHTML = renderPlayerRows(
          Array.isArray(payload.items) ? payload.items : [],
          (state.page - 1) * state.pageSize,
        );
        if (formulaBody) formulaBody.innerHTML = renderUsefulnessFormula(payload.usefulness_formula);
        renderPager(total, pages);
        updateSortHeaders();
      } catch {
        if (sequence !== state.sequence) return;
        tbody.innerHTML = `<tr><td colspan="${COLUMNS.length}" class="arena-table-empty">Не удалось загрузить рейтинг. Попробуйте ещё раз.</td></tr>`;
        results.textContent = "Ошибка загрузки";
        pager.innerHTML = `<button type="button" data-arena-retry>Повторить</button>`;
      }
    }

    dashboard.addEventListener("click", event => {
      const tab = event.target.closest("[data-arena-tab]");
      if (tab && dashboard.contains(tab)) {
        const key = tab.dataset.arenaTab;
        dashboard.querySelectorAll("[data-arena-tab]").forEach(button => {
          const active = button.dataset.arenaTab === key;
          button.classList.toggle("is-active", active);
          button.setAttribute("aria-selected", String(active));
        });
        dashboard.querySelectorAll("[data-arena-panel]").forEach(panel => {
          const active = panel.dataset.arenaPanel === key;
          panel.classList.toggle("is-active", active);
          panel.hidden = !active;
        });
        return;
      }
      const sortButton = event.target.closest("[data-arena-sort]");
      if (sortButton && dashboard.contains(sortButton)) {
        const next = sortButton.dataset.arenaSort;
        if (state.sort === next) state.direction = state.direction === "asc" ? "desc" : "asc";
        else { state.sort = next; state.direction = next === "primary_role" ? "asc" : "desc"; }
        state.page = 1;
        load();
        return;
      }
      const pageButton = event.target.closest("[data-arena-page]");
      if (pageButton && !pageButton.disabled) {
        state.page = Number(pageButton.dataset.arenaPage) || 1;
        load();
        return;
      }
      if (event.target.closest("[data-arena-retry]")) { load(); return; }
      const player = event.target.closest("[data-player]");
      if (player && dashboard.contains(player) && typeof onPlayer === "function") onPlayer(player.dataset.player);
    });
    dashboard.addEventListener("input", event => {
      const field = event.target.closest("[data-arena-search]");
      if (!field) return;
      clearTimeout(state.timer);
      state.timer = setTimeout(() => {
        state.query = field.value.trim().slice(0, 64);
        state.page = 1;
        load();
      }, 220);
    });
    dashboard.addEventListener("change", event => {
      if (event.target.matches("[data-arena-page-size]")) {
        state.pageSize = Math.max(10, Math.min(100, Number(event.target.value) || 25));
        state.page = 1;
        load();
      }
      if (event.target.matches("[data-arena-min-fights]")) {
        state.minFights = Math.max(1, Math.min(100_000, Number(event.target.value) || 1));
        state.page = 1;
        load();
      }
    });
    load();
  }

  window.arenaUI = { render, renderProfile, mount, esc, number, percent };
})();