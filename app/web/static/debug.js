(() => {
  const $ = (selector, root = document) => root.querySelector(selector);
  const state = { timer: null };
  const escapeHtml = value => String(value ?? "").replace(/[&<>"']/g, char => ({ "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;" })[char]);
  const number = value => value === null || value === undefined ? "—" : new Intl.NumberFormat("ru-RU", { maximumFractionDigits:2 }).format(value);
  const date = value => { if (!value) return "—"; const parsed = new Date(value); return Number.isNaN(parsed.getTime()) ? String(value) : parsed.toLocaleString("ru-RU"); };
  const bytes = value => { const n = Number(value || 0); if (n < 1024) return `${number(n)} Б`; if (n < 1048576) return `${number(n / 1024)} КБ`; return `${number(n / 1048576)} МБ`; };
  async function api(path, options = {}) {
    const response = await fetch(path, { credentials:"same-origin", cache:"no-store", headers:{ Accept:"application/json", ...(options.body ? {"Content-Type":"application/json"} : {}) }, ...options });
    if (!response.ok) { const data = await response.json().catch(() => ({})); const error = new Error(data.detail || `HTTP ${response.status}`); error.status = response.status; throw error; }
    return response.json();
  }
  function showLogin() { $("#locked").hidden = false; $("#dashboard").hidden = true; clearInterval(state.timer); }
  function showDashboard() { $("#locked").hidden = true; $("#dashboard").hidden = false; }
  function renderServer(server) {
    const cards = [["Версия приложения",server.version,`Python ${server.python}`],["Git commit",server.commit,`PID ${server.pid}`],["Последний запуск",date(server.started_at),`Работает ${number(server.uptime_seconds)} сек.`],["Uptime",`${number((server.uptime_seconds || 0)/3600)} ч`,"С начала текущего процесса"]];
    $("#server-cards").innerHTML = cards.map(([title,value,note]) => `<div class="card"><span>${escapeHtml(title)}</span><strong>${escapeHtml(value)}</strong><small>${escapeHtml(note)}</small></div>`).join("");
  }
  function renderModules(modules) {
    $("#modules").innerHTML = modules.map(module => {
      const status = !module.enabled ? ["Выключен","off"] : module.has_issue ? ["Ошибка","bad"] : ["Работает","good"];
      const db = module.database;
      return `<article class="module-card"><div class="module-card-head"><h3>${escapeHtml(module.name || module.id)}</h3><span class="status ${status[1]}">${status[0]}</span></div><p>${escapeHtml(module.description || "")}</p><div class="meta-grid"><div>Последний успех<b>${escapeHtml(date(module.last_success_at))}</b></div><div>Текущий статус цикла<b>${escapeHtml(module.last_run?.status || "ожидание")}</b></div><div>Последний запуск<b>${escapeHtml(date(module.last_run?.started_at))}</b></div><div>Интервал<b>${module.interval_seconds ? `${number(module.interval_seconds)} сек.` : "—"}</b></div><div>Длительность цикла<b>${module.last_run_duration_ms == null ? "—" : `${number(module.last_run_duration_ms)} мс`}</b></div><div>Последняя ошибка<b>${escapeHtml(module.last_error || "нет")}</b></div><div>Файл БД<b>${escapeHtml(db ? bytes(db.size_bytes) : "не открыт")}</b></div><div>Таблиц<b>${db ? number(db.table_count) : "—"}</b></div></div></article>`;
    }).join("") || '<div class="empty">Модули не зарегистрированы.</div>';
  }
  async function loadArenaCursor() {
    try {
      const data = await api("/api/debug/arena");
      const nextId = Number(data.next_fight_id);
      $("#arena-control").hidden = false;
      $("#arena-cursor-current").textContent = `Следующий ID: ${number(nextId)}`;
      const input = $("#arena-cursor-input");
      if (document.activeElement !== input) input.value = String(nextId);
      const lastScan = data.last_scan_at ? `Последняя проверка: ${date(data.last_scan_at)}.` : "Проверок ещё не было.";
      $("#arena-cursor-status").textContent = `${lastScan} Проверка идёт подряд до первого отсутствующего боя или ошибки.`;
    } catch (error) {
      if (error.status === 404) {
        $("#arena-control").hidden = true;
      } else {
        $("#arena-cursor-status").textContent = `Не удалось загрузить состояние арены: ${error.message}`;
      }
    }
  }
  function renderDatabases(data) {
    const rows = [["Общая база",data.core],...(data.modules || []).map(module => [module.name || module.id,module.database])];
    $("#databases").innerHTML = `<div class="table-wrap"><table><thead><tr><th>База</th><th>Размер файлов</th><th>Логический размер</th><th>Таблицы</th><th>Файлы</th></tr></thead><tbody>${rows.map(([name,db]) => `<tr><td>${escapeHtml(name)}</td><td>${escapeHtml(bytes(db?.size_bytes))}</td><td>${escapeHtml(bytes(db?.logical_size_bytes))}</td><td>${escapeHtml((db?.tables || []).join(", ") || "—")}</td><td>${escapeHtml((db?.files || []).map(file => `${file.name} (${bytes(file.size_bytes)})`).join("; ") || "нет")}</td></tr>`).join("")}</tbody></table></div>`;
  }
  function table(headers, rows) { if (!rows?.length) return '<div class="empty">Пока нет данных.</div>'; return `<div class="table-wrap"><table><thead><tr>${headers.map(x => `<th>${escapeHtml(x)}</th>`).join("")}</tr></thead><tbody>${rows.map(row => `<tr>${row.map(cell => `<td>${escapeHtml(cell)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`; }
  function renderRequestLatencyChart(points) {
    const rows = Array.isArray(points) ? points : [];
    const values = rows.map((row, index) => ({
      index,
      average: row.average_duration_ms == null ? null : Math.max(0, Number(row.average_duration_ms) || 0),
      count: Number(row.requests) || 0,
      at: row.at,
    }));
    const actual = values.filter(point => point.average !== null);
    if (!actual.length) {
      $("#request-latency-chart").innerHTML = '<div class="empty">Пока недостаточно запросов для построения графика.</div>';
      return;
    }
    const max = Math.max(5, ...actual.map(point => point.average));
    const width = 900, height = 190, left = 48, right = 14, top = 14, bottom = 34;
    const plotWidth = width - left - right, plotHeight = height - top - bottom;
    const x = index => left + (values.length <= 1 ? 0 : index * plotWidth / (values.length - 1));
    const y = value => top + (1 - value / max) * plotHeight;
    const segments = [];
    let segment = [];
    for (const point of values) {
      if (point.average === null) {
        if (segment.length) segments.push(segment);
        segment = [];
      } else {
        segment.push(point);
      }
    }
    if (segment.length) segments.push(segment);
    const lines = segments.map(group =>
      group.map(point => `${x(point.index).toFixed(1)},${y(point.average).toFixed(1)}`).join(" ")
    ).filter(Boolean).map(pointsText => `<polyline class="request-latency-line" points="${pointsText}"/>`).join("");
    const dots = actual.map(point => {
      const stamp = new Date(point.at);
      const label = Number.isNaN(stamp.getTime()) ? String(point.at || "") : stamp.toLocaleString("ru-RU");
      return `<circle class="request-latency-dot" cx="${x(point.index).toFixed(1)}" cy="${y(point.average).toFixed(1)}" r="3.2"><title>${escapeHtml(label)} · ${number(point.average)} мс · ${number(point.count)} запросов</title></circle>`;
    }).join("");
    const grid = [0, 0.5, 1].map(part => {
      const gy = top + part * plotHeight;
      return `<line x1="${left}" y1="${gy}" x2="${width-right}" y2="${gy}" class="perf-grid"/><text x="${left-9}" y="${gy+4}" text-anchor="end" class="perf-axis">${number(Math.round(max * (1-part)))} мс</text>`;
    }).join("");
    const timeLabel = value => {
      const stamp = new Date(value);
      return Number.isNaN(stamp.getTime()) ? "—" : stamp.toLocaleTimeString("ru-RU", {hour:"2-digit",minute:"2-digit"});
    };
    const first = rows[0]?.at, last = rows[rows.length - 1]?.at;
    $("#request-latency-chart").innerHTML = `<div class="perf-chart-scroll"><svg viewBox="0 0 ${width} ${height}" role="img" aria-label="Среднее время ответа по минутам за последний час">
      ${grid}${lines}${dots}
      <text x="${left}" y="${height-7}" class="perf-axis">${escapeHtml(timeLabel(first))}</text>
      <text x="${width-right}" y="${height-7}" text-anchor="end" class="perf-axis">${escapeHtml(timeLabel(last))}</text>
    </svg></div>`;
  }

  function renderRequests(requests) {
    const latency = requests.latency || {};
    const fmt = value => value == null ? "—" : `${number(value)} мс`;
    const summary = [
      ["Всего запросов", number(requests.total_requests)],
      ["2xx", number(requests.by_status?.["2xx"] || 0)],
      ["4xx / 5xx", number((requests.by_status?.["4xx"] || 0) + (requests.by_status?.["5xx"] || 0))],
      ["Среднее за выборку", fmt(latency.window_average_duration_ms)],
      ["P50", fmt(latency.p50_duration_ms)],
      ["P95", fmt(latency.p95_duration_ms)],
      ["Максимум за выборку", fmt(latency.window_max_duration_ms)],
      ["Среднее с запуска", fmt(latency.average_since_start_ms ?? requests.average_since_start_ms)],
      ["Максимум с запуска", fmt(latency.max_since_start_duration_ms)],
      ["Запросов в выборке", `${number(latency.sample_count || 0)} / ${number(latency.sample_limit || 0)}`],
      ["Время работы", `${number(requests.uptime_seconds || 0)} сек.`],
    ];
    $("#request-summary").innerHTML = summary.map(([label,value]) =>
      `<div class="card"><span>${escapeHtml(label)}</span><strong>${escapeHtml(value)}</strong></div>`
    ).join("");
    renderRequestLatencyChart(requests.latency_timeline);
    $("#request-routes").innerHTML = table(
      ["Маршрут","Запросы","Ошибки","В выборке","Среднее за всё время","Среднее за выборку","P50","P95","Максимум за всё время","Максимум за выборку"],
      (requests.routes || []).map(row => [
        row.route, number(row.requests), number(row.errors), number(row.window_sample_count),
        fmt(row.average_duration_ms), fmt(row.window_average_duration_ms),
        fmt(row.p50_duration_ms), fmt(row.p95_duration_ms), fmt(row.max_duration_ms), fmt(row.window_max_duration_ms),
      ])
    );
    $("#request-recent").innerHTML = table(
      ["Время","Метод","Маршрут","Код","Длительность"],
      (requests.recent || []).slice(0,40).map(row => [date(row.at),row.method,row.route,number(row.status),fmt(row.duration_ms)])
    );
  }
  function renderPerformance(performance) {
    const modules = performance.modules || {};
    const loop = performance.event_loop || {};
    const fmt = value => value == null ? "—" : `${number(value)} мс`;
    const summary = [
      ["Средний lag", fmt(loop.avg_ms)],
      ["P95 lag", fmt(loop.p95_ms)],
      ["Максимум lag", fmt(loop.max_ms)],
      ["Пики ≥ 50 мс", number(loop.over_50_ms || 0)],
      ["Пики ≥ 100 мс", number(loop.over_100_ms || 0)],
      ["Окно измерений", `${number(loop.window_seconds || 0)} сек.`],
    ];
    $("#event-loop-summary").innerHTML = summary.map(([label, value]) =>
      `<div class="card"><span>${escapeHtml(label)}</span><strong>${escapeHtml(value)}</strong></div>`
    ).join("");

    const samples = loop.samples || [];
    if (!samples.length) {
      $("#event-loop-chart").innerHTML = '<div class="empty">Монитор event loop ещё не собрал измерения.</div>';
    } else {
      const values = samples.map(item => Math.max(0, Number(item.lag_ms) || 0));
      const max = Math.max(5, ...values);
      const width = 900, height = 170, left = 44, right = 12, top = 12, bottom = 28;
      const plotWidth = width - left - right, plotHeight = height - top - bottom;
      const points = values.map((value, index) => {
        const x = left + (values.length <= 1 ? 0 : index * plotWidth / (values.length - 1));
        const y = top + (1 - value / max) * plotHeight;
        return `${x.toFixed(1)},${y.toFixed(1)}`;
      }).join(" ");
      const grid = [0, 0.5, 1].map(part => {
        const y = top + part * plotHeight;
        return `<line x1="${left}" y1="${y}" x2="${width-right}" y2="${y}" class="perf-grid"/><text x="${left-8}" y="${y+4}" text-anchor="end" class="perf-axis">${number(Math.round(max * (1-part)))} ms</text>`;
      }).join("");
      const first = date(samples[0].at);
      const last = date(samples[samples.length - 1].at);
      $("#event-loop-chart").innerHTML = `<div class="perf-chart-scroll"><svg viewBox="0 0 ${width} ${height}" role="img" aria-label="Задержка event loop за последнее окно">
        ${grid}<polyline class="perf-line" points="${points}"/>
        <text x="${left}" y="${height-6}" class="perf-axis">${escapeHtml(first)}</text>
        <text x="${width-right}" y="${height-6}" text-anchor="end" class="perf-axis">${escapeHtml(last)}</text>
      </svg></div>`;
    }

    const moduleRows = Object.entries(modules).map(([id, item]) => {
      const last = item.last || {};
      const phases = item.phases || {};
      const pair = (name) => last.kind === "sse_event" && name === "http_ms" ? "— (SSE)"
        : last.kind === "view" && name === "http_ms" ? "— (запрос сайта)"
        : `${fmt(last[name])} / ${fmt(phases[name]?.avg_ms)}`;
      return [
        id, `${last.kind || "—"} · ${last.status || "—"}`,
        pair("http_ms"), pair("parse_ms"), pair("db_ms"), pair("processing_ms"),
        pair("total_ms"), fmt(phases.total_ms?.p95_ms), fmt(phases.total_ms?.max_ms),
        number(item.cycles_total || 0),
      ];
    });
    $("#collector-performance").innerHTML = table(
      ["Модуль", "Тип / статус", "HTTP послед. / ср.", "JSON послед. / ср.", "SQLite послед. / ср.",
       "Python послед. / ср.", "Всего послед. / ср.", "P95 всего", "Макс. всего", "Циклов"],
      moduleRows
    );

    // Шаги внутри цикла/запроса: «всего» — полное время шага, «SQLite» — доля блокирующих операций БД.
    const stepRows = [];
    Object.entries(modules).forEach(([id, item]) => {
      Object.entries(item.steps || {}).forEach(([name, step]) => {
        const last = step.last;
        const pairStep = (value, db) => `${fmt(value)} / ${fmt(db)}`;
        stepRows.push({
          sort: step.total_ms?.avg_ms ?? 0,
          cells: [
            id, name,
            last ? pairStep(last.total_ms, last.db_ms) : "—",
            pairStep(step.total_ms?.avg_ms, step.db_ms?.avg_ms),
            fmt(step.total_ms?.p95_ms), fmt(step.total_ms?.max_ms),
            number(step.calls_avg || 0), number(step.cycles || 0),
          ],
        });
      });
    });
    stepRows.sort((a, b) => b.sort - a.sort);
    $("#collector-steps").innerHTML = table(
      ["Модуль", "Шаг", "Последний: всего / SQLite", "Среднее: всего / SQLite", "P95 всего", "Макс. всего",
       "Вызовов за цикл", "Циклов с шагом"],
      stepRows.map(row => row.cells)
    );

    const recentRows = (performance.recent_cycles || []).slice(0, 40).map(item => [
      date(item.at), item.module, item.kind, item.status,
      item.kind === "sse_event" ? "— (SSE)" : fmt(item.http_ms), fmt(item.parse_ms), fmt(item.db_ms),
      fmt(item.processing_ms), fmt(item.total_ms),
    ]);
    $("#collector-recent").innerHTML = table(
      ["Время", "Модуль", "Тип", "Статус", "HTTP", "JSON", "SQLite", "Python", "Всего"],
      recentRows
    );
  }
  async function loadLogs() {
    try { const data = await api(`/api/debug/logs?limit=${encodeURIComponent($("#log-limit").value)}`); $("#logs").innerHTML = (data.files || []).map((file,index) => `<details class="log-file" ${index === 0 ? "open" : ""}><summary>${escapeHtml(file.name)} · ${escapeHtml(bytes(file.size_bytes))} · ${escapeHtml(date(file.modified_at))}</summary><div class="log-lines"><pre>${escapeHtml((file.lines || []).join("\n") || "Файл пуст.")}</pre></div></details>`).join("") || '<div class="empty">Файлы логов пока не созданы.</div>'; }
    catch (error) { $("#logs").innerHTML = `<div class="empty">${escapeHtml(error.message)}</div>`; }
  }
  async function loadOverview() {
    try { const data = await api("/api/debug/overview"); renderServer(data.server); renderModules(data.modules || []); renderDatabases(data.databases || {}); renderRequests(data.requests || {}); renderPerformance(data.performance || {}); $("#updated").textContent = `Обновлено: ${date(data.generated_at)}`; $("#load-error").textContent = ""; return true; }
    catch (error) { if (error.status === 401 || error.status === 404) showLogin(); else $("#load-error").textContent = error.message; return false; }
  }
  async function startDashboard() { showDashboard(); const ok = await loadOverview(); if (!ok) return; await loadLogs(); await loadArenaCursor(); clearInterval(state.timer); state.timer = setInterval(async () => { await loadOverview(); await loadArenaCursor(); if (!$("#tab-logs").hidden) await loadLogs(); },10000); }
  $("#arena-cursor-form").addEventListener("submit", async event => {
    event.preventDefault();
    const input = $("#arena-cursor-input");
    const fightId = Number(input.value);
    const status = $("#arena-cursor-status");
    if (!Number.isSafeInteger(fightId) || fightId < 1 || fightId > 2147483647) {
      status.textContent = "Введите целый ID от 1 до 2147483647.";
      return;
    }
    const button = $("#arena-cursor-submit");
    button.disabled = true;
    try {
      const data = await api("/api/debug/arena/cursor", {
        method: "POST",
        body: JSON.stringify({fight_id: fightId}),
      });
      input.value = String(data.next_fight_id);
      $("#arena-cursor-current").textContent = `Следующий ID: ${number(data.next_fight_id)}`;
      status.textContent = `Позиция сохранена. Следующий цикл начнётся с ID ${number(data.next_fight_id)}.`;
    } catch (error) {
      status.textContent = `Не удалось изменить ID: ${error.message}`;
    } finally {
      button.disabled = false;
    }
  });
  $("#login-form").addEventListener("submit",async event => { event.preventDefault(); $("#login-error").textContent = ""; try { await api("/api/debug/login",{method:"POST",body:JSON.stringify({password:$("#password").value})}); $("#password").value = ""; await startDashboard(); } catch(error) { $("#login-error").textContent = error.message; } });
  $("#refresh").addEventListener("click",async () => { await loadOverview(); await loadArenaCursor(); if (!$("#tab-logs").hidden) await loadLogs(); });
  $("#logs-refresh").addEventListener("click",loadLogs);
  $("#logout").addEventListener("click",async () => { await api("/api/debug/logout",{method:"POST"}).catch(() => {}); showLogin(); });
  document.querySelectorAll("[data-tab]").forEach(button => button.addEventListener("click",() => { document.querySelectorAll("[data-tab]").forEach(item => item.classList.toggle("active",item === button)); document.querySelectorAll(".tab-panel").forEach(panel => {panel.hidden = panel.id !== `tab-${button.dataset.tab}`;}); if (button.dataset.tab === "logs") loadLogs(); }));
  api("/api/debug/session").then(data => { if (data.authenticated) startDashboard(); else showLogin(); }).catch(() => showLogin());
})();
