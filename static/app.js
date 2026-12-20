/* =====================================================================
   منطق الواجهة المحلية لتتبع الدخل والمصاريف اليومية (Vanilla JS فقط)
   ملاحظة أمنية: لا يتم استخدام innerHTML إطلاقًا مع بيانات المستخدم لمنع XSS.
   ===================================================================== */

"use strict";

const GROUP_LABELS = {
  income: "مداخيل",
  essential: "أساسيات ثابتة",
  silent_drain: "نزيف صامت",
  investment: "استثمار وتعلم",
};

const GROUP_COLORS = {
  essential: "#0f766e",
  silent_drain: "#d97706",
  investment: "#4f46e5",
};

const GROUP_COLORS_DARK = {
  essential: "#2dd4bf",
  silent_drain: "#f59e0b",
  investment: "#a5b4fc",
};

const state = {
  activeTab: "dashboard",
  chartPeriod: "month",
  todayDate: "",
  theme: "light",
  accounts: [],
  accountTotals: { available_spending: 0, isolated_savings: 0, total_net: 0 },
  categories: [],
  settings: { weekly_budget: 700, weekly_budget_str: "700.00", currency_label: "د.م", daily_pace: 100 },
  dashboard: null,
  transactions: [],
  txSummary: { count: 0, income: 0, expense: 0, transfer: 0 },
  backups: [],
  txModalType: "expense",
  confirmCallback: null,
  searchTimer: null,
  toastTimer: null,
};

const SVG_NS = "http://www.w3.org/2000/svg";

/* ========== أدوات مساعدة آمنة ========== */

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

function formatNumber(value) {
  const num = Number(value) || 0;
  return num.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function formatMoney(value) {
  return `${formatNumber(value)} د.م`;
}

function localTodayISO() {
  const d = new Date();
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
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

function activeGroupColors() {
  return state.theme === "dark" ? GROUP_COLORS_DARK : GROUP_COLORS;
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
    // تجاهل إن لم يسمح المتصفح بالتخزين المحلي
  }
  document.querySelectorAll("[data-set-theme]").forEach((btn) => {
    btn.classList.toggle("btn-primary", btn.dataset.setTheme === valid);
    btn.classList.toggle("btn-secondary", btn.dataset.setTheme !== valid);
  });
  if (state.dashboard) {
    renderDonutChart(state.dashboard.charts);
    renderDailyBarChart(state.dashboard.charts.daily_14, state.dashboard.settings.daily_pace);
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

/* ========== التنقل بين التبويبات ========== */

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

/* ========== النوافذ المنبثقة (Modals) ========== */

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

/* ========== تحميل البيانات من الخادم ========== */

async function loadAllData() {
  const [dash, catData, backupData] = await Promise.all([
    apiRequest(`/api/dashboard?chart_period=${encodeURIComponent(state.chartPeriod)}`),
    apiRequest("/api/categories"),
    apiRequest("/api/backups"),
  ]);
  state.dashboard = dash;
  state.todayDate = dash.today_date || localTodayISO();
  state.settings = dash.settings;
  state.accounts = dash.accounts;
  state.accountTotals = dash.account_totals;
  state.categories = catData.categories;
  state.backups = backupData.backups;

  if (dash.settings.theme) {
    applyTheme(dash.settings.theme);
  }

  renderDashboard();
  populateFilterAccountSelect();
  renderManageSection();
  renderSettingsSection();
  renderBackupsList();
}

async function refreshAfterMutation() {
  const [dash, catData] = await Promise.all([
    apiRequest(`/api/dashboard?chart_period=${encodeURIComponent(state.chartPeriod)}`),
    apiRequest("/api/categories"),
  ]);
  state.dashboard = dash;
  state.settings = dash.settings;
  state.accounts = dash.accounts;
  state.accountTotals = dash.account_totals;
  state.categories = catData.categories;

  renderDashboard();
  populateFilterAccountSelect();
  renderManageSection();
  renderSettingsSection();

  if (state.activeTab === "ledger") {
    await loadTransactions();
  }
}

/* ========== عرض لوحة الملخص ========== */

function renderDashboard() {
  const d = state.dashboard;
  if (!d) return;

  $("dashboard-date-label").textContent =
    `تاريخ اليوم: ${d.today.date} · الأسبوع: ${d.week.start} إلى ${d.week.end}`;

  // بطاقة اليوم
  $("kpi-today-count").textContent = `${d.today.tx_count} عملية`;
  $("kpi-today-expense").textContent = formatMoney(d.today.expense);
  $("kpi-today-income").textContent = formatMoney(d.today.income);
  const todayNetEl = $("kpi-today-net");
  todayNetEl.textContent = `${d.today.net >= 0 ? "+" : "-"}${formatNumber(Math.abs(d.today.net))} د.م`;
  todayNetEl.className = `num ${d.today.net >= 0 ? "text-income" : "text-expense"}`;

  // بطاقة الأسبوع وسقف الميزانية
  const weekBadge = $("kpi-week-badge");
  weekBadge.textContent = d.week.status_label;
  weekBadge.className = `badge badge-${d.week.status}`;
  $("kpi-week-expense").textContent = formatMoney(d.week.expense);
  $("kpi-week-budget-label").textContent = `من سقف ${formatMoney(d.week.budget)} (${d.week.progress_pct}%)`;

  const fill = $("week-progress-fill");
  const pctWidth = Math.min(100, Math.max(0, d.week.progress_pct));
  fill.style.width = `${pctWidth}%`;
  fill.className = `progress-fill is-${d.week.status}`;
  $("week-progress-track").setAttribute("aria-valuenow", String(Math.round(pctWidth)));

  const remEl = $("kpi-week-remaining");
  if (d.week.remaining >= 0) {
    remEl.textContent = `المتبقي: ${formatMoney(d.week.remaining)}`;
    remEl.className = "";
  } else {
    remEl.textContent = `تجاوز بـ ${formatMoney(Math.abs(d.week.remaining))}`;
    remEl.className = "text-danger";
  }

  // بطاقة الشهر
  $("kpi-month-income").textContent = formatMoney(d.month.income);
  $("kpi-month-expense").textContent = formatMoney(d.month.expense);
  const monthNetEl = $("kpi-month-net");
  monthNetEl.textContent = `${d.month.net >= 0 ? "+" : "-"}${formatNumber(Math.abs(d.month.net))} د.م`;
  monthNetEl.className = `num ${d.month.net >= 0 ? "text-income" : "text-expense"}`;

  const srBadge = $("kpi-savings-rate");
  if (d.month.savings_rate_pct === null) {
    srBadge.textContent = "الادخار: —";
    srBadge.className = "badge badge-neutral";
  } else {
    srBadge.textContent = `الادخار: ${d.month.savings_rate_pct}%`;
    srBadge.className = `badge ${d.month.savings_rate_pct >= 0 ? "badge-ok" : "badge-over"}`;
  }

  // بطاقة النزيف الصامت
  const sd = d.silent_drain;
  $("kpi-silent-amount").textContent = formatMoney(sd.amount);
  $("kpi-silent-pct").textContent = `${sd.pct_of_month_expenses}% من المصاريف`;
  $("silent-progress-fill").style.width = `${Math.min(100, Math.max(0, sd.pct_of_month_expenses))}%`;
  $("kpi-silent-hint").textContent = sd.top_category
    ? `الأعلى هذا الشهر: ${sd.top_category.name} (${formatMoney(sd.top_category.amount)})`
    : "ممتاز! لا توجد مصاريف نزيف صامت هذا الشهر";

  // إجمالي الحسابات
  $("total-available").textContent = formatMoney(d.account_totals.available_spending);
  $("total-savings").textContent = formatMoney(d.account_totals.isolated_savings);
  $("total-net").textContent = formatMoney(d.account_totals.total_net);

  // بطاقات الحسابات
  const accGrid = $("dashboard-accounts-grid");
  clearEl(accGrid);
  d.accounts.forEach((acc) => {
    const btn = makeEl("button", `account-tile${acc.account_type === "savings" ? " is-savings" : ""}`);
    btn.type = "button";

    const head = makeEl("div", "account-tile-head");
    head.appendChild(makeEl("span", "account-tile-name", acc.name));
    const badgeClass = acc.account_type === "savings" ? "badge-savings" : "badge-neutral";
    head.appendChild(makeEl("span", `badge ${badgeClass}`, acc.account_type_label));

    const bal = makeEl("div", `account-tile-balance num${acc.balance < 0 ? " text-danger" : ""}`, formatMoney(acc.balance));
    btn.appendChild(head);
    btn.appendChild(bal);

    btn.addEventListener("click", () => {
      $("filter-account").value = String(acc.id);
      $("filter-period").value = "all";
      toggleCustomDateFields();
      switchTab("ledger");
    });
    accGrid.appendChild(btn);
  });

  // أزرار فترة الرسم البياني
  document.querySelectorAll("[data-chart-period]").forEach((btn) => {
    btn.classList.toggle("is-active", btn.dataset.chartPeriod === d.charts.period);
  });

  // الرسوم البيانية
  renderDonutChart(d.charts);
  renderCategoryBreakdown(d.charts);
  renderDailyBarChart(d.charts.daily_14, d.settings.daily_pace);
  $("daily-pace-label").textContent =
    `الخط المتقطع يمثل المعدل اليومي للسقف (${formatMoney(d.settings.daily_pace)}/يوم)`;

  // أحدث العمليات
  renderRecentTransactions(d.recent_transactions);
}

/* ========== رسم المخطط الدائري المحلي (SVG Donut) ========== */

function renderDonutChart(charts) {
  const svg = $("svg-donut");
  clearEl(svg);
  $("donut-total").textContent = formatNumber(charts.total_expense);

  const cx = 110;
  const cy = 110;
  const r = 80;
  const circumference = 2 * Math.PI * r;
  const colors = activeGroupColors();

  // الحلقة الخلفية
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

  if (charts.total_expense > 0) {
    let offset = 0;
    charts.by_group.forEach((group) => {
      if (group.total <= 0) return;
      const fraction = group.total / charts.total_expense;
      const segLen = fraction * circumference;
      const seg = makeSvg("circle", {
        cx,
        cy,
        r,
        fill: "none",
        stroke: colors[group.group_type] || "#0f766e",
        "stroke-width": 26,
        "stroke-dasharray": `${Math.max(1, segLen - 1.5)} ${circumference}`,
        "stroke-dashoffset": String(-offset),
        transform: `rotate(-90 ${cx} ${cy})`,
      });
      const title = makeSvg("title");
      title.textContent = `${group.group_label}: ${formatMoney(group.total)} (${group.pct}%)`;
      seg.appendChild(title);
      svg.appendChild(seg);
      offset += segLen;
    });
  }

  // مفتاح المجموعات
  const legend = $("group-legend");
  clearEl(legend);
  charts.by_group.forEach((g) => {
    const card = makeEl("div", "legend-card");
    const left = makeEl("div", "legend-card-label");
    left.appendChild(makeEl("i", `dot dot-${g.group_type}`));
    left.appendChild(makeEl("span", "", g.group_label));

    const right = makeEl("div", "legend-card-values");
    right.appendChild(makeEl("strong", "num", formatMoney(g.total)));
    right.appendChild(makeEl("span", "", `${g.pct}% · ${g.tx_count} عملية`));

    card.appendChild(left);
    card.appendChild(right);
    legend.appendChild(card);
  });
}

function renderCategoryBreakdown(charts) {
  const container = $("category-breakdown-list");
  clearEl(container);
  if (!charts.by_category.length) {
    container.appendChild(makeEl("p", "muted small", "لا توجد مصاريف مسجّلة في هذه الفترة بعد."));
    return;
  }

  charts.by_category.forEach((cat) => {
    const row = makeEl("div", "cat-bar-row");
    const meta = makeEl("div", "cat-bar-meta");

    const nameBox = makeEl("div", "cat-bar-name");
    nameBox.appendChild(makeEl("i", `dot dot-${cat.group_type}`));
    nameBox.appendChild(makeEl("span", "", cat.name));
    nameBox.appendChild(makeEl("span", "cell-cat-sub", `(${cat.group_label})`));

    const valueBox = makeEl("span", "num", `${formatMoney(cat.total)} · ${cat.pct}%`);
    meta.appendChild(nameBox);
    meta.appendChild(valueBox);

    const track = makeEl("div", "cat-bar-track");
    const fill = makeEl("div", `cat-bar-fill is-${cat.group_type}`);
    fill.style.width = `${Math.max(2, Math.min(100, cat.pct))}%`;
    track.appendChild(fill);

    row.appendChild(meta);
    row.appendChild(track);
    container.appendChild(row);
  });
}

/* ========== رسم الأعمدة اليومية لآخر 14 يومًا (SVG Bar Chart) ========== */

function renderDailyBarChart(days, dailyPace) {
  const svg = $("svg-daily-bars");
  const tooltip = $("bar-tooltip");
  clearEl(svg);
  tooltip.classList.add("hidden");

  const width = 560;
  const height = 265;
  const padLeft = 18;
  const padRight = 50;
  const padTop = 20;
  const padBottom = 42;
  const plotW = width - padLeft - padRight;
  const plotH = height - padTop - padBottom;

  const maxExpense = Math.max(0, ...days.map((d) => d.expense));
  const rawMax = Math.max(maxExpense, dailyPace || 0, 50);
  const niceMax = Math.ceil(rawMax / 50) * 50;

  const gridColor = state.theme === "dark" ? "#263340" : "#e3e8e4";
  const axisColor = state.theme === "dark" ? "#3b4c5d" : "#cbd5ce";
  const regularColor = state.theme === "dark" ? "#2dd4bf" : "#0f766e";
  const silentColor = state.theme === "dark" ? "#f59e0b" : "#d97706";
  const paceColor = state.theme === "dark" ? "#f87171" : "#dc2626";

  // خطوط الشبكة الأفقية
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

  // خط المعدل اليومي للسقف الأسبوعي
  if (dailyPace > 0 && dailyPace <= niceMax) {
    const py = padTop + plotH - (dailyPace / niceMax) * plotH;
    svg.appendChild(
      makeSvg("line", {
        x1: padLeft,
        y1: py,
        x2: width - padRight,
        y2: py,
        stroke: paceColor,
        "stroke-width": 1.4,
        "stroke-dasharray": "5 4",
        opacity: 0.78,
      })
    );
  }

  // الأعمدة الـ 14
  const slotW = plotW / days.length;
  const barW = Math.max(12, slotW - 10);

  function showTip(day) {
    clearEl(tooltip);
    tooltip.appendChild(makeEl("strong", "num", day.date));
    tooltip.appendChild(makeEl("div", "text-expense", `المصاريف: ${formatMoney(day.expense)}`));
    if (day.silent > 0) {
      tooltip.appendChild(makeEl("div", "text-silent", `منها نزيف صامت: ${formatMoney(day.silent)}`));
    }
    if (day.income > 0) {
      tooltip.appendChild(makeEl("div", "text-income", `المداخيل: ${formatMoney(day.income)}`));
    }
    tooltip.classList.remove("hidden");
  }

  days.forEach((day, idx) => {
    const gx = padLeft + idx * slotW;
    const bx = gx + (slotW - barW) / 2;
    const g = makeSvg("g", { class: "bar-group", tabindex: "0" });

    // مساحة تفاعل سهلة بالماوس ولوحة المفاتيح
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

    const regH = (day.regular_expense / niceMax) * plotH;
    const silH = (day.silent / niceMax) * plotH;

    if (regH > 0) {
      g.appendChild(
        makeSvg("rect", {
          x: bx,
          y: padTop + plotH - regH,
          width: barW,
          height: regH,
          rx: silH > 0 ? 0 : 4,
          fill: regularColor,
        })
      );
    }

    if (silH > 0) {
      g.appendChild(
        makeSvg("rect", {
          x: bx,
          y: padTop + plotH - regH - silH,
          width: barW,
          height: silH,
          rx: 4,
          fill: silentColor,
        })
      );
    }

    if (day.expense === 0) {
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

    // عرض التاريخ بشكل مريح (كل يومين أو يوم اليوم)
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

  // ملخص أسفل الرسم
  const total14 = days.reduce((s, d) => s + d.expense, 0);
  const avg14 = days.length ? total14 / days.length : 0;
  const maxDay = days.reduce((best, d) => (d.expense > best.expense ? d : best), days[0]);
  const footer = $("daily-chart-summary");
  clearEl(footer);
  footer.appendChild(makeEl("span", "", `مجموع 14 يومًا: ${formatMoney(total14)}`));
  footer.appendChild(makeEl("span", "", `المتوسط اليومي: ${formatMoney(avg14)}`));
  footer.appendChild(
    makeEl(
      "span",
      "",
      maxDay && maxDay.expense > 0 ? `أعلى يوم: ${maxDay.label} (${formatMoney(maxDay.expense)})` : "أعلى يوم: —"
    )
  );
}

/* ========== جداول العمليات ========== */

function typeBadgeClass(txType) {
  if (txType === "income") return "badge-income";
  if (txType === "expense") return "badge-expense";
  return "badge-transfer";
}

function groupBadgeClass(groupType) {
  if (groupType === "income") return "badge-income";
  if (groupType === "essential") return "badge-essential";
  if (groupType === "silent_drain") return "badge-silent";
  if (groupType === "investment") return "badge-investment";
  return "badge-transfer";
}

function formatSignedAmount(tx) {
  if (tx.tx_type === "income") return `+${formatNumber(tx.amount)} د.م`;
  if (tx.tx_type === "expense") return `-${formatNumber(tx.amount)} د.م`;
  return `⇄ ${formatNumber(tx.amount)} د.م`;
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

    const tdCat = makeEl("td");
    const stack = makeEl("div", "cell-cat-stack");
    stack.appendChild(makeEl("span", "", tx.category_name));
    if (tx.tx_type !== "transfer") {
      stack.appendChild(makeEl("span", "cell-cat-sub", tx.group_label));
    }
    tdCat.appendChild(stack);
    tr.appendChild(tdCat);

    tr.appendChild(makeEl("td", "", formatAccountCell(tx)));
    tr.appendChild(makeEl("td", "cell-note", tx.note || "—"));
    tr.appendChild(makeEl("td", `cell-amount num ${amountColorClass(tx.tx_type)}`, formatSignedAmount(tx)));
    tbody.appendChild(tr);
  });
}

/* ========== السجل الكامل والفلاتر ========== */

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
  const s = state.txSummary;
  $("ledger-count").textContent = String(s.count);
  $("ledger-sum-income").textContent = formatMoney(s.income);
  $("ledger-sum-expense").textContent = formatMoney(s.expense);
  $("ledger-sum-transfer").textContent = formatMoney(s.transfer);

  const tbody = $("ledger-tbody");
  clearEl(tbody);

  if (!state.transactions.length) {
    const tr = makeEl("tr");
    const td = makeEl("td", "empty-row", "لا توجد عمليات مطابقة للبحث أو الفلاتر الحالية.");
    td.colSpan = 7;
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

    const tdCat = makeEl("td");
    const stack = makeEl("div", "cell-cat-stack");
    stack.appendChild(makeEl("span", "", tx.category_name));
    if (tx.tx_type !== "transfer") {
      stack.appendChild(makeEl("span", `badge ${groupBadgeClass(tx.group_type)}`, tx.group_label));
    }
    tdCat.appendChild(stack);
    tr.appendChild(tdCat);

    tr.appendChild(makeEl("td", "", formatAccountCell(tx)));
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
        `هل تريد حذف عملية «${tx.category_name}» بقيمة ${formatMoney(tx.amount)} بتاريخ ${tx.tx_date}؟`,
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

/* ========== نافذة إضافة / تعديل عملية ========== */

function populateTxAccountSelects(selectedFrom, selectedTo) {
  const fromSel = $("tx-account");
  const toSel = $("tx-to-account");
  clearEl(fromSel);
  clearEl(toSel);

  state.accounts.forEach((acc) => {
    fromSel.appendChild(new Option(acc.name, String(acc.id)));
    toSel.appendChild(new Option(acc.name, String(acc.id)));
  });

  if (selectedFrom) {
    fromSel.value = String(selectedFrom);
  }
  if (selectedTo) {
    toSel.value = String(selectedTo);
  } else if (state.accounts.length > 1) {
    const firstDiff = state.accounts.find((a) => String(a.id) !== fromSel.value);
    if (firstDiff) toSel.value = String(firstDiff.id);
  }
}

function populateTxCategorySelect(txType, selectedCatId) {
  const catSel = $("tx-category");
  clearEl(catSel);
  if (txType === "transfer") return;

  if (txType === "income") {
    state.categories
      .filter((c) => c.group_type === "income")
      .forEach((c) => catSel.appendChild(new Option(c.name, String(c.id))));
  } else {
    ["essential", "silent_drain", "investment"].forEach((grp) => {
      const items = state.categories.filter((c) => c.group_type === grp);
      if (!items.length) return;
      const optgroup = document.createElement("optgroup");
      optgroup.label = GROUP_LABELS[grp];
      items.forEach((c) => optgroup.appendChild(new Option(c.name, String(c.id))));
      catSel.appendChild(optgroup);
    });
  }

  if (selectedCatId && Array.from(catSel.options).some((o) => o.value === String(selectedCatId))) {
    catSel.value = String(selectedCatId);
  }
}

function setTxModalType(txType, keepCatId) {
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
    populateTxCategorySelect(txType, keepCatId);
  } else if ($("tx-to-account").value === $("tx-account").value) {
    const alt = state.accounts.find((a) => String(a.id) !== $("tx-account").value);
    if (alt) $("tx-to-account").value = String(alt.id);
  }
}

function openTxModal(existingTx = null) {
  if (!state.accounts.length) {
    showToast("أضف حسابًا واحدًا على الأقل قبل تسجيل العمليات.", true);
    switchTab("manage");
    return;
  }
  setFormError("tx-error", "");

  if (existingTx) {
    $("modal-tx-title").textContent = "تعديل العملية";
    $("btn-save-tx").textContent = "حفظ التعديلات";
    $("tx-id").value = String(existingTx.id);
    $("tx-amount").value = existingTx.amount_str;
    $("tx-date").value = existingTx.tx_date;
    $("tx-note").value = existingTx.note || "";
    populateTxAccountSelects(existingTx.account_id, existingTx.to_account_id);
    setTxModalType(existingTx.tx_type, existingTx.category_id);
  } else {
    $("modal-tx-title").textContent = "إضافة عملية جديدة";
    $("btn-save-tx").textContent = "حفظ العملية";
    $("tx-id").value = "";
    $("tx-amount").value = "";
    $("tx-date").value = state.todayDate || localTodayISO();
    $("tx-note").value = "";
    populateTxAccountSelects(null, null);
    setTxModalType("expense", null);
  }

  openModal("modal-tx");
  setTimeout(() => $("tx-amount").focus(), 40);
}

async function handleSaveTransaction(e) {
  e.preventDefault();
  setFormError("tx-error", "");

  const rawAmount = $("tx-amount").value.trim().replace(",", ".");
  if (!rawAmount || !/^\d+(\.\d{1,2})?$/.test(rawAmount) || Number(rawAmount) <= 0) {
    setFormError("tx-error", "يرجى إدخال مبلغ صحيح أكبر من صفر (بحد أقصى رقمين بعد الفاصلة).");
    return;
  }

  const txType = state.txModalType;
  const payload = {
    tx_type: txType,
    amount: rawAmount,
    tx_date: $("tx-date").value,
    account_id: Number($("tx-account").value),
    note: $("tx-note").value.trim(),
  };

  if (txType === "transfer") {
    const toId = Number($("tx-to-account").value);
    if (!toId || toId === payload.account_id) {
      setFormError("tx-error", "اختر حسابًا مختلفًا للتحويل إليه.");
      return;
    }
    payload.to_account_id = toId;
  } else {
    payload.category_id = Number($("tx-category").value);
    if (!payload.category_id) {
      setFormError("tx-error", "يرجى اختيار تصنيف مناسب.");
      return;
    }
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
    closeModal("modal-tx");
    await refreshAfterMutation();
  } catch (err) {
    setFormError("tx-error", err.message);
  }
}

/* ========== إدارة الحسابات والتصنيفات ========== */

function renderManageSection() {
  // الحسابات
  const tbody = $("manage-accounts-tbody");
  clearEl(tbody);
  if (!state.accounts.length) {
    const tr = makeEl("tr");
    const td = makeEl("td", "empty-row", "لا توجد حسابات مسجلة.");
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

      tr.appendChild(makeEl("td", "num", formatMoney(acc.initial_balance)));
      tr.appendChild(makeEl("td", `cell-amount num${acc.balance < 0 ? " text-danger" : ""}`, formatMoney(acc.balance)));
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

  // التصنيفات
  const catGrid = $("manage-categories-grid");
  clearEl(catGrid);
  ["income", "essential", "silent_drain", "investment"].forEach((grp) => {
    const box = makeEl("div", "cat-group-box");
    const head = makeEl("div", "cat-group-head");
    head.appendChild(makeEl("span", `badge ${groupBadgeClass(grp)}`, GROUP_LABELS[grp]));
    const btnQuickAdd = makeEl("button", "link-btn", "+ إضافة");
    btnQuickAdd.type = "button";
    btnQuickAdd.addEventListener("click", () => openCategoryModal(null, grp));
    head.appendChild(btnQuickAdd);
    box.appendChild(head);

    const list = makeEl("div", "cat-list");
    const items = state.categories.filter((c) => c.group_type === grp);
    if (!items.length) {
      list.appendChild(makeEl("p", "muted small", "لا توجد تصنيفات في هذه المجموعة."));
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
            `هل تريد حذف تصنيف «${cat.name}» من مجموعة «${cat.group_label}»؟`,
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
    $("account-initial").value = (acc.initial_balance_cents / 100).toFixed(2);
    $("account-note").value = acc.note || "";
  } else {
    $("modal-account-title").textContent = "إضافة حساب جديد";
    $("account-id").value = "";
    $("account-name").value = "";
    $("account-type").value = "spending";
    $("account-initial").value = "0.00";
    $("account-note").value = "";
  }
  openModal("modal-account");
  setTimeout(() => $("account-name").focus(), 40);
}

async function handleSaveAccount(e) {
  e.preventDefault();
  setFormError("account-error", "");
  const id = $("account-id").value;
  const payload = {
    name: $("account-name").value.trim(),
    account_type: $("account-type").value,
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

function openCategoryModal(cat = null, defaultGroup = "essential") {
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

/* ========== الإعدادات والنسخ الاحتياطي وتصدير CSV ========== */

function renderSettingsSection() {
  $("input-weekly-budget").value = state.settings.weekly_budget_str || String(state.settings.weekly_budget);
  const daily = (Number(state.settings.weekly_budget) || 0) / 7;
  $("settings-daily-pace").textContent = `المعدل اليومي المقترح: ${formatMoney(daily)}`;
}

async function handleSaveSettings(e) {
  e.preventDefault();
  setFormError("settings-error", "");
  const raw = $("input-weekly-budget").value.trim().replace(",", ".");
  try {
    await apiRequest("/api/settings", { method: "PUT", body: { weekly_budget: raw } });
    showToast("تم حفظ سقف المصروف الأسبوعي.");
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

/* ========== ربط الأحداث ========== */

function bindEvents() {
  // التبديل بين التبويبات
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  // الوضع الليلي والنهاري
  $("btn-theme-toggle").addEventListener("click", () => toggleTheme());
  document.querySelectorAll("[data-set-theme]").forEach((btn) => {
    btn.addEventListener("click", () => toggleTheme(btn.dataset.setTheme));
  });

  // أزرار فتح نافذة عملية جديدة
  $("btn-new-tx-global").addEventListener("click", () => openTxModal(null));
  $("btn-ledger-new-tx").addEventListener("click", () => openTxModal(null));

  // اختصارات لوحة الملخص
  $("btn-quick-budget").addEventListener("click", () => {
    switchTab("settings");
    setTimeout(() => $("input-weekly-budget").focus(), 40);
  });
  $("btn-view-all-tx").addEventListener("click", () => switchTab("ledger"));
  $("btn-dash-backup").addEventListener("click", triggerBackup);
  $("btn-ledger-backup").addEventListener("click", triggerBackup);
  $("btn-settings-backup").addEventListener("click", triggerBackup);
  $("btn-dash-csv").addEventListener("click", () => downloadCsv(false));
  $("btn-ledger-csv").addEventListener("click", () => downloadCsv(true));
  $("btn-settings-csv").addEventListener("click", () => downloadCsv(false));

  // أزرار فترة رسم توزيع المصاريف
  document.querySelectorAll("[data-chart-period]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      state.chartPeriod = btn.dataset.chartPeriod;
      try {
        const dash = await apiRequest(`/api/dashboard?chart_period=${encodeURIComponent(state.chartPeriod)}`);
        state.dashboard = dash;
        renderDashboard();
      } catch (err) {
        showToast(err.message, true);
      }
    });
  });

  // نموذج العمليات
  document.querySelectorAll(".type-btn").forEach((btn) => {
    btn.addEventListener("click", () => setTxModalType(btn.dataset.txType, null));
  });
  $("tx-account").addEventListener("change", () => {
    if (state.txModalType === "transfer" && $("tx-to-account").value === $("tx-account").value) {
      const alt = state.accounts.find((a) => String(a.id) !== $("tx-account").value);
      if (alt) $("tx-to-account").value = String(alt.id);
    }
  });
  $("form-tx").addEventListener("submit", handleSaveTransaction);

  // الفلاتر في السجل
  $("filter-search").addEventListener("input", () => {
    if (state.searchTimer) clearTimeout(state.searchTimer);
    state.searchTimer = setTimeout(loadTransactions, 200);
  });
  ["filter-period", "filter-type", "filter-account", "filter-group", "filter-date-from", "filter-date-to"].forEach(
    (id) => {
      $(id).addEventListener("change", () => {
        if (id === "filter-period") toggleCustomDateFields();
        loadTransactions();
      });
    }
  );
  $("btn-reset-filters").addEventListener("click", () => {
    $("filter-search").value = "";
    $("filter-period").value = "all";
    $("filter-type").value = "";
    $("filter-account").value = "";
    $("filter-group").value = "";
    $("filter-date-from").value = "";
    $("filter-date-to").value = "";
    toggleCustomDateFields();
    loadTransactions();
  });

  // إدارة الحسابات والتصنيفات
  $("btn-add-account").addEventListener("click", () => openAccountModal(null));
  $("form-account").addEventListener("submit", handleSaveAccount);
  $("btn-add-category").addEventListener("click", () => openCategoryModal(null, "essential"));
  $("form-category").addEventListener("submit", handleSaveCategory);

  // الإعدادات
  $("form-settings").addEventListener("submit", handleSaveSettings);

  // تأكيد الحذف
  $("btn-confirm-ok").addEventListener("click", async () => {
    const fn = state.confirmCallback;
    state.confirmCallback = null;
    closeModal("modal-confirm");
    if (typeof fn === "function") await fn();
  });

  // إغلاق النوافذ المنبثقة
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
    // تجاهل
  }
  bindEvents();
  try {
    await loadAllData();
  } catch (err) {
    showToast(`تعذّر الاتصال بالخادم المحلي: ${err.message}`, true);
  }
}

document.addEventListener("DOMContentLoaded", init);
