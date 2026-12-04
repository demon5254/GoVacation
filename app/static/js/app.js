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
      if (modal) modal.classList.add("open");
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

  // +加补休：根据“获得日”与默认有效月数自动推算到期日
  function addMonthsISO(isoStr, months) {
    if (!isoStr || !months) return "";
    const parts = isoStr.split("-").map(Number);
    if (parts.length !== 3) return "";
    const total = parts[0] * 12 + (parts[1] - 1) + Number(months);
    const y = Math.floor(total / 12);
    const m = (total % 12) + 1;
    const lastDay = new Date(y, m, 0).getDate();
    const d = Math.min(parts[2], lastDay);
    return `${y}-${String(m).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
  }

  document.querySelectorAll("[data-accrual-earned]").forEach(function (earnedInput) {
    earnedInput.addEventListener("change", function () {
      const months = earnedInput.getAttribute("data-default-months");
      const targetId = earnedInput.getAttribute("data-expiry-target");
      if (!months || !targetId) return;
      const expInput = document.getElementById(targetId);
      if (expInput) {
        expInput.value = addMonthsISO(earnedInput.value, parseInt(months, 10));
      }
    });
  });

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
})();
