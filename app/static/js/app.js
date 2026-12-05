(function () {
  // 顶部折叠抽屉菜单
  const openBtn = document.getElementById("drawer-open-btn");
  const closeBtn = document.getElementById("drawer-close-btn");
  const drawer = document.getElementById("nav-drawer");
  const backdrop = document.getElementById("drawer-backdrop");

  function openDrawer() {
    if (!drawer || !backdrop) return;
    drawer.classList.add("open");
    backdrop.classList.add("open");
  }

  function closeDrawer() {
    if (!drawer || !backdrop) return;
    drawer.classList.remove("open");
    backdrop.classList.remove("open");
  }

  if (openBtn) openBtn.addEventListener("click", openDrawer);
  if (closeBtn) closeBtn.addEventListener("click", closeDrawer);
  if (backdrop) backdrop.addEventListener("click", closeDrawer);
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") closeDrawer();
  });

  // 通用 Modal 开关
  document.querySelectorAll("[data-open-modal]").forEach(function (btn) {
    btn.addEventListener("click", function (e) {
      e.preventDefault();
      e.stopPropagation();
      const targetId = btn.getAttribute("data-open-modal");
      const modal = document.getElementById(targetId);
      if (modal) {
        modal.classList.add("open");
        // 打开弹窗时触发内部可滚动日历重新定位
        modal.dispatchEvent(new CustomEvent("gv:modal-opened"));
      }
    });
  });

  document.querySelectorAll("[data-close-modal]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      const modal = btn.closest(".modal-backdrop");
      if (modal) modal.classList.remove("open");
    });
  });

  document.querySelectorAll(".modal-backdrop").forEach(function (bg) {
    bg.addEventListener("click", function (e) {
      if (e.target === bg) bg.classList.remove("open");
    });
  });

  // 顶部浮动提示弹框（10s 自动关闭 + 支持手动 × 关闭 + 清理地址栏 msg/err 参数）
  const toasts = document.querySelectorAll("[data-auto-toast]");
  if (toasts.length > 0) {
    toasts.forEach(function (toast) {
      let closed = false;
      function dismiss() {
        if (closed) return;
        closed = true;
        toast.classList.add("closing");
        setTimeout(function () {
          toast.remove();
        }, 220);
      }
      const closeBtnEl = toast.querySelector("[data-close-toast]");
      if (closeBtnEl) closeBtnEl.addEventListener("click", dismiss);

      const seconds = parseInt(toast.getAttribute("data-auto-toast") || "10", 10);
      const timerEl = toast.querySelector("[data-toast-countdown]");
      let left = isNaN(seconds) ? 10 : seconds;
      if (timerEl) timerEl.textContent = left + "s";

      const tick = setInterval(function () {
        left -= 1;
        if (left <= 0) {
          clearInterval(tick);
          dismiss();
        } else if (timerEl) {
          timerEl.textContent = left + "s";
        }
      }, 1000);
    });

    try {
      const url = new URL(window.location.href);
      if (url.searchParams.has("msg") || url.searchParams.has("err")) {
        url.searchParams.delete("msg");
        url.searchParams.delete("err");
        window.history.replaceState({}, "", url.pathname + url.search + url.hash);
      }
    } catch (e) {}
  }

  // 月份加减工具
  window.addMonthsISO = function addMonthsISO(isoStr, months) {
    if (!isoStr || !months || months <= 0) return "";
    const parts = isoStr.split("-").map(Number);
    if (parts.length !== 3) return "";
    const total = parts[0] * 12 + (parts[1] - 1) + Number(months);
    const y = Math.floor(total / 12);
    const m = (total % 12) + 1;
    const lastDay = new Date(y, m, 0).getDate();
    const d = Math.min(parts[2], lastDay);
    return `${y}-${String(m).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
  };

  // 通用点击月份快速选择年月面板
  window.initMonthPicker = function initMonthPicker(cfg) {
    const triggerEl = cfg.triggerEl;
    const panelEl = cfg.panelEl;
    if (!triggerEl || !panelEl) return null;

    const now = new Date();
    const todayY = now.getFullYear();
    const todayM = now.getMonth() + 1;
    let pickerYear = cfg.getYM().year;

    function renderPanel() {
      const cur = cfg.getYM();
      let monthsHtml = "";
      for (let m = 1; m <= 12; m++) {
        const isCur = pickerYear === cur.year && m === cur.month;
        const isToday = pickerYear === todayY && m === todayM;
        monthsHtml += `<button type="button" class="month-picker-item tnum ${isCur ? "active" : ""} ${isToday ? "is-today" : ""}" data-pick-month="${m}">${m}月</button>`;
      }
      panelEl.innerHTML = `
        <div class="month-picker-head">
          <button type="button" class="btn btn-xs" data-pick-year-delta="-1">上一年</button>
          <span class="month-picker-year tnum">${pickerYear}年</span>
          <div class="row-wrap" style="gap: 4px;">
            <button type="button" class="btn btn-xs" data-pick-today="1">本月</button>
            <button type="button" class="btn btn-xs" data-pick-year-delta="1">下一年</button>
          </div>
        </div>
        <div class="month-picker-grid">${monthsHtml}</div>
      `;

      panelEl.querySelectorAll("[data-pick-year-delta]").forEach(function (btn) {
        btn.addEventListener("click", function (e) {
          e.stopPropagation();
          pickerYear += parseInt(btn.getAttribute("data-pick-year-delta"), 10);
          renderPanel();
        });
      });

      const todayBtn = panelEl.querySelector("[data-pick-today]");
      if (todayBtn) {
        todayBtn.addEventListener("click", function (e) {
          e.stopPropagation();
          closePanel();
          cfg.onSelect(todayY, todayM);
        });
      }

      panelEl.querySelectorAll("[data-pick-month]").forEach(function (btn) {
        btn.addEventListener("click", function (e) {
          e.stopPropagation();
          const m = parseInt(btn.getAttribute("data-pick-month"), 10);
          closePanel();
          cfg.onSelect(pickerYear, m);
        });
      });
    }

    function openPanel() {
      pickerYear = cfg.getYM().year;
      renderPanel();
      panelEl.classList.add("open");
      triggerEl.setAttribute("aria-expanded", "true");
    }

    function closePanel() {
      panelEl.classList.remove("open");
      triggerEl.setAttribute("aria-expanded", "false");
    }

    triggerEl.addEventListener("click", function (e) {
      e.stopPropagation();
      if (panelEl.classList.contains("open")) closePanel();
      else openPanel();
    });

    document.addEventListener("click", function (e) {
      if (panelEl.classList.contains("open") && !panelEl.contains(e.target) && e.target !== triggerEl && !triggerEl.contains(e.target)) {
        closePanel();
      }
    });

    return { close: closePanel, open: openPanel };
  };

  // 通用上下连续滑动多选日历组件（支持点击月份直选、相邻月灰度显示、多选日期）
  window.initScrollMultiCalendar = function initScrollMultiCalendar(cfg) {
    const viewportEl = cfg.viewportEl;
    const gridEl = cfg.gridEl;
    const monthBtn = cfg.monthBtn;
    const monthTextEl = cfg.monthTextEl;
    const monthPickerPanel = cfg.monthPickerPanel;
    const prevBtn = cfg.prevBtn;
    const nextBtn = cfg.nextBtn;
    if (!viewportEl || !gridEl) return null;

    const selectedDates = new Set(cfg.initialDates || []);
    const badgesMap = cfg.badgesMap || {};
    let focusedYear = cfg.initYear;
    let focusedMonth = cfg.initMonth;
    let rangeStartYM = null;
    let rangeEndYM = null;
    let ignoreScrollUntil = 0;
    let scrollRafId = null;
    let isExtending = false;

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

    function updateMonthEmphasis() {
      const activeYM = ymKey(focusedYear, focusedMonth);
      if (monthTextEl) monthTextEl.textContent = `${focusedYear}年${focusedMonth}月`;
      const cells = gridEl.children;
      for (let i = 0; i < cells.length; i++) {
        cells[i].classList.toggle("cal-other-month", cells[i].dataset.ym !== activeYM);
      }
    }

    function renderGrid() {
      if (!rangeStartYM || !rangeEndYM) return;
      const firstDay = new Date(rangeStartYM.year, rangeStartYM.month - 1, 1);
      const startOffset = (firstDay.getDay() + 6) % 7;
      const gridStart = new Date(firstDay);
      gridStart.setDate(gridStart.getDate() - startOffset);

      const lastDay = new Date(rangeEndYM.year, rangeEndYM.month, 0);
      const endOffset = 6 - ((lastDay.getDay() + 6) % 7);
      const gridEnd = new Date(lastDay);
      gridEnd.setDate(gridEnd.getDate() + endOffset);

      const activeYM = ymKey(focusedYear, focusedMonth);
      const accent = typeof cfg.getAccentColor === "function" ? cfg.getAccentColor() : "#2563EB";
      const minCellH = cfg.compact ? "40px" : "44px";
      const frag = document.createDocumentFragment();

      const cur = new Date(gridStart);
      while (cur <= gridEnd) {
        const y = cur.getFullYear();
        const m = cur.getMonth() + 1;
        const d = cur.getDate();
        const ds = isoDate(y, m, d);
        const cellYM = ymKey(y, m);
        const isWeekend = cur.getDay() === 0 || cur.getDay() === 6;
        const isSelected = selectedDates.has(ds);
        const badge = badgesMap[ds] || null;

        const cell = document.createElement("div");
        cell.className = "cal-cell-full";
        cell.style.minHeight = minCellH;
        cell.dataset.date = ds;
        cell.dataset.ym = cellYM;
        if (cellYM !== activeYM) cell.classList.add("cal-other-month");
        if (isWeekend) cell.classList.add("weekend");
        if (isSelected) {
          cell.classList.add("selected");
          cell.style.background = accent;
        }

        const monthTagHtml = d === 1
          ? `<span class="cal-month-tag tnum">${m === 1 ? `${String(y).slice(2)}年1月` : `${m}月`}</span>`
          : "";
        const badgeHtml = badge
          ? `<span class="cal-badge ${badge.day_type === "holiday" ? "cal-badge-hol" : "cal-badge-work"}">${badge.day_type === "holiday" ? "休" : "班"}</span>`
          : "";

        cell.innerHTML = `${monthTagHtml}<span class="cal-day-num tnum">${d}</span>${badgeHtml}`;
        cell.addEventListener("click", function () {
          if (selectedDates.has(ds)) selectedDates.delete(ds);
          else selectedDates.add(ds);
          rerenderKeepingScroll();
          if (typeof cfg.onChange === "function") cfg.onChange(getSortedDates());
        });
        frag.appendChild(cell);

        cur.setDate(cur.getDate() + 1);
      }

      gridEl.innerHTML = "";
      gridEl.appendChild(frag);
    }

    function rerenderKeepingScroll() {
      const top = viewportEl.scrollTop;
      renderGrid();
      viewportEl.scrollTop = top;
    }

    function scrollToMonth(y, m, behavior) {
      const targetCell = gridEl.querySelector(`[data-date="${isoDate(y, m, 1)}"]`);
      if (!targetCell) return;
      const rowPeek = Math.min(28, Math.round(targetCell.offsetHeight * 0.6));
      const destTop = Math.max(0, targetCell.offsetTop - rowPeek);
      ignoreScrollUntil = Date.now() + (behavior === "smooth" ? 380 : 120);
      if (behavior === "smooth") viewportEl.scrollTo({ top: destTop, behavior: "smooth" });
      else viewportEl.scrollTop = destTop;
    }

    function jumpToMonth(y, m, smooth) {
      focusedYear = y;
      focusedMonth = m;
      const targetIdx = ymIndex(y, m);
      const inSafeZone =
        rangeStartYM &&
        rangeEndYM &&
        targetIdx >= ymIndex(rangeStartYM.year, rangeStartYM.month) + 1 &&
        targetIdx <= ymIndex(rangeEndYM.year, rangeEndYM.month) - 1;

      if (inSafeZone) {
        updateMonthEmphasis();
        scrollToMonth(y, m, smooth ? "smooth" : "auto");
        return;
      }

      rangeStartYM = addMonthYM(y, m, -2);
      rangeEndYM = addMonthYM(y, m, 2);
      renderGrid();
      updateMonthEmphasis();
      scrollToMonth(y, m, "auto");
    }

    function extendTop() {
      if (isExtending || !rangeStartYM) return;
      isExtending = true;
      const prevHeight = viewportEl.scrollHeight;
      const prevTop = viewportEl.scrollTop;
      rangeStartYM = addMonthYM(rangeStartYM.year, rangeStartYM.month, -2);
      renderGrid();
      const delta = viewportEl.scrollHeight - prevHeight;
      ignoreScrollUntil = Date.now() + 100;
      viewportEl.scrollTop = prevTop + delta;
      isExtending = false;
    }

    function extendBottom() {
      if (isExtending || !rangeEndYM) return;
      isExtending = true;
      const prevTop = viewportEl.scrollTop;
      rangeEndYM = addMonthYM(rangeEndYM.year, rangeEndYM.month, 2);
      renderGrid();
      viewportEl.scrollTop = prevTop;
      isExtending = false;
    }

    function detectFocusedFromScroll() {
      if (Date.now() < ignoreScrollUntil) return;
      const midY = viewportEl.scrollTop + viewportEl.clientHeight * 0.44;
      const cells = gridEl.children;
      for (let i = 0; i < cells.length; i += 7) {
        const cell = cells[i];
        const top = cell.offsetTop;
        const bottom = top + cell.offsetHeight + 4;
        if (midY >= top && midY <= bottom) {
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
      if (viewportEl.scrollTop < 80) extendTop();
      else if (viewportEl.scrollHeight - viewportEl.scrollTop - viewportEl.clientHeight < 100) extendBottom();
    }

    viewportEl.addEventListener("scroll", function () {
      if (scrollRafId) return;
      scrollRafId = requestAnimationFrame(function () {
        scrollRafId = null;
        detectFocusedFromScroll();
      });
    });

    if (prevBtn) {
      prevBtn.addEventListener("click", function () {
        const p = addMonthYM(focusedYear, focusedMonth, -1);
        jumpToMonth(p.year, p.month, true);
      });
    }
    if (nextBtn) {
      nextBtn.addEventListener("click", function () {
        const n = addMonthYM(focusedYear, focusedMonth, 1);
        jumpToMonth(n.year, n.month, true);
      });
    }
    if (monthBtn && monthPickerPanel) {
      window.initMonthPicker({
        triggerEl: monthBtn,
        panelEl: monthPickerPanel,
        getYM: function () { return { year: focusedYear, month: focusedMonth }; },
        onSelect: function (y, m) { jumpToMonth(y, m, false); },
      });
    }

    function getSortedDates() {
      return Array.from(selectedDates).sort();
    }

    jumpToMonth(focusedYear, focusedMonth, false);
    if (typeof cfg.onChange === "function") cfg.onChange(getSortedDates());

    return {
      getDates: getSortedDates,
      removeDate: function (ds) {
        selectedDates.delete(ds);
        rerenderKeepingScroll();
        if (typeof cfg.onChange === "function") cfg.onChange(getSortedDates());
      },
      clear: function () {
        selectedDates.clear();
        rerenderKeepingScroll();
        if (typeof cfg.onChange === "function") cfg.onChange(getSortedDates());
      },
      refreshStyle: function () {
        rerenderKeepingScroll();
      },
      recenter: function () {
        scrollToMonth(focusedYear, focusedMonth, "auto");
      },
    };
  };

  // 自动初始化所有补休多选获得日表单（首页弹窗 + 补休明细页）
  document.querySelectorAll("[data-accrual-multi-form]").forEach(function (form) {
    const todayIso = form.getAttribute("data-today") || "";
    const parts = todayIso.split("-").map(Number);
    const initY = parts.length === 3 ? parts[0] : new Date().getFullYear();
    const initM = parts.length === 3 ? parts[1] : new Date().getMonth() + 1;

    const datesInput = form.querySelector("[data-accrual-dates-input]");
    const monthsInput = form.querySelector("[data-accrual-months-input]");
    const daysInput = form.querySelector("[data-accrual-days-input]");
    const summaryEl = form.querySelector("[data-accrual-summary]");
    const chipsEl = form.querySelector("[data-accrual-chips]");
    const clearBtn = form.querySelector("[data-accrual-clear]");
    const submitBtn = form.querySelector("[data-accrual-submit]");

    function renderSummaryAndChips(dates, calApi) {
      if (datesInput) datesInput.value = dates.join(",");
      const monthsVal = monthsInput && monthsInput.value ? parseInt(monthsInput.value, 10) : 0;
      const perDay = daysInput && daysInput.value ? parseFloat(daysInput.value) : 0;
      const totalDays = perDay > 0 ? Math.round(perDay * dates.length * 10) / 10 : 0;

      if (summaryEl) {
        if (dates.length === 0) {
          summaryEl.textContent = "请在下方日历点选获得日（可多选）";
        } else {
          const totalTxt = totalDays > 0 ? `，共 ${totalDays} 天` : "";
          const expTxt = monthsVal > 0 ? ` · ${monthsVal} 个月后失效` : " · 永不过期";
          summaryEl.textContent = `已选 ${dates.length} 个获得日${totalTxt}${expTxt}`;
        }
      }
      if (submitBtn) submitBtn.disabled = dates.length === 0;

      if (chipsEl) {
        chipsEl.innerHTML = "";
        dates.forEach(function (ds) {
          const exp = monthsVal > 0 ? window.addMonthsISO(ds, monthsVal) : "";
          const chip = document.createElement("span");
          chip.className = "date-chip tnum";
          chip.innerHTML = `${ds}${exp ? ` → ${exp}` : ""} <button type="button" aria-label="移除 ${ds}">×</button>`;
          chip.querySelector("button").addEventListener("click", function () {
            if (calApi) calApi.removeDate(ds);
          });
          chipsEl.appendChild(chip);
        });
      }
    }

    let calApi = null;
    calApi = window.initScrollMultiCalendar({
      viewportEl: form.querySelector("[data-cal-viewport]"),
      gridEl: form.querySelector("[data-cal-grid]"),
      monthBtn: form.querySelector("[data-cal-month-btn]"),
      monthTextEl: form.querySelector("[data-cal-month-text]"),
      monthPickerPanel: form.querySelector("[data-cal-month-picker]"),
      prevBtn: form.querySelector("[data-cal-prev]"),
      nextBtn: form.querySelector("[data-cal-next]"),
      initYear: initY,
      initMonth: initM,
      initialDates: todayIso ? [todayIso] : [],
      compact: true,
      getAccentColor: function () { return "#0D9488"; },
      onChange: function (dates) {
        renderSummaryAndChips(dates, calApi);
      },
    });

    if (monthsInput) {
      monthsInput.addEventListener("input", function () {
        if (calApi) renderSummaryAndChips(calApi.getDates(), calApi);
      });
    }
    if (daysInput) {
      daysInput.addEventListener("input", function () {
        if (calApi) renderSummaryAndChips(calApi.getDates(), calApi);
      });
    }
    if (clearBtn) {
      clearBtn.addEventListener("click", function () {
        if (calApi) calApi.clear();
      });
    }

    const parentModal = form.closest(".modal-backdrop");
    if (parentModal && calApi) {
      parentModal.addEventListener("gv:modal-opened", function () {
        requestAnimationFrame(function () {
          calApi.recenter();
        });
      });
    }
  });
})();
