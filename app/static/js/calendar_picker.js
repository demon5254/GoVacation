(function () {
  const root = document.getElementById("leave-picker-app");
  if (!root) return;

  const options = JSON.parse(root.dataset.options || "[]");
  const initialKey = root.dataset.initialKey || "";
  const initialDays = JSON.parse(root.dataset.initialDays || "[]");
  const submitUrl = root.dataset.submitUrl || "/records";
  const editRecordId = root.dataset.editRecordId ? parseInt(root.dataset.editRecordId, 10) : null;

  const selectEl = document.getElementById("quota-select");
  const metaHintEl = document.getElementById("option-meta-hint");
  const monthLabelBtn = document.getElementById("cal-month-label");
  const monthTextEl = document.getElementById("cal-month-text");
  const monthPickerPanel = document.getElementById("cal-month-picker");
  const viewportEl = document.getElementById("cal-scroll-viewport");
  const gridEl = document.getElementById("cal-grid");
  const prevBtn = document.getElementById("cal-prev-btn");
  const nextBtn = document.getElementById("cal-next-btn");
  const btnSkipHol = document.getElementById("btn-skip-hol");
  const btnAllDays = document.getElementById("btn-all-days");
  const btnClear = document.getElementById("btn-clear-days");
  const summaryMainEl = document.getElementById("summary-main");
  const summarySubEl = document.getElementById("summary-sub");
  const errorBoxEl = document.getElementById("form-error-box");
  const saveBtn = document.getElementById("btn-save-record");
  const remarkEl = document.getElementById("remark-input");
  const countsSplitEl = document.getElementById("counts-split-input");
  const advancedSplitBox = document.getElementById("advanced-split-box");
  const customNameEl = document.getElementById("custom-name-input");
  const confirmModal = document.getElementById("confirm-last-split-modal");
  const confirmMsgEl = document.getElementById("confirm-last-split-msg");
  const confirmOkBtn = document.getElementById("btn-confirm-last-split");

  // 选中状态：Map<YYYY-MM-DD, Set<'AM' | 'PM'>>
  const selected = new Map();
  const monthCache = new Map(); // "YYYY-MM" -> server response
  const pendingFetches = new Map();

  let focusedYear = parseInt(root.dataset.initYear, 10);
  let focusedMonth = parseInt(root.dataset.initMonth, 10);
  let rangeStartYM = null; // { year, month }
  let rangeEndYM = null;   // { year, month }
  let isExtending = false;
  let ignoreScrollUntil = 0;
  let scrollRafId = null;

  let currentOption = options.find((o) => o.key === initialKey) || options[0] || null;

  // 区间选择锚点：用于“点起点 -> 点终点 -> 再单击微调剔除”
  let rangeAnchor = null;
  let rangeFormed = initialDays.length > 0;

  initialDays.forEach((item) => {
    if (item.period === "FULL") {
      selected.set(item.date, new Set(["AM", "PM"]));
    } else if (item.period === "AM" || item.period === "PM") {
      const s = selected.get(item.date) || new Set();
      s.add(item.period);
      selected.set(item.date, s);
    }
  });

  function pad(n) {
    return String(n).padStart(2, "0");
  }

  function ymKey(y, m) {
    return `${y}-${pad(m)}`;
  }

  function ymIndex(y, m) {
    return y * 12 + (m - 1);
  }

  function addMonthYM(y, m, delta) {
    const total = y * 12 + (m - 1) + delta;
    return { year: Math.floor(total / 12), month: (total % 12) + 1 };
  }

  function isoDate(y, m, d) {
    return `${y}-${pad(m)}-${pad(d)}`;
  }

  function parseIso(str) {
    const [y, m, d] = str.split("-").map(Number);
    return new Date(y, m - 1, d);
  }

  function formatDateObj(dt) {
    return isoDate(dt.getFullYear(), dt.getMonth() + 1, dt.getDate());
  }

  function isHalfMode() {
    return currentOption && Number(currentOption.min_unit) === 0.5;
  }

  function slotOrder(dateStr, half) {
    return `${dateStr}:${half === "AM" ? "0" : "1"}`;
  }

  async function fetchMonthData(y, m) {
    const key = ymKey(y, m);
    if (monthCache.has(key)) return monthCache.get(key);
    if (pendingFetches.has(key)) return pendingFetches.get(key);
    let url = `/api/calendar-picker-data?year=${y}&month=${m}`;
    if (editRecordId) url += `&exclude_record_id=${editRecordId}`;
    const p = fetch(url)
      .then((res) => res.json())
      .then((data) => {
        monthCache.set(key, data);
        pendingFetches.delete(key);
        return data;
      })
      .catch(() => {
        pendingFetches.delete(key);
        return { year: y, month: m, holidays: {}, occupied: {} };
      });
    pendingFetches.set(key, p);
    return p;
  }

  async function ensureMonthsRangeLoaded(startYM, endYM) {
    const tasks = [];
    let cur = { year: startYM.year, month: startYM.month };
    while (ymIndex(cur.year, cur.month) <= ymIndex(endYM.year, endYM.month)) {
      tasks.push(fetchMonthData(cur.year, cur.month));
      cur = addMonthYM(cur.year, cur.month, 1);
    }
    await Promise.all(tasks);
  }

  function getCachedHoliday(dateStr) {
    const data = monthCache.get(dateStr.slice(0, 7));
    return data && data.holidays ? data.holidays[dateStr] || null : null;
  }

  function getOccupiedSet(dateStr) {
    const data = monthCache.get(dateStr.slice(0, 7));
    const list = data && data.occupied ? data.occupied[dateStr] || [] : [];
    const set = new Set();
    list.forEach((item) => {
      if (item.period === "FULL") {
        set.add("AM");
        set.add("PM");
      } else {
        set.add(item.period);
      }
    });
    return set;
  }

  function isWorkdayDate(dateStr) {
    const hol = getCachedHoliday(dateStr);
    if (hol) return hol.day_type === "workday";
    const wd = parseIso(dateStr).getDay();
    return wd !== 0 && wd !== 6;
  }

  function isOutOfQuotaRange(dateStr) {
    if (!currentOption || currentOption.quota_mode !== "fixed") return false;
    if (currentOption.valid_from && dateStr < currentOption.valid_from) return true;
    if (currentOption.effective_end && dateStr > currentOption.effective_end) return true;
    return false;
  }

  async function ensureDateRangeMonthsLoaded(startIso, endIso) {
    const s = parseIso(startIso);
    const e = parseIso(endIso);
    await ensureMonthsRangeLoaded(
      { year: s.getFullYear(), month: s.getMonth() + 1 },
      { year: e.getFullYear(), month: e.getMonth() + 1 }
    );
  }

  async function fillRange(startSlot, endSlot, modeOverride) {
    let a = startSlot;
    let b = endSlot;
    if (slotOrder(a.date, a.half) > slotOrder(b.date, b.half)) {
      [a, b] = [b, a];
    }
    await ensureDateRangeMonthsLoaded(a.date, b.date);

    const useWorkdayOnly =
      modeOverride === "workday"
        ? true
        : modeOverride === "calendar_day"
        ? false
        : currentOption && currentOption.count_mode === "workday";

    selected.clear();
    let cur = parseIso(a.date);
    const last = parseIso(b.date);
    while (cur <= last) {
      const ds = formatDateObj(cur);
      if (!isOutOfQuotaRange(ds)) {
        const occ = getOccupiedSet(ds);
        const allowDay = !useWorkdayOnly || isWorkdayDate(ds);
        if (allowDay) {
          if (isHalfMode()) {
            const halves = new Set();
            ["AM", "PM"].forEach((h) => {
              const ord = slotOrder(ds, h);
              if (ord >= slotOrder(a.date, a.half) && ord <= slotOrder(b.date, b.half) && !occ.has(h)) {
                halves.add(h);
              }
            });
            if (halves.size > 0) selected.set(ds, halves);
          } else {
            if (occ.size === 0) {
              selected.set(ds, new Set(["AM", "PM"]));
            }
          }
        }
      }
      cur.setDate(cur.getDate() + 1);
    }
    rangeFormed = true;
    rangeAnchor = null;
    rerenderKeepingScroll();
    updateSummary();
  }

  function handleFullDayClick(ds) {
    if (isOutOfQuotaRange(ds)) return;
    const occ = getOccupiedSet(ds);
    if (occ.size > 0) return;

    if (!rangeFormed && !rangeAnchor) {
      selected.set(ds, new Set(["AM", "PM"]));
      rangeAnchor = { date: ds, half: "AM" };
      rerenderKeepingScroll();
      updateSummary();
      return;
    }

    if (!rangeFormed && rangeAnchor) {
      if (rangeAnchor.date === ds) {
        selected.delete(ds);
        rangeAnchor = null;
        rerenderKeepingScroll();
        updateSummary();
      } else {
        fillRange({ date: rangeAnchor.date, half: "AM" }, { date: ds, half: "PM" });
      }
      return;
    }

    if (selected.has(ds)) {
      selected.delete(ds);
    } else {
      selected.set(ds, new Set(["AM", "PM"]));
    }
    if (selected.size === 0) {
      rangeFormed = false;
      rangeAnchor = null;
    }
    rerenderKeepingScroll();
    updateSummary();
  }

  function handleHalfSlotClick(ds, half) {
    if (isOutOfQuotaRange(ds)) return;
    const occ = getOccupiedSet(ds);
    if (occ.has(half)) return;

    if (!rangeFormed && !rangeAnchor) {
      selected.set(ds, new Set([half]));
      rangeAnchor = { date: ds, half };
      rerenderKeepingScroll();
      updateSummary();
      return;
    }

    if (!rangeFormed && rangeAnchor) {
      if (rangeAnchor.date === ds && rangeAnchor.half === half) {
        selected.delete(ds);
        rangeAnchor = null;
        rerenderKeepingScroll();
        updateSummary();
      } else {
        fillRange(rangeAnchor, { date: ds, half });
      }
      return;
    }

    const set = selected.get(ds) || new Set();
    if (set.has(half)) {
      set.delete(half);
      if (set.size === 0) selected.delete(ds);
      else selected.set(ds, set);
    } else {
      set.add(half);
      selected.set(ds, set);
    }
    if (selected.size === 0) {
      rangeFormed = false;
      rangeAnchor = null;
    }
    rerenderKeepingScroll();
    updateSummary();
  }

  function handleHalfDayHeaderClick(ds) {
    if (isOutOfQuotaRange(ds)) return;
    const occ = getOccupiedSet(ds);
    if (occ.has("AM") && occ.has("PM")) return;
    const set = selected.get(ds) || new Set();
    if (set.size > 0) {
      selected.delete(ds);
    } else {
      const next = new Set();
      if (!occ.has("AM")) next.add("AM");
      if (!occ.has("PM")) next.add("PM");
      if (next.size > 0) selected.set(ds, next);
    }
    rangeFormed = selected.size > 0;
    rangeAnchor = null;
    rerenderKeepingScroll();
    updateSummary();
  }

  function getSelectedPayloadDays() {
    const entries = Array.from(selected.entries()).sort((a, b) => a[0].localeCompare(b[0]));
    const result = [];
    for (const [ds, set] of entries) {
      if (set.has("AM") && set.has("PM")) {
        result.push({ date: ds, period: "FULL", val: 1.0 });
      } else if (set.has("AM")) {
        result.push({ date: ds, period: "AM", val: 0.5 });
      } else if (set.has("PM")) {
        result.push({ date: ds, period: "PM", val: 0.5 });
      }
    }
    return result;
  }

  function fmtDaysNum(n) {
    const r = Math.round(n * 10) / 10;
    return Number.isInteger(r) ? String(r) : r.toFixed(1);
  }

  function updateOptionMeta() {
    if (advancedSplitBox) {
      advancedSplitBox.style.display = currentOption && currentOption.quota_mode === "fixed" ? "" : "none";
    }
    if (!currentOption || !metaHintEl) return;
    const unitTxt = isHalfMode() ? "0.5 天（上下午可选）" : "1 天（整天）";
    const modeTxt = currentOption.count_mode === "workday" ? "默认跳过周末与节假日" : "默认含自然日";
    let rangeTxt = "";
    if (currentOption.quota_mode === "fixed" && currentOption.valid_from) {
      rangeTxt = ` · 有效区间 ${currentOption.valid_from} 至 ${currentOption.effective_end || "不限"}`;
    }
    metaHintEl.textContent = `${currentOption.sub_label} · 粒度 ${unitTxt} · ${modeTxt}${rangeTxt}`;
  }

  function updateSummary() {
    const days = getSelectedPayloadDays();
    if (days.length === 0) {
      summaryMainEl.textContent = "请在日历上点选休假日期";
      summarySubEl.textContent = isHalfMode()
        ? "点选起止半天可连选，之后轻点任意上/下午微调"
        : "点选起止日期可连选，之后轻点任意日期剔除或补选";
      saveBtn.disabled = true;
      return;
    }

    const totalVal = days.reduce((acc, d) => acc + d.val, 0);
    const startD = days[0].date;
    const endD = days[days.length - 1].date;
    const spanDays = Math.round((parseIso(endD) - parseIso(startD)) / 86400000) + 1;
    const excludedCount = Math.max(0, spanDays - days.length);

    const splitText = countsSplitEl && countsSplitEl.checked ? " · 占 1 次拆分" : " · 不计拆分次数";
    summaryMainEl.textContent = `实休 ${fmtDaysNum(totalVal)} 天${currentOption && currentOption.quota_mode === "fixed" ? splitText : ""}`;

    const parts = [`${startD} 至 ${endD}`];
    if (excludedCount > 0) parts.push(`已剔除 ${excludedCount} 天`);

    if (currentOption && currentOption.quota_mode === "fixed" && currentOption.valid_to && currentOption.extend_to) {
      let normalSum = 0;
      let extSum = 0;
      days.forEach((d) => {
        if (d.date > currentOption.valid_to) extSum += d.val;
        else normalSum += d.val;
      });
      if (normalSum > 0 && extSum > 0) {
        parts.push(`正常期 ${fmtDaysNum(normalSum)} 天 + 延期期 ${fmtDaysNum(extSum)} 天`);
      } else if (extSum > 0) {
        parts.push(`计入延期期 ${fmtDaysNum(extSum)} 天`);
      }
    }

    summarySubEl.textContent = parts.join(" · ");
    saveBtn.disabled = false;
  }

  function updateMonthEmphasis() {
    const activeYM = ymKey(focusedYear, focusedMonth);
    if (monthTextEl) {
      monthTextEl.textContent = `${focusedYear}年${focusedMonth}月`;
    }
    const cells = gridEl.children;
    for (let i = 0; i < cells.length; i++) {
      const cell = cells[i];
      const isOther = cell.dataset.ym !== activeYM;
      cell.classList.toggle("cal-other-month", isOther);
    }
  }

  function renderContinuousGrid() {
    if (!rangeStartYM || !rangeEndYM) return;
    const halfMode = isHalfMode();
    viewportEl.classList.toggle("half-mode", halfMode);

    const firstDay = new Date(rangeStartYM.year, rangeStartYM.month - 1, 1);
    const startOffset = (firstDay.getDay() + 6) % 7; // Mon=0..Sun=6
    const gridStart = new Date(firstDay);
    gridStart.setDate(gridStart.getDate() - startOffset);

    const lastDay = new Date(rangeEndYM.year, rangeEndYM.month, 0);
    const endOffset = 6 - ((lastDay.getDay() + 6) % 7);
    const gridEnd = new Date(lastDay);
    gridEnd.setDate(gridEnd.getDate() + endOffset);

    const checkedCustomColor = document.querySelector('input[name="custom_color"]:checked');
    const accentColor = (checkedCustomColor && checkedCustomColor.value) || (currentOption && currentOption.color) || "#2563EB";
    const activeYM = ymKey(focusedYear, focusedMonth);
    const frag = document.createDocumentFragment();

    const cur = new Date(gridStart);
    while (cur <= gridEnd) {
      const y = cur.getFullYear();
      const m = cur.getMonth() + 1;
      const d = cur.getDate();
      const ds = isoDate(y, m, d);
      const cellYM = ymKey(y, m);
      const isOtherMonth = cellYM !== activeYM;
      const hol = getCachedHoliday(ds);
      const occ = getOccupiedSet(ds);
      const selSet = selected.get(ds) || new Set();
      const wd = cur.getDay();
      const isWeekend = wd === 0 || wd === 6;
      const outRange = isOutOfQuotaRange(ds);

      const badgeHtml = hol
        ? `<span class="cal-badge ${hol.day_type === "holiday" ? "cal-badge-hol" : "cal-badge-work"}">${
            hol.day_type === "holiday" ? "休" : "班"
          }</span>`
        : "";
      const monthTagHtml = d === 1 ? `<span class="cal-month-tag tnum">${m === 1 ? `${String(y).slice(2)}年1月` : `${m}月`}</span>` : "";

      if (!halfMode) {
        const cell = document.createElement("div");
        cell.className = "cal-cell-full";
        cell.dataset.date = ds;
        cell.dataset.ym = cellYM;
        if (isOtherMonth) cell.classList.add("cal-other-month");
        if (isWeekend) cell.classList.add("weekend");
        if (outRange) cell.classList.add("cal-cell-out");
        if (occ.size > 0) cell.classList.add("occupied");
        if (selSet.size > 0) {
          cell.classList.add("selected");
          cell.style.background = accentColor;
        }
        if (rangeAnchor && rangeAnchor.date === ds) cell.classList.add("anchor");

        cell.innerHTML = `${monthTagHtml}<span class="cal-day-num tnum">${d}</span>${badgeHtml}`;
        cell.addEventListener("click", () => handleFullDayClick(ds));
        frag.appendChild(cell);
      } else {
        const cell = document.createElement("div");
        cell.className = "cal-cell-half";
        cell.dataset.date = ds;
        cell.dataset.ym = cellYM;
        if (isOtherMonth) cell.classList.add("cal-other-month");
        if (outRange) cell.classList.add("cal-cell-out");
        if (selSet.size > 0) cell.classList.add("has-selected");

        const head = document.createElement("div");
        head.className = "cal-half-head";
        const dayText = d === 1 ? `${m}月1` : String(d);
        head.innerHTML = `<span class="tnum" style="font-weight:600;color:${
          isWeekend ? "#9ca3af" : "#111827"
        }">${dayText}</span>${badgeHtml}`;
        head.addEventListener("click", () => handleHalfDayHeaderClick(ds));
        cell.appendChild(head);

        ["AM", "PM"].forEach((half) => {
          const slot = document.createElement("div");
          slot.className = "cal-half-slot";
          slot.textContent = half === "AM" ? "上" : "下";
          if (occ.has(half)) {
            slot.classList.add("occupied");
          } else if (selSet.has(half)) {
            slot.classList.add("selected");
            slot.style.background = accentColor;
          }
          if (rangeAnchor && rangeAnchor.date === ds && rangeAnchor.half === half) {
            slot.classList.add("anchor");
          }
          slot.addEventListener("click", () => handleHalfSlotClick(ds, half));
          cell.appendChild(slot);
        });

        frag.appendChild(cell);
      }

      cur.setDate(cur.getDate() + 1);
    }

    gridEl.innerHTML = "";
    gridEl.appendChild(frag);
  }

  function rerenderKeepingScroll() {
    const savedTop = viewportEl.scrollTop;
    renderContinuousGrid();
    viewportEl.scrollTop = savedTop;
  }

  function scrollToMonth(y, m, behavior) {
    const firstIso = isoDate(y, m, 1);
    const targetCell = gridEl.querySelector(`[data-date="${firstIso}"]`);
    if (!targetCell) return;
    const rowPeek = Math.min(34, Math.round(targetCell.offsetHeight * 0.65));
    const destTop = Math.max(0, targetCell.offsetTop - rowPeek);
    ignoreScrollUntil = Date.now() + (behavior === "smooth" ? 420 : 120);
    if (behavior === "smooth") {
      viewportEl.scrollTo({ top: destTop, behavior: "smooth" });
    } else {
      viewportEl.scrollTop = destTop;
    }
  }

  async function jumpToMonth(y, m, smooth) {
    focusedYear = y;
    focusedMonth = m;
    const targetIdx = ymIndex(y, m);
    const inLoadedSafeZone =
      rangeStartYM &&
      rangeEndYM &&
      targetIdx >= ymIndex(rangeStartYM.year, rangeStartYM.month) + 1 &&
      targetIdx <= ymIndex(rangeEndYM.year, rangeEndYM.month) - 1;

    if (inLoadedSafeZone) {
      updateMonthEmphasis();
      scrollToMonth(y, m, smooth ? "smooth" : "auto");
      return;
    }

    rangeStartYM = addMonthYM(y, m, -2);
    rangeEndYM = addMonthYM(y, m, 2);
    await ensureMonthsRangeLoaded(rangeStartYM, rangeEndYM);
    renderContinuousGrid();
    updateMonthEmphasis();
    scrollToMonth(y, m, "auto");
  }

  async function extendTopMonths() {
    if (isExtending || !rangeStartYM) return;
    isExtending = true;
    try {
      const nextStart = addMonthYM(rangeStartYM.year, rangeStartYM.month, -2);
      const prevEndToFetch = addMonthYM(rangeStartYM.year, rangeStartYM.month, -1);
      await ensureMonthsRangeLoaded(nextStart, prevEndToFetch);
      const prevHeight = viewportEl.scrollHeight;
      const prevTop = viewportEl.scrollTop;
      rangeStartYM = nextStart;
      renderContinuousGrid();
      const delta = viewportEl.scrollHeight - prevHeight;
      ignoreScrollUntil = Date.now() + 100;
      viewportEl.scrollTop = prevTop + delta;
    } finally {
      isExtending = false;
    }
  }

  async function extendBottomMonths() {
    if (isExtending || !rangeEndYM) return;
    isExtending = true;
    try {
      const nextStartToFetch = addMonthYM(rangeEndYM.year, rangeEndYM.month, 1);
      const nextEnd = addMonthYM(rangeEndYM.year, rangeEndYM.month, 2);
      await ensureMonthsRangeLoaded(nextStartToFetch, nextEnd);
      const prevTop = viewportEl.scrollTop;
      rangeEndYM = nextEnd;
      renderContinuousGrid();
      viewportEl.scrollTop = prevTop;
    } finally {
      isExtending = false;
    }
  }

  function detectFocusedMonthFromScroll() {
    if (Date.now() < ignoreScrollUntil) return;
    const midY = viewportEl.scrollTop + viewportEl.clientHeight * 0.44;
    const cells = gridEl.children;
    for (let i = 0; i < cells.length; i += 7) {
      const cell = cells[i];
      const top = cell.offsetTop;
      const bottom = top + cell.offsetHeight + 4;
      if (midY >= top && midY <= bottom) {
        // 用该行周四（第 4 格）代表本周归属月份，跨月首行过渡更自然
        const rep = cells[Math.min(i + 3, cells.length - 1)] || cell;
        const ym = rep.dataset.ym;
        if (ym) {
          const [ny, nm] = ym.split("-").map(Number);
          if (ny !== focusedYear || nm !== focusedMonth) {
            focusedYear = ny;
            focusedMonth = nm;
            updateMonthEmphasis();
          }
        }
        break;
      }
    }

    if (viewportEl.scrollTop < 90) {
      extendTopMonths();
    } else if (viewportEl.scrollHeight - viewportEl.scrollTop - viewportEl.clientHeight < 110) {
      extendBottomMonths();
    }
  }

  viewportEl.addEventListener("scroll", () => {
    if (scrollRafId) return;
    scrollRafId = requestAnimationFrame(() => {
      scrollRafId = null;
      detectFocusedMonthFromScroll();
    });
  });

  if (window.initMonthPicker && monthLabelBtn && monthPickerPanel) {
    window.initMonthPicker({
      triggerEl: monthLabelBtn,
      panelEl: monthPickerPanel,
      getYM: () => ({ year: focusedYear, month: focusedMonth }),
      onSelect: (y, m) => jumpToMonth(y, m, false),
    });
  }

  if (selectEl) {
    selectEl.addEventListener("change", () => {
      const nextOpt = options.find((o) => o.key === selectEl.value) || null;
      const prevHalf = isHalfMode();
      currentOption = nextOpt;
      if (prevHalf && !isHalfMode()) {
        for (const [ds, set] of selected.entries()) {
          if (set.size === 1) selected.set(ds, new Set(["AM", "PM"]));
        }
      }
      updateOptionMeta();
      renderContinuousGrid();
      updateMonthEmphasis();
      scrollToMonth(focusedYear, focusedMonth, "auto");
      updateSummary();
    });
  }

  prevBtn.addEventListener("click", () => {
    const prev = addMonthYM(focusedYear, focusedMonth, -1);
    jumpToMonth(prev.year, prev.month, true);
  });

  nextBtn.addEventListener("click", () => {
    const next = addMonthYM(focusedYear, focusedMonth, 1);
    jumpToMonth(next.year, next.month, true);
  });

  btnClear.addEventListener("click", () => {
    selected.clear();
    rangeAnchor = null;
    rangeFormed = false;
    rerenderKeepingScroll();
    updateSummary();
  });

  btnSkipHol.addEventListener("click", () => {
    const days = getSelectedPayloadDays();
    if (days.length === 0) return;
    const first = days[0];
    const last = days[days.length - 1];
    fillRange(
      { date: first.date, half: first.period === "PM" ? "PM" : "AM" },
      { date: last.date, half: last.period === "AM" ? "AM" : "PM" },
      "workday"
    );
  });

  btnAllDays.addEventListener("click", () => {
    const days = getSelectedPayloadDays();
    if (days.length === 0) return;
    const first = days[0];
    const last = days[days.length - 1];
    fillRange(
      { date: first.date, half: first.period === "PM" ? "PM" : "AM" },
      { date: last.date, half: last.period === "AM" ? "AM" : "PM" },
      "calendar_day"
    );
  });

  if (countsSplitEl) {
    countsSplitEl.addEventListener("change", updateSummary);
  }

  function showError(msg) {
    if (!errorBoxEl) return;
    if (!msg) {
      errorBoxEl.style.display = "none";
      errorBoxEl.textContent = "";
    } else {
      errorBoxEl.style.display = "block";
      errorBoxEl.textContent = msg;
      errorBoxEl.scrollIntoView({ behavior: "smooth", block: "center" });
    }
  }

  async function submitRecord(confirmLastSplit) {
    if (!currentOption) {
      showError("请先在设置中创建假期类型。");
      return;
    }
    const days = getSelectedPayloadDays().map((d) => ({ date: d.date, period: d.period }));
    if (days.length === 0) {
      showError("请先在日历上选择休假日期。");
      return;
    }

    showError("");
    saveBtn.disabled = true;
    saveBtn.textContent = "保存中...";

    try {
      const checkedColor = document.querySelector('input[name="custom_color"]:checked');
      const res = await fetch(submitUrl, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          type_id: currentOption.type_id,
          quota_id: currentOption.quota_id,
          days,
          counts_split: currentOption.quota_mode === "fixed" && countsSplitEl ? countsSplitEl.checked : false,
          remark: remarkEl ? remarkEl.value : "",
          custom_name: customNameEl ? customNameEl.value.trim() : "",
          custom_color: checkedColor ? checkedColor.value : "",
          confirm_last_split: Boolean(confirmLastSplit),
        }),
      });
      const data = await res.json();
      if (data.ok) {
        window.location.href = data.redirect || "/";
        return;
      }
      if (data.needs_confirm && confirmModal && confirmMsgEl) {
        confirmMsgEl.textContent = data.warning;
        confirmModal.classList.add("open");
      } else {
        showError(data.error || "保存失败，请检查填写内容。");
      }
    } catch (err) {
      showError("网络请求失败，请稍后重试。");
    } finally {
      saveBtn.disabled = false;
      saveBtn.textContent = "保存休假";
    }
  }

  saveBtn.addEventListener("click", () => submitRecord(false));
  if (confirmOkBtn) {
    confirmOkBtn.addEventListener("click", () => {
      if (confirmModal) confirmModal.classList.remove("open");
      submitRecord(true);
    });
  }

  document.querySelectorAll('input[name="custom_color"]').forEach((r) => {
    r.addEventListener("change", rerenderKeepingScroll);
  });

  // 初始化连续日历窗口并定位到初始月份
  updateOptionMeta();
  updateSummary();
  jumpToMonth(focusedYear, focusedMonth, false);
})();
