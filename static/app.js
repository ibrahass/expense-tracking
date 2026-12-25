"use strict";

const GROUP_LABELS = {
  income: "مداخيل",
  expense: "مصاريف",
};

const CHART_PALETTE = [
  "#0f766e", "#d97706", "#4f46e5", "#0369a1", "#15803d",
  "#dc2626", "#7c3aed", "#0891b2", "#be185d", "#65a30d",
];

const CHART_PALETTE_DARK = [
  "#2dd4bf", "#f59e0b", "#a5b4fc", "#38bdf8", "#4ade80",
  "#f87171", "#c084fc", "#22d3ee", "#f472b6", "#a3e635",
];

const state = {
  activeTab: "dashboard",
  chartPeriod: "month",
  activeCurrency: "",
  usedCurrencies: [],
  currencies: [],
  currencyMap: {},
  todayDate: "",
  theme: "light",
  accounts: [],
  categories: [],
  settings: { weekly_budget: 0, weekly_budget_str: "0", default_currency: "MAD" },
  dashboard: null,
  transactions: [],
  txSummary: { count: 0, by_currency: [] },
  backups: [],
  txModalType: "expense",
  confirmCallback: null,
  searchTimer: null,
  toastTimer: null,
};

const SVG_NS = "http://www.w3.org/2000/svg";

function $(id) {
  return document.getElementById(id);
}

function clearEl(el) {
  while (el.firstChild) {
    el.removeChild(el.firstChild);
  }
}

function makeEl(tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text !== undefined && text !== null) el.textContent = String(text);
  return el;
}

function makeSvg(tag, attrs) {
  const el = document.createElementNS(SVG_NS, tag);
  if (attrs) {
    Object.keys(attrs).forEach((key) => {
      el.setAttribute(key, String(attrs[key]));
    });
  }
  return el;
}

function getCurrencyInfo(code) {
  const key = String(code || state.settings.default_currency || "").trim().toUpperCase();
  return state.currencyMap[key] || { code: key || "MAD", symbol: key || "MAD", decimals: 2, name_ar: key, name_en: key };
}

function resolveCurrencyCode(rawInput) {
  const text = String(rawInput || "").trim();
  if (!text) return "";
  const upper = text.toUpperCase();
  if (state.currencyMap[upper]) return upper;
  const firstToken = upper.split(" ")[0].split("-")[0].trim();
  if (firstToken.length === 3 && state.currencyMap[firstToken]) return firstToken;
  const lower = text.toLowerCase();
  for (const c of state.currencies) {
    if (c.name_ar.toLowerCase() === lower || c.name_en.toLowerCase() === lower) {
      return c.code;
    }
  }
  return upper;
}

function formatNumber(value, currencyCode) {
  const info = getCurrencyInfo(currencyCode);
  const num = Number(value) || 0;
  return num.toLocaleString("en-US", {
    minimumFractionDigits: info.decimals,
    maximumFractionDigits: info.decimals,
  });
}

function formatMoney(value, currencyCode) {
  const info = getCurrencyInfo(currencyCode);
  return `${formatNumber(value, info.code)} ${info.symbol}`;
}

function localTodayISO() {
  const d = new Date();
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

function getLastUsedCurrency() {
  try {
    const saved = localStorage.getItem("daily_expenses_last_currency");
    if (saved && state.currencyMap[saved]) return saved;
  } catch {
  }
  return state.settings.default_currency || "MAD";
}

function saveLastUsedCurrency(code) {
  try {
    if (code && state.currencyMap[code]) {
      localStorage.setItem("daily_expenses_last_currency", code);
    }
  } catch {
  }
}

function showToast(message, isError = false) {
  const toast = $("toast");
  toast.textContent = message;
  toast.classList.toggle("is-error", Boolean(isError));
  toast.classList.remove("hidden");
  if (state.toastTimer) clearTimeout(state.toastTimer);
  state.toastTimer = setTimeout(() => {
    toast.classList.add("hidden");
  }, 3200);
}

function setFormError(elId, message) {
  const el = $(elId);
  if (!message) {
    el.textContent = "";
    el.classList.add("hidden");
  } else {
    el.textContent = message;
    el.classList.remove("hidden");
  }
}

function activePalette() {
  return state.theme === "dark" ? CHART_PALETTE_DARK : CHART_PALETTE;
}

async function apiRequest(url, options = {}) {
  const fetchOptions = { method: options.method || "GET", headers: {} };
  if (options.body !== undefined) {
    fetchOptions.headers["Content-Type"] = "application/json";
    fetchOptions.body = JSON.stringify(options.body);
  }
  const response = await fetch(url, fetchOptions);
  let data = null;
  try {
    data = await response.json();
  } catch {
    data = null;
  }
  if (!response.ok) {
    throw new Error((data && data.error) || `خطأ في الطلب (${response.status})`);
  }
  return data;
}

/* ========== إدارة المظهر (ليلي / نهاري) ========== */

function applyTheme(theme) {
  const valid = theme === "dark" ? "dark" : "light";
  state.theme = valid;
  document.documentElement.setAttribute("data-theme", valid);
  $("icon-moon").classList.toggle("hidden", valid === "dark");
  $("icon-sun").classList.toggle("hidden", valid !== "dark");
  try {
    localStorage.setItem("daily_expenses_theme", valid);
  } catch {
  }
  document.querySelectorAll("[data-set-theme]").forEach((btn) => {
    btn.classList.toggle("btn-primary", btn.dataset.setTheme === valid);
    btn.classList.toggle("btn-secondary", btn.dataset.setTheme !== valid);
  });
  if (state.dashboard) {
    renderDonutChart(state.dashboard.charts);
    renderDailyBarChart(state.dashboard.charts.daily_14, state.dashboard.active_currency);
  }
}

async function toggleTheme(targetTheme) {
  const next = targetTheme || (state.theme === "dark" ? "light" : "dark");
  applyTheme(next);
  try {
    await apiRequest("/api/settings", { method: "PUT", body: { theme: next } });
  } catch (err) {
    showToast(err.message, true);
  }
}

function switchTab(tabName) {
  state.activeTab = tabName;
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.classList.toggle("is-active", btn.dataset.tab === tabName);
  });
  document.querySelectorAll(".tab-panel").forEach((panel) => {
    panel.classList.toggle("is-active", panel.id === `tab-${tabName}`);
  });
  if (tabName === "ledger") {
    loadTransactions();
  } else if (tabName === "settings") {
    loadBackups();
  } else if (tabName === "manage") {
    renderManageSection();
  }
}

function openModal(id) {
  $(id).classList.remove("hidden");
}

function closeModal(id) {
  $(id).classList.add("hidden");
}

function askConfirm(title, message, onConfirm) {
  $("modal-confirm-title").textContent = title;
  $("confirm-message").textContent = message;
  state.confirmCallback = onConfirm;
  openModal("modal-confirm");
}

function populateCurrenciesDatalist() {
  const dl = $("currencies-datalist");
  clearEl(dl);
  state.currencies.forEach((c) => {
    const opt = document.createElement("option");
    opt.value = c.code;
    opt.label = `${c.code} — ${c.name_ar} (${c.name_en})`;
    dl.appendChild(opt);
  });
}

function populateAccountsDatalist() {
  const dl = $("accounts-datalist");
  clearEl(dl);
  state.accounts.forEach((acc) => {
    const opt = document.createElement("option");
    opt.value = acc.name;
    dl.appendChild(opt);
  });
}

function populateCategoriesDatalist(txType) {
  const dl = $("categories-datalist");
  clearEl(dl);
  const target = txType === "income" ? "income" : "expense";
  state.categories
    .filter((c) => c.group_type === target)
    .forEach((cat) => {
      const opt = document.createElement("option");
      opt.value = cat.name;
      dl.appendChild(opt);
    });
}

async function loadAllData() {
  const curParam = state.activeCurrency ? `&currency=${encodeURIComponent(state.activeCurrency)}` : "";
  const [currenciesRes, dash, catData, backupData] = await Promise.all([
    apiRequest("/currencies.json"),
    apiRequest(`/api/dashboard?chart_period=${encodeURIComponent(state.chartPeriod)}${curParam}`),
    apiRequest("/api/categories"),
    apiRequest("/api/backups"),
  ]);

  if (Array.isArray(currenciesRes)) {
    state.currencies = currenciesRes;
    state.currencyMap = {};
    currenciesRes.forEach((c) => {
      state.currencyMap[c.code] = c;
    });
    populateCurrenciesDatalist();
  }

  state.dashboard = dash;
  state.activeCurrency = dash.active_currency;
  state.usedCurrencies = dash.used_currencies || [];
  state.todayDate = dash.today_date || localTodayISO();
  state.settings = dash.settings;
  state.accounts = dash.accounts;
  state.categories = catData.categories;
  state.backups = backupData.backups;

  if (dash.settings.theme) {
    applyTheme(dash.settings.theme);
  }

  populateAccountsDatalist();
  populateFilterAccountSelect();
  populateFilterCurrencySelect();
  renderDashboard();
  renderManageSection();
  renderSettingsSection();
  renderBackupsList();
}

async function refreshAfterMutation() {
  const curParam = state.activeCurrency ? `&currency=${encodeURIComponent(state.activeCurrency)}` : "";
  const [dash, catData] = await Promise.all([
    apiRequest(`/api/dashboard?chart_period=${encodeURIComponent(state.chartPeriod)}${curParam}`),
    apiRequest("/api/categories"),
  ]);
  state.dashboard = dash;
  state.activeCurrency = dash.active_currency;
  state.usedCurrencies = dash.used_currencies || [];
  state.settings = dash.settings;
  state.accounts = dash.accounts;
  state.categories = catData.categories;

  populateAccountsDatalist();
  populateFilterAccountSelect();
  populateFilterCurrencySelect();
  renderDashboard();
  renderManageSection();
  renderSettingsSection();

  if (state.activeTab === "ledger") {
    await loadTransactions();
  }
}

function renderCurrencySwitcher() {
  const bar = $("dash-currency-bar");
  const pills = $("dash-currency-pills");
  clearEl(pills);

  if (state.usedCurrencies.length <= 1) {
    bar.classList.add("hidden");
    return;
  }

  bar.classList.remove("hidden");
  state.usedCurrencies.forEach((code) => {
    const btn = makeEl("button", `pill-btn${code === state.activeCurrency ? " is-active" : ""}`, code);
    btn.type = "button";
    btn.addEventListener("click", async () => {
      state.activeCurrency = code;
      await refreshAfterMutation();
    });
    pills.appendChild(btn);
  });
}

function renderDashboard() {
  const d = state.dashboard;
  if (!d) return;
  const cur = d.active_currency;

  renderCurrencySwitcher();

  // الصف الأول: 4 بطاقات KPI مدمجة (لعملة واحدة فقط بدون دمج)
  const netLabel =
    d.month.savings_rate_pct === null
      ? "الصافي (الادخار: —)"
      : `الصافي (الادخار: ${d.month.savings_rate_pct}%)`;
  $("kpi-net-label").textContent = netLabel;

  const monthNetEl = $("kpi-month-net");
  const sign = d.month.net >= 0 ? "+" : "-";
  monthNetEl.textContent = `${sign}${formatMoney(Math.abs(d.month.net), cur)}`;
  monthNetEl.className = `kpi-value num ${d.month.net >= 0 ? "text-income" : "text-expense"}`;

  $("kpi-month-expense").textContent = formatMoney(d.month.expense, cur);
  $("kpi-month-income").textContent = formatMoney(d.month.income, cur);
  $("total-available").textContent = formatMoney(d.account_totals.available_spending, cur);

  // الصف الثالث (يمين): الحسابات ذات الرصيد غير الصفري فقط
  const accList = $("dashboard-accounts-grid");
  clearEl(accList);
  const nonZeroAccounts = d.accounts.filter((acc) =>
    (acc.balances || []).some((b) => b.balance !== 0)
  );
  if (!nonZeroAccounts.length) {
    accList.appendChild(makeEl("p", "muted small", "لا توجد أرصدة بعد."));
  } else {
    nonZeroAccounts.forEach((acc) => {
      const nonZeroBals = (acc.balances || []).filter((b) => b.balance !== 0);
      const btn = makeEl("button", "account-row-btn");
      btn.type = "button";
      btn.appendChild(makeEl("span", "account-row-name", acc.name));

      const balWrap = makeEl("div", "multi-balance-cell");
      nonZeroBals.forEach((b) => {
        balWrap.appendChild(
          makeEl(
            "span",
            `account-row-balance num${b.balance < 0 ? " text-danger" : ""}`,
            formatMoney(b.balance, b.currency)
          )
        );
      });
      btn.appendChild(balWrap);

      btn.addEventListener("click", () => {
        $("filter-account").value = String(acc.id);
        $("filter-period").value = "all";
        toggleCustomDateFields();
        switchTab("ledger");
      });
      accList.appendChild(btn);
    });
  }

  // أزرار فترة الرسم البياني
  document.querySelectorAll("[data-chart-period]").forEach((btn) => {
    btn.classList.toggle("is-active", btn.dataset.chartPeriod === d.charts.period);
  });

  // الرسوم البيانية
  renderDonutChart(d.charts);
  renderDailyBarChart(d.charts.daily_14, cur);

  // أحدث العمليات (كل عملية بعملتها الأصلية)
  renderRecentTransactions(d.recent_transactions);
}

function renderDonutChart(charts) {
  const svg = $("svg-donut");
  clearEl(svg);
  const cur = charts.currency;
  const info = getCurrencyInfo(cur);
  $("donut-total").textContent = formatNumber(charts.total_expense, cur);
  $("donut-currency").textContent = info.symbol;

  const cx = 110;
  const cy = 110;
  const r = 80;
  const circumference = 2 * Math.PI * r;
  const palette = activePalette();

  svg.appendChild(
    makeSvg("circle", {
      cx,
      cy,
      r,
      fill: "none",
      stroke: state.theme === "dark" ? "#263340" : "#e6ece7",
      "stroke-width": 26,
    })
  );

  const items = (charts.by_category || []).filter((item) => item.total > 0);

  if (charts.total_expense > 0 && items.length > 0) {
    let offset = 0;
    items.forEach((item, idx) => {
      const fraction = item.total / charts.total_expense;
      const segLen = fraction * circumference;
      const color = palette[idx % palette.length];
      const seg = makeSvg("circle", {
        cx,
        cy,
        r,
        fill: "none",
        stroke: color,
        "stroke-width": 26,
        "stroke-dasharray": `${Math.max(1, segLen - 1.5)} ${circumference}`,
        "stroke-dashoffset": String(-offset),
        transform: `rotate(-90 ${cx} ${cy})`,
      });
      const title = makeSvg("title");
      title.textContent = `${item.name}: ${formatMoney(item.total, cur)} (${item.pct}%)`;
      seg.appendChild(title);
      svg.appendChild(seg);
      offset += segLen;
    });
  }

  const legend = $("group-legend");
  clearEl(legend);
  if (!items.length) {
    legend.appendChild(makeEl("span", "muted small", "لا توجد مصاريف مسجّلة في هذه الفترة."));
  } else {
    items.forEach((item, idx) => {
      const wrap = makeEl("span", "legend-inline-item");
      const dot = makeEl("i", "dot");
      dot.style.backgroundColor = palette[idx % palette.length];
      wrap.appendChild(dot);
      wrap.appendChild(
        makeEl("span", "", `${item.name}: ${formatMoney(item.total, cur)} (${item.pct}% · ${item.tx_count} عملية)`)
      );
      legend.appendChild(wrap);
    });
  }
}

function renderDailyBarChart(days, currencyCode) {
  const svg = $("svg-daily-bars");
  const tooltip = $("bar-tooltip");
  clearEl(svg);
  tooltip.classList.add("hidden");

  const width = 560;
  const height = 235;
  const padLeft = 18;
  const padRight = 50;
  const padTop = 16;
  const padBottom = 38;
  const plotW = width - padLeft - padRight;
  const plotH = height - padTop - padBottom;

  const maxExpense = Math.max(0, ...days.map((d) => d.expense));
  const rawMax = Math.max(maxExpense, 50);
  const niceMax = Math.ceil(rawMax / 50) * 50;

  const gridColor = state.theme === "dark" ? "#263340" : "#e3e8e4";
  const axisColor = state.theme === "dark" ? "#3b4c5d" : "#cbd5ce";
  const regularColor = state.theme === "dark" ? "#2dd4bf" : "#0f766e";

  const steps = 4;
  for (let i = 0; i <= steps; i++) {
    const val = (niceMax / steps) * i;
    const y = padTop + plotH - (val / niceMax) * plotH;
    svg.appendChild(
      makeSvg("line", {
        x1: padLeft,
        y1: y,
        x2: width - padRight,
        y2: y,
        stroke: i === 0 ? axisColor : gridColor,
        "stroke-width": i === 0 ? 1.5 : 1,
      })
    );
    const lbl = makeSvg("text", {
      x: width - padRight + 6,
      y: y + 4,
      "font-size": 10.5,
      "text-anchor": "start",
      direction: "ltr",
    });
    lbl.textContent = String(Math.round(val));
    svg.appendChild(lbl);
  }

  const slotW = plotW / days.length;
  const barW = Math.max(12, slotW - 10);

  function showTip(day) {
    clearEl(tooltip);
    tooltip.appendChild(makeEl("strong", "num", day.date));
    tooltip.appendChild(makeEl("div", "text-expense", `المصاريف: ${formatMoney(day.expense, currencyCode)}`));
    if (day.income > 0) {
      tooltip.appendChild(makeEl("div", "text-income", `المداخيل: ${formatMoney(day.income, currencyCode)}`));
    }
    tooltip.classList.remove("hidden");
  }

  days.forEach((day, idx) => {
    const gx = padLeft + idx * slotW;
    const bx = gx + (slotW - barW) / 2;
    const g = makeSvg("g", { class: "bar-group", tabindex: "0" });

    g.appendChild(
      makeSvg("rect", {
        class: "bar-hit",
        x: gx + 1,
        y: padTop,
        width: slotW - 2,
        height: plotH,
        rx: 5,
        fill: "transparent",
      })
    );

    const barH = (day.expense / niceMax) * plotH;
    if (barH > 0) {
      g.appendChild(
        makeSvg("rect", {
          x: bx,
          y: padTop + plotH - barH,
          width: barW,
          height: barH,
          rx: 4,
          fill: regularColor,
        })
      );
    } else {
      g.appendChild(
        makeSvg("rect", {
          x: bx,
          y: padTop + plotH - 2,
          width: barW,
          height: 2,
          rx: 1,
          fill: axisColor,
          opacity: 0.65,
        })
      );
    }

    if (idx % 2 === 0 || day.is_today) {
      const label = makeSvg("text", {
        x: gx + slotW / 2,
        y: height - 16,
        "font-size": 10,
        "text-anchor": "middle",
        "font-weight": day.is_today ? "700" : "400",
      });
      label.textContent = day.is_today ? "اليوم" : day.label;
      g.appendChild(label);
    }

    g.addEventListener("mouseenter", () => showTip(day));
    g.addEventListener("focus", () => showTip(day));
    g.addEventListener("mouseleave", () => tooltip.classList.add("hidden"));
    g.addEventListener("blur", () => tooltip.classList.add("hidden"));
    svg.appendChild(g);
  });

  const total14 = days.reduce((s, d) => s + d.expense, 0);
  const avg14 = days.length ? total14 / days.length : 0;
  const maxDay = days.reduce((best, d) => (d.expense > best.expense ? d : best), days[0]);
  const footer = $("daily-chart-summary");
  clearEl(footer);
  footer.appendChild(makeEl("span", "", `مجموع 14 يومًا: ${formatMoney(total14, currencyCode)}`));
  footer.appendChild(makeEl("span", "", `المتوسط اليومي: ${formatMoney(avg14, currencyCode)}`));
  footer.appendChild(
    makeEl(
      "span",
      "",
      maxDay && maxDay.expense > 0
        ? `أعلى يوم: ${maxDay.label} (${formatMoney(maxDay.expense, currencyCode)})`
        : "أعلى يوم: —"
    )
  );
}

function typeBadgeClass(txType) {
  if (txType === "income") return "badge-income";
  if (txType === "expense") return "badge-expense";
  return "badge-transfer";
}

function formatSignedAmount(tx) {
  const formatted = formatMoney(tx.amount, tx.currency);
  if (tx.tx_type === "income") return `+${formatted}`;
  if (tx.tx_type === "expense") return `-${formatted}`;
  return `⇄ ${formatted}`;
}

function formatAccountCell(tx) {
  if (tx.tx_type === "transfer") {
    return `${tx.account_name} ← ${tx.to_account_name}`;
  }
  return tx.account_name;
}

function amountColorClass(txType) {
  if (txType === "income") return "text-income";
  if (txType === "expense") return "text-expense";
  return "text-transfer";
}

function renderRecentTransactions(items) {
  const tbody = $("recent-tx-tbody");
  clearEl(tbody);
  if (!items.length) {
    const tr = makeEl("tr");
    const td = makeEl("td", "empty-row", "لا توجد عمليات بعد. اضغط على «+ عملية جديدة» للبدء!");
    td.colSpan = 6;
    tr.appendChild(td);
    tbody.appendChild(tr);
    return;
  }

  items.forEach((tx) => {
    const tr = makeEl("tr");
    tr.appendChild(makeEl("td", "num", tx.tx_date));

    const tdType = makeEl("td");
    tdType.appendChild(makeEl("span", `badge ${typeBadgeClass(tx.tx_type)}`, tx.tx_type_label));
    tr.appendChild(tdType);

    tr.appendChild(makeEl("td", "", tx.category_name));
    tr.appendChild(makeEl("td", "", formatAccountCell(tx)));
    tr.appendChild(makeEl("td", "cell-note", tx.note || "—"));
    tr.appendChild(makeEl("td", `cell-amount num ${amountColorClass(tx.tx_type)}`, formatSignedAmount(tx)));
    tbody.appendChild(tr);
  });
}

function populateFilterAccountSelect() {
  const sel = $("filter-account");
  const current = sel.value;
  clearEl(sel);
  sel.appendChild(new Option("كل الحسابات", ""));
  state.accounts.forEach((acc) => {
    sel.appendChild(new Option(acc.name, String(acc.id)));
  });
  if (current && Array.from(sel.options).some((o) => o.value === current)) {
    sel.value = current;
  }
}

function populateFilterCurrencySelect() {
  const sel = $("filter-currency");
  const current = sel.value;
  clearEl(sel);
  sel.appendChild(new Option("كل العملات", ""));
  state.usedCurrencies.forEach((code) => {
    sel.appendChild(new Option(code, code));
  });
  if (current && Array.from(sel.options).some((o) => o.value === current)) {
    sel.value = current;
  }
}

function toggleCustomDateFields() {
  const isCustom = $("filter-period").value === "custom";
  $("custom-dates-row").classList.toggle("hidden", !isCustom);
}

function buildFilterQueryString() {
  const params = new URLSearchParams();
  const period = $("filter-period").value;
  if (period) params.set("period", period);
  if (period === "custom") {
    if ($("filter-date-from").value) params.set("date_from", $("filter-date-from").value);
    if ($("filter-date-to").value) params.set("date_to", $("filter-date-to").value);
  }
  const txType = $("filter-type").value;
  if (txType) params.set("tx_type", txType);
  const accId = $("filter-account").value;
  if (accId) params.set("account_id", accId);
  const grp = $("filter-group").value;
  if (grp) params.set("group_type", grp);
  const cur = $("filter-currency").value;
  if (cur) params.set("currency", cur);
  const search = $("filter-search").value.trim();
  if (search) params.set("search", search);
  return params.toString();
}

async function loadTransactions() {
  try {
    const qs = buildFilterQueryString();
    const data = await apiRequest(`/api/transactions${qs ? `?${qs}` : ""}`);
    state.transactions = data.transactions;
    state.txSummary = data.summary;
    renderLedgerTable();
  } catch (err) {
    showToast(err.message, true);
  }
}

function renderLedgerTable() {
  const stats = $("ledger-summary-stats");
  clearEl(stats);

  const cntSpan = makeEl("span", "", "النتائج: ");
  cntSpan.appendChild(makeEl("strong", "num", String(state.txSummary.count)));
  stats.appendChild(cntSpan);

  // عرض مجاميع كل عملة منفصلة بدون أي دمج
  (state.txSummary.by_currency || []).forEach((row) => {
    const c = row.currency;
    if (row.income > 0) {
      const sp = makeEl("span", "", `الدخل (${c}): `);
      sp.appendChild(makeEl("strong", "num text-income", formatMoney(row.income, c)));
      stats.appendChild(sp);
    }
    if (row.expense > 0) {
      const sp = makeEl("span", "", `المصاريف (${c}): `);
      sp.appendChild(makeEl("strong", "num text-expense", formatMoney(row.expense, c)));
      stats.appendChild(sp);
    }
    if (row.transfer > 0) {
      const sp = makeEl("span", "", `تحويلات (${c}): `);
      sp.appendChild(makeEl("strong", "num text-transfer", formatMoney(row.transfer, c)));
      stats.appendChild(sp);
    }
  });

  const tbody = $("ledger-tbody");
  clearEl(tbody);

  if (!state.transactions.length) {
    const tr = makeEl("tr");
    const td = makeEl("td", "empty-row", "لا توجد عمليات مطابقة للبحث أو الفلاتر الحالية.");
    td.colSpan = 8;
    tr.appendChild(td);
    tbody.appendChild(tr);
    return;
  }

  state.transactions.forEach((tx) => {
    const tr = makeEl("tr");
    tr.appendChild(makeEl("td", "num", tx.tx_date));

    const tdType = makeEl("td");
    tdType.appendChild(makeEl("span", `badge ${typeBadgeClass(tx.tx_type)}`, tx.tx_type_label));
    tr.appendChild(tdType);

    tr.appendChild(makeEl("td", "", tx.category_name));
    tr.appendChild(makeEl("td", "", formatAccountCell(tx)));
    tr.appendChild(makeEl("td", "num", tx.currency));
    tr.appendChild(makeEl("td", "cell-note", tx.note || "—"));
    tr.appendChild(makeEl("td", `cell-amount num ${amountColorClass(tx.tx_type)}`, formatSignedAmount(tx)));

    const tdAct = makeEl("td");
    const actWrap = makeEl("div", "cell-actions");
    const btnEdit = makeEl("button", "btn btn-sm btn-ghost", "تعديل");
    btnEdit.type = "button";
    btnEdit.addEventListener("click", () => openTxModal(tx));

    const btnDel = makeEl("button", "btn btn-sm btn-ghost-danger", "حذف");
    btnDel.type = "button";
    btnDel.addEventListener("click", () => {
      askConfirm(
        "تأكيد حذف العملية",
        `هل تريد حذف عملية «${tx.category_name}» بقيمة ${formatMoney(tx.amount, tx.currency)} بتاريخ ${tx.tx_date}؟`,
        async () => {
          try {
            await apiRequest(`/api/transactions/${tx.id}`, { method: "DELETE" });
            showToast("تم حذف العملية وتحديث الأرصدة.");
            await refreshAfterMutation();
          } catch (err) {
            showToast(err.message, true);
          }
        }
      );
    });

    actWrap.appendChild(btnEdit);
    actWrap.appendChild(btnDel);
    tdAct.appendChild(actWrap);
    tr.appendChild(tdAct);
    tbody.appendChild(tr);
  });
}

function setTxModalType(txType) {
  state.txModalType = txType;
  document.querySelectorAll(".type-btn").forEach((btn) => {
    btn.classList.toggle("is-active", btn.dataset.txType === txType);
  });

  const isTransfer = txType === "transfer";
  $("tx-account-label").textContent = isTransfer ? "من حساب" : txType === "income" ? "إلى حساب" : "الحساب";
  $("tx-to-account-wrap").classList.toggle("hidden", !isTransfer);
  $("tx-category-wrap").classList.toggle("hidden", isTransfer);
  $("tx-transfer-note").classList.toggle("hidden", !isTransfer);
  $("tx-to-account").required = isTransfer;
  $("tx-category").required = !isTransfer;

  if (!isTransfer) {
    populateCategoriesDatalist(txType);
  }
}

function openTxModal(existingTx = null) {
  setFormError("tx-error", "");
  populateAccountsDatalist();

  if (existingTx) {
    $("modal-tx-title").textContent = "تعديل العملية";
    $("btn-save-tx").textContent = "حفظ التعديلات";
    $("tx-id").value = String(existingTx.id);
    $("tx-amount").value = existingTx.amount_str;
    $("tx-currency").value = existingTx.currency;
    $("tx-date").value = existingTx.tx_date;
    $("tx-account").value = existingTx.account_name;
    $("tx-to-account").value = existingTx.to_account_name || "";
    $("tx-category").value = existingTx.tx_type === "transfer" ? "" : existingTx.category_name;
    $("tx-note").value = existingTx.note || "";
    setTxModalType(existingTx.tx_type);
  } else {
    $("modal-tx-title").textContent = "إضافة عملية جديدة";
    $("btn-save-tx").textContent = "حفظ العملية";
    $("tx-id").value = "";
    $("tx-amount").value = "";
    $("tx-currency").value = getLastUsedCurrency();
    $("tx-date").value = state.todayDate || localTodayISO();
    $("tx-account").value = "";
    $("tx-to-account").value = "";
    $("tx-category").value = "";
    $("tx-note").value = "";
    setTxModalType("expense");
  }

  openModal("modal-tx");
  setTimeout(() => $("tx-amount").focus(), 40);
}

async function handleSaveTransaction(e) {
  e.preventDefault();
  setFormError("tx-error", "");

  const curCode = resolveCurrencyCode($("tx-currency").value);
  if (!curCode || !state.currencyMap[curCode]) {
    setFormError("tx-error", "يرجى إدخال كود عملة صحيح من معيار ISO 4217 (مثل MAD أو USD أو EUR).");
    return;
  }

  const rawAmount = $("tx-amount").value.trim().replace(",", ".");
  if (!rawAmount || !/^\d+(\.\d+)?$/.test(rawAmount) || Number(rawAmount) <= 0) {
    setFormError("tx-error", "يرجى إدخال مبلغ صحيح أكبر من صفر.");
    return;
  }

  const txType = state.txModalType;
  const accountName = $("tx-account").value.trim();
  if (!accountName) {
    setFormError("tx-error", "يرجى كتابة اسم الحساب.");
    return;
  }

  const payload = {
    tx_type: txType,
    amount: rawAmount,
    currency: curCode,
    tx_date: $("tx-date").value,
    account_name: accountName,
    note: $("tx-note").value.trim(),
  };

  if (txType === "transfer") {
    const toName = $("tx-to-account").value.trim();
    if (!toName) {
      setFormError("tx-error", "يرجى كتابة اسم الحساب المحوّل إليه.");
      return;
    }
    if (toName.toLowerCase() === accountName.toLowerCase()) {
      setFormError("tx-error", "لا يمكن التحويل من الحساب إلى نفس الحساب.");
      return;
    }
    payload.to_account_name = toName;
  } else {
    const catName = $("tx-category").value.trim();
    if (!catName) {
      setFormError("tx-error", "يرجى كتابة اسم التصنيف.");
      return;
    }
    payload.category_name = catName;
  }

  const txId = $("tx-id").value;
  try {
    if (txId) {
      await apiRequest(`/api/transactions/${txId}`, { method: "PUT", body: payload });
      showToast("تم تعديل العملية بنجاح.");
    } else {
      await apiRequest("/api/transactions", { method: "POST", body: payload });
      showToast("تمت إضافة العملية بنجاح.");
    }
    saveLastUsedCurrency(curCode);
    closeModal("modal-tx");
    await refreshAfterMutation();
  } catch (err) {
    setFormError("tx-error", err.message);
  }
}

function renderManageSection() {
  const tbody = $("manage-accounts-tbody");
  clearEl(tbody);

  if (!state.accounts.length) {
    const tr = makeEl("tr");
    const td = makeEl("td", "empty-row", "لا توجد حسابات بعد — ستُضاف تلقائيًا عند تسجيل أول عملية.");
    td.colSpan = 7;
    tr.appendChild(td);
    tbody.appendChild(tr);
  } else {
    state.accounts.forEach((acc) => {
      const tr = makeEl("tr");
      tr.appendChild(makeEl("td", "", acc.name));

      const tdType = makeEl("td");
      tdType.appendChild(
        makeEl("span", `badge ${acc.account_type === "savings" ? "badge-savings" : "badge-essential"}`, acc.account_type_label)
      );
      tr.appendChild(tdType);

      tr.appendChild(makeEl("td", "num", formatMoney(acc.initial_balance, acc.currency)));

      // عرض رصيد كل عملة في سطر منفصل دون جمعهما
      const tdBal = makeEl("td");
      const balList = acc.balances || [];
      if (!balList.length) {
        tdBal.appendChild(makeEl("span", "num muted", formatMoney(0, acc.currency)));
      } else {
        const wrap = makeEl("div", "multi-balance-cell");
        balList.forEach((b) => {
          wrap.appendChild(
            makeEl("span", `cell-amount num${b.balance < 0 ? " text-danger" : ""}`, formatMoney(b.balance, b.currency))
          );
        });
        tdBal.appendChild(wrap);
      }
      tr.appendChild(tdBal);

      tr.appendChild(makeEl("td", "num", String(acc.tx_count)));
      tr.appendChild(makeEl("td", "cell-note", acc.note || "—"));

      const tdAct = makeEl("td");
      const wrap = makeEl("div", "cell-actions");
      const btnEdit = makeEl("button", "btn btn-sm btn-ghost", "تعديل");
      btnEdit.type = "button";
      btnEdit.addEventListener("click", () => openAccountModal(acc));

      const btnDel = makeEl("button", "btn btn-sm btn-ghost-danger", "حذف");
      btnDel.type = "button";
      btnDel.addEventListener("click", () => {
        askConfirm(
          "تأكيد حذف الحساب",
          `هل تريد حذف حساب «${acc.name}»؟ (لا يمكن حذف حساب مرتبط بعمليات مسجلة).`,
          async () => {
            try {
              await apiRequest(`/api/accounts/${acc.id}`, { method: "DELETE" });
              showToast("تم حذف الحساب.");
              await refreshAfterMutation();
            } catch (err) {
              showToast(err.message, true);
            }
          }
        );
      });

      wrap.appendChild(btnEdit);
      wrap.appendChild(btnDel);
      tdAct.appendChild(wrap);
      tr.appendChild(tdAct);
      tbody.appendChild(tr);
    });
  }

  // التصنيفات المبسّطة: مداخيل ومصاريف فقط
  const catGrid = $("manage-categories-grid");
  clearEl(catGrid);

  if (!state.categories.length) {
    const emptyBox = makeEl("p", "muted small", "لا توجد تصنيفات بعد — ستُضاف تلقائيًا عند تسجيل أول عملية.");
    catGrid.appendChild(emptyBox);
    return;
  }

  ["income", "expense"].forEach((grp) => {
    const items = state.categories.filter((c) => c.group_type === grp);
    const box = makeEl("div", "cat-group-box");
    const head = makeEl("div", "cat-group-head");
    head.appendChild(makeEl("span", `badge ${grp === "income" ? "badge-income" : "badge-expense"}`, GROUP_LABELS[grp]));
    const btnQuickAdd = makeEl("button", "link-btn", "+ إضافة");
    btnQuickAdd.type = "button";
    btnQuickAdd.addEventListener("click", () => openCategoryModal(null, grp));
    head.appendChild(btnQuickAdd);
    box.appendChild(head);

    const list = makeEl("div", "cat-list");
    if (!items.length) {
      list.appendChild(makeEl("p", "muted small", "لا توجد تصنيفات بعد."));
    } else {
      items.forEach((cat) => {
        const item = makeEl("div", "cat-item");
        const info = makeEl("div", "cat-item-info");
        info.appendChild(makeEl("span", "", cat.name));
        if (cat.tx_count > 0) {
          info.appendChild(makeEl("span", "badge badge-neutral", `${cat.tx_count}`));
        }
        const actions = makeEl("div", "cell-actions");
        const btnEdit = makeEl("button", "btn btn-sm btn-ghost", "تعديل");
        btnEdit.type = "button";
        btnEdit.addEventListener("click", () => openCategoryModal(cat, grp));

        const btnDel = makeEl("button", "btn btn-sm btn-ghost-danger", "حذف");
        btnDel.type = "button";
        btnDel.addEventListener("click", () => {
          askConfirm(
            "تأكيد حذف التصنيف",
            `هل تريد حذف تصنيف «${cat.name}» من «${cat.group_label}»؟`,
            async () => {
              try {
                await apiRequest(`/api/categories/${cat.id}`, { method: "DELETE" });
                showToast("تم حذف التصنيف.");
                await refreshAfterMutation();
              } catch (err) {
                showToast(err.message, true);
              }
            }
          );
        });

        actions.appendChild(btnEdit);
        actions.appendChild(btnDel);
        item.appendChild(info);
        item.appendChild(actions);
        list.appendChild(item);
      });
    }
    box.appendChild(list);
    catGrid.appendChild(box);
  });
}

function openAccountModal(acc = null) {
  setFormError("account-error", "");
  if (acc) {
    $("modal-account-title").textContent = "تعديل الحساب";
    $("account-id").value = String(acc.id);
    $("account-name").value = acc.name;
    $("account-type").value = acc.account_type;
    $("account-currency").value = acc.currency || state.settings.default_currency;
    $("account-initial").value = acc.initial_balance_str || "0";
    $("account-note").value = acc.note || "";
  } else {
    $("modal-account-title").textContent = "إضافة حساب جديد";
    $("account-id").value = "";
    $("account-name").value = "";
    $("account-type").value = "spending";
    $("account-currency").value = state.settings.default_currency;
    $("account-initial").value = "0";
    $("account-note").value = "";
  }
  openModal("modal-account");
  setTimeout(() => $("account-name").focus(), 40);
}

async function handleSaveAccount(e) {
  e.preventDefault();
  setFormError("account-error", "");
  const id = $("account-id").value;
  const curCode = resolveCurrencyCode($("account-currency").value || state.settings.default_currency);
  const payload = {
    name: $("account-name").value.trim(),
    account_type: $("account-type").value,
    currency: curCode,
    initial_balance: $("account-initial").value.trim() || "0",
    note: $("account-note").value.trim(),
  };

  try {
    if (id) {
      await apiRequest(`/api/accounts/${id}`, { method: "PUT", body: payload });
      showToast("تم تحديث الحساب.");
    } else {
      await apiRequest("/api/accounts", { method: "POST", body: payload });
      showToast("تمت إضافة الحساب الجديد.");
    }
    closeModal("modal-account");
    await refreshAfterMutation();
  } catch (err) {
    setFormError("account-error", err.message);
  }
}

function openCategoryModal(cat = null, defaultGroup = "expense") {
  setFormError("category-error", "");
  if (cat) {
    $("modal-category-title").textContent = "تعديل التصنيف";
    $("category-id").value = String(cat.id);
    $("category-name").value = cat.name;
    $("category-group").value = cat.group_type;
  } else {
    $("modal-category-title").textContent = "إضافة تصنيف جديد";
    $("category-id").value = "";
    $("category-name").value = "";
    $("category-group").value = defaultGroup;
  }
  openModal("modal-category");
  setTimeout(() => $("category-name").focus(), 40);
}

async function handleSaveCategory(e) {
  e.preventDefault();
  setFormError("category-error", "");
  const id = $("category-id").value;
  const payload = {
    name: $("category-name").value.trim(),
    group_type: $("category-group").value,
  };
  try {
    if (id) {
      await apiRequest(`/api/categories/${id}`, { method: "PUT", body: payload });
      showToast("تم تعديل التصنيف.");
    } else {
      await apiRequest("/api/categories", { method: "POST", body: payload });
      showToast("تمت إضافة التصنيف.");
    }
    closeModal("modal-category");
    await refreshAfterMutation();
  } catch (err) {
    setFormError("category-error", err.message);
  }
}

function renderSettingsSection() {
  const defCur = state.settings.default_currency || "MAD";
  $("input-default-currency").value = defCur;
  $("input-weekly-budget").value = state.settings.weekly_budget_str || String(state.settings.weekly_budget);
  const daily = (Number(state.settings.weekly_budget) || 0) / 7;
  $("settings-daily-pace").textContent = `المعدل اليومي المقترح: ${formatMoney(daily, defCur)}`;
}

async function handleSaveSettings(e) {
  e.preventDefault();
  setFormError("settings-error", "");
  const curCode = resolveCurrencyCode($("input-default-currency").value);
  if (!curCode || !state.currencyMap[curCode]) {
    setFormError("settings-error", "كود العملة الافتراضية غير موجود ضمن معيار ISO 4217.");
    return;
  }
  const rawBudget = $("input-weekly-budget").value.trim().replace(",", ".");
  try {
    await apiRequest("/api/settings", {
      method: "PUT",
      body: { default_currency: curCode, weekly_budget: rawBudget },
    });
    showToast("تم حفظ الإعدادات بنجاح.");
    await refreshAfterMutation();
  } catch (err) {
    setFormError("settings-error", err.message);
  }
}

async function loadBackups() {
  try {
    const data = await apiRequest("/api/backups");
    state.backups = data.backups;
    renderBackupsList();
  } catch (err) {
    showToast(err.message, true);
  }
}

function renderBackupsList() {
  const container = $("backups-list");
  clearEl(container);
  if (!state.backups.length) {
    container.appendChild(makeEl("p", "muted small", "لا توجد نسخ احتياطية بعد. أنشئ أول نسخة الآن."));
    return;
  }
  state.backups.forEach((b) => {
    const row = makeEl("div", "backup-item");
    const left = makeEl("div");
    left.appendChild(makeEl("div", "backup-name", b.filename));
    left.appendChild(makeEl("div", "muted small", `${b.created_at} · ${b.size_kb} KB`));
    row.appendChild(left);
    row.appendChild(makeEl("span", "badge badge-ok", "محفوظة"));
    container.appendChild(row);
  });
}

async function triggerBackup() {
  try {
    const res = await apiRequest("/api/backup", { method: "POST" });
    state.backups = res.backups;
    renderBackupsList();
    showToast(`تم إنشاء النسخة الاحتياطية: ${res.filename}`);
  } catch (err) {
    showToast(err.message, true);
  }
}

function downloadCsv(respectFilters) {
  const url = respectFilters ? `/api/export/csv?${buildFilterQueryString()}` : "/api/export/csv";
  const a = document.createElement("a");
  a.href = url;
  a.download = "";
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  showToast("بدأ تنزيل ملف CSV (متوافق مع العربية في Excel).");
}

function bindEvents() {
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  $("btn-theme-toggle").addEventListener("click", () => toggleTheme());
  document.querySelectorAll("[data-set-theme]").forEach((btn) => {
    btn.addEventListener("click", () => toggleTheme(btn.dataset.setTheme));
  });

  $("btn-new-tx-global").addEventListener("click", () => openTxModal(null));
  $("btn-ledger-new-tx").addEventListener("click", () => openTxModal(null));

  $("btn-view-all-tx").addEventListener("click", () => switchTab("ledger"));
  $("btn-ledger-backup").addEventListener("click", triggerBackup);
  $("btn-settings-backup").addEventListener("click", triggerBackup);
  $("btn-ledger-csv").addEventListener("click", () => downloadCsv(true));
  $("btn-settings-csv").addEventListener("click", () => downloadCsv(false));

  document.querySelectorAll("[data-chart-period]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      state.chartPeriod = btn.dataset.chartPeriod;
      try {
        const curParam = state.activeCurrency ? `&currency=${encodeURIComponent(state.activeCurrency)}` : "";
        const dash = await apiRequest(`/api/dashboard?chart_period=${encodeURIComponent(state.chartPeriod)}${curParam}`);
        state.dashboard = dash;
        renderDashboard();
      } catch (err) {
        showToast(err.message, true);
      }
    });
  });

  document.querySelectorAll(".type-btn").forEach((btn) => {
    btn.addEventListener("click", () => setTxModalType(btn.dataset.txType));
  });
  $("form-tx").addEventListener("submit", handleSaveTransaction);

  $("filter-search").addEventListener("input", () => {
    if (state.searchTimer) clearTimeout(state.searchTimer);
    state.searchTimer = setTimeout(loadTransactions, 200);
  });
  [
    "filter-period", "filter-type", "filter-account", "filter-group",
    "filter-currency", "filter-date-from", "filter-date-to",
  ].forEach((id) => {
    $(id).addEventListener("change", () => {
      if (id === "filter-period") toggleCustomDateFields();
      loadTransactions();
    });
  });
  $("btn-reset-filters").addEventListener("click", () => {
    $("filter-search").value = "";
    $("filter-period").value = "all";
    $("filter-type").value = "";
    $("filter-account").value = "";
    $("filter-group").value = "";
    $("filter-currency").value = "";
    $("filter-date-from").value = "";
    $("filter-date-to").value = "";
    toggleCustomDateFields();
    loadTransactions();
  });

  $("btn-add-account").addEventListener("click", () => openAccountModal(null));
  $("form-account").addEventListener("submit", handleSaveAccount);
  $("btn-add-category").addEventListener("click", () => openCategoryModal(null, "expense"));
  $("form-category").addEventListener("submit", handleSaveCategory);

  $("form-settings").addEventListener("submit", handleSaveSettings);

  $("btn-confirm-ok").addEventListener("click", async () => {
    const fn = state.confirmCallback;
    state.confirmCallback = null;
    closeModal("modal-confirm");
    if (typeof fn === "function") await fn();
  });

  document.querySelectorAll("[data-close-modal]").forEach((btn) => {
    btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
  });
  document.querySelectorAll(".modal-backdrop").forEach((backdrop) => {
    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop) closeModal(backdrop.id);
    });
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      ["modal-tx", "modal-account", "modal-category", "modal-confirm"].forEach(closeModal);
    }
  });
}

async function init() {
  try {
    const savedTheme = localStorage.getItem("daily_expenses_theme");
    if (savedTheme === "dark" || savedTheme === "light") {
      applyTheme(savedTheme);
    }
  } catch {
  }
  bindEvents();
  try {
    await loadAllData();
  } catch (err) {
    showToast(`تعذّر الاتصال بالخادم المحلي: ${err.message}`, true);
  }
}

document.addEventListener("DOMContentLoaded", init);
