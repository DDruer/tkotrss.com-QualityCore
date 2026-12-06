const STORAGE_KEY = "scif_console_state_v1";

const DEFAULT_STATE = {
  activeCompany: "ACME MANUFACTURING",
  loggedInUser: "Quality Lead",
  activeTab: "pfmea",
  items: [
    {
      id: "PFM-101",
      process: "CNC Spindle Calibration",
      failureMode: "Thermal drift during continuous run",
      effect: "Out-of-tolerance bore diameter",
      cause: "Coolant temperature fluctuation",
      sev: 8,
      occ: 4,
      det: 3,
      action: "Add closed-loop chiller sensor & 2-hr offset check"
    },
    {
      id: "PFM-102",
      process: "Torque Fastening Station",
      failureMode: "Under-torqued flange bolt",
      effect: "Assembly vibration / joint loosening",
      cause: "Air line pressure drop",
      sev: 9,
      occ: 3,
      det: 2,
      action: "Install digital pressure alarm interlock"
    },
    {
      id: "PFM-103",
      process: "Final Optical Inspection",
      failureMode: "Surface scratch missed under glare",
      effect: "Cosmetic rejection at customer dock",
      cause: "Uneven overhead lighting angle",
      sev: 5,
      occ: 5,
      det: 4,
      action: "Standardize diffused LED dome lighting"
    }
  ]
};

function loadState() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return structuredClone(DEFAULT_STATE);
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      throw new TypeError("Saved SCIF Console state must be an object.");
    }

    const items = Array.isArray(parsed.items)
      ? parsed.items.map(normalizeItem).filter(Boolean)
      : structuredClone(DEFAULT_STATE.items);

    return {
      activeCompany: typeof parsed.activeCompany === "string" ? parsed.activeCompany : DEFAULT_STATE.activeCompany,
      loggedInUser: typeof parsed.loggedInUser === "string" ? parsed.loggedInUser : DEFAULT_STATE.loggedInUser,
      activeTab: ["pfmea", "overview"].includes(parsed.activeTab) ? parsed.activeTab : DEFAULT_STATE.activeTab,
      items
    };
  } catch (error) {
    console.warn("Could not load saved SCIF Console state; using sample data.", error);
    return structuredClone(DEFAULT_STATE);
  }
}

function normalizeItem(item) {
  if (!item || typeof item !== "object" || Array.isArray(item)) return null;

  const ratings = ["sev", "occ", "det"].map((key) => Number(item[key]));
  const textFields = ["id", "process", "failureMode", "effect", "cause"];
  if (
    textFields.some((key) => typeof item[key] !== "string" || !item[key].trim()) ||
    ratings.some((rating) => !Number.isInteger(rating) || rating < 1 || rating > 10)
  ) {
    return null;
  }

  return {
    id: item.id,
    process: item.process,
    failureMode: item.failureMode,
    effect: item.effect,
    cause: item.cause,
    sev: ratings[0],
    occ: ratings[1],
    det: ratings[2],
    action: typeof item.action === "string" ? item.action : ""
  };
}

let state = loadState();

function saveState() {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
  } catch (error) {
    console.error("Could not save SCIF Console state to local storage.", error);
  }
}

function getNextItemId() {
  const highestId = state.items.reduce((highest, item) => {
    const match = /^PFM-(\d+)$/i.exec(item.id);
    return match ? Math.max(highest, Number(match[1])) : highest;
  }, 100);
  return `PFM-${highestId + 1}`;
}

function calcRpn(item) {
  const s = Number(item.sev) || 1;
  const o = Number(item.occ) || 1;
  const d = Number(item.det) || 1;
  return s * o * d;
}

function rpnBadge(rpn) {
  if (rpn >= 120) return `<span class="badge rpn-high">HIGH (${rpn})</span>`;
  if (rpn >= 60) return `<span class="badge rpn-med">MED (${rpn})</span>`;
  return `<span class="badge rpn-low">LOW (${rpn})</span>`;
}

function updatePfmeaPrintHeader() {
  const metaEl = document.getElementById("pfmeaPrintMeta");
  if (!metaEl) return;
  const companyText = String(state.activeCompany || "—").toUpperCase();
  const operatorText = String(state.loggedInUser || "—");
  const printedAt = new Date().toLocaleString();
  metaEl.textContent = `Company: ${companyText}  |  Operator: ${operatorText}  |  Printed: ${printedAt}`;
}

function renderKpis() {
  const rpns = state.items.map(calcRpn);
  const total = state.items.length;
  const high = rpns.filter((r) => r >= 120).length;
  const med = rpns.filter((r) => r >= 60 && r < 120).length;
  const avg = total ? (rpns.reduce((a, b) => a + b, 0) / total).toFixed(1) : "0.0";

  document.getElementById("kpiTotal").textContent = total;
  document.getElementById("kpiHigh").textContent = high;
  document.getElementById("kpiMed").textContent = med;
  document.getElementById("kpiAvg").textContent = avg;
}

function renderTable() {
  const tbody = document.getElementById("pfmeaTableBody");
  if (!tbody) return;

  tbody.innerHTML = state.items
    .map((item, idx) => {
      const rpn = calcRpn(item);
      return `
        <tr>
          <td><strong>${escapeHtml(item.id)}</strong></td>
          <td>${escapeHtml(item.process)}</td>
          <td>${escapeHtml(item.failureMode)}</td>
          <td>${escapeHtml(item.effect)}</td>
          <td>${escapeHtml(item.cause)}</td>
          <td>${item.sev}</td>
          <td>${item.occ}</td>
          <td>${item.det}</td>
          <td>${rpnBadge(rpn)}</td>
          <td>${escapeHtml(item.action || "—")}</td>
          <td class="no-print"><button type="button" data-del="${idx}">Remove</button></td>
        </tr>
      `;
    })
    .join("");

  tbody.querySelectorAll("button[data-del]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const idx = Number(btn.getAttribute("data-del"));
      state.items.splice(idx, 1);
      saveState();
      renderAll();
    });
  });
}

function drawChartsCanvas() {
  const canvas = document.getElementById("rpnChartCanvas");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  const dpr = window.devicePixelRatio || 1;
  const rect = canvas.getBoundingClientRect();
  const width = Math.max(300, rect.width || 600);
  const height = 220;

  canvas.width = width * dpr;
  canvas.height = height * dpr;
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, width, height);

  ctx.fillStyle = "#0f172a";
  ctx.fillRect(0, 0, width, height);

  if (!state.items.length) {
    ctx.fillStyle = "#94a3b8";
    ctx.font = "14px sans-serif";
    ctx.fillText("No PFMEA rows to chart.", 20, 40);
    return;
  }

  const maxRpn = Math.max(200, ...state.items.map(calcRpn));
  const barGap = 16;
  const margin = { top: 24, right: 20, bottom: 42, left: 45 };
  const plotW = width - margin.left - margin.right;
  const plotH = height - margin.top - margin.bottom;
  const barW = Math.max(24, Math.min(80, (plotW - barGap * (state.items.length - 1)) / state.items.length));

  ctx.strokeStyle = "#334155";
  ctx.beginPath();
  ctx.moveTo(margin.left, margin.top);
  ctx.lineTo(margin.left, margin.top + plotH);
  ctx.lineTo(margin.left + plotW, margin.top + plotH);
  ctx.stroke();

  state.items.forEach((item, i) => {
    const rpn = calcRpn(item);
    const h = (rpn / maxRpn) * plotH;
    const x = margin.left + i * (barW + barGap);
    const y = margin.top + plotH - h;

    ctx.fillStyle = rpn >= 120 ? "#ef4444" : rpn >= 60 ? "#f59e0b" : "#22c55e";
    ctx.fillRect(x, y, barW, h);

    ctx.fillStyle = "#f8fafc";
    ctx.font = "bold 12px sans-serif";
    ctx.fillText(String(rpn), x + 4, y - 6);

    ctx.fillStyle = "#cbd5e1";
    ctx.font = "11px sans-serif";
    ctx.fillText(item.id, x, margin.top + plotH + 16);
  });
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function setActiveTab(tabName) {
  state.activeTab = tabName;
  saveState();
  document.querySelectorAll(".tab-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === tabName);
  });
  document.getElementById("tabPfmea")?.classList.toggle("hidden", tabName !== "pfmea");
  document.getElementById("tabOverview")?.classList.toggle("hidden", tabName !== "overview");
  drawChartsCanvas();
}

function renderAll() {
  const companyInput = document.getElementById("companyInput");
  const operatorInput = document.getElementById("operatorInput");
  if (companyInput && document.activeElement !== companyInput) {
    companyInput.value = state.activeCompany;
  }
  if (operatorInput && document.activeElement !== operatorInput) {
    operatorInput.value = state.loggedInUser;
  }

  renderKpis();
  renderTable();
  updatePfmeaPrintHeader();
  drawChartsCanvas();
}

document.addEventListener("DOMContentLoaded", () => {
  document.getElementById("companyInput")?.addEventListener("input", (e) => {
    state.activeCompany = e.target.value;
    saveState();
    updatePfmeaPrintHeader();
  });

  document.getElementById("operatorInput")?.addEventListener("input", (e) => {
    state.loggedInUser = e.target.value;
    saveState();
    updatePfmeaPrintHeader();
  });

  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => setActiveTab(btn.dataset.tab));
  });

  document.getElementById("addPfmeaForm")?.addEventListener("submit", (e) => {
    e.preventDefault();
    const newItem = {
      id: getNextItemId(),
      process: document.getElementById("fProcess").value.trim(),
      failureMode: document.getElementById("fMode").value.trim(),
      effect: document.getElementById("fEffect").value.trim(),
      cause: document.getElementById("fCause").value.trim(),
      sev: Math.min(10, Math.max(1, Number(document.getElementById("fSev").value) || 1)),
      occ: Math.min(10, Math.max(1, Number(document.getElementById("fOcc").value) || 1)),
      det: Math.min(10, Math.max(1, Number(document.getElementById("fDet").value) || 1)),
      action: document.getElementById("fAction").value.trim()
    };
    state.items.push(newItem);
    saveState();
    e.target.reset();
    document.getElementById("fSev").value = "5";
    document.getElementById("fOcc").value = "5";
    document.getElementById("fDet").value = "5";
    renderAll();
  });

  document.getElementById("exportJsonBtn")?.addEventListener("click", () => {
    const blob = new Blob([JSON.stringify(state, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "scif-pfmea-report.json";
    a.click();
    URL.revokeObjectURL(url);
  });

  document.getElementById("resetDemoBtn")?.addEventListener("click", () => {
    state = structuredClone(DEFAULT_STATE);
    saveState();
    renderAll();
  });

  document.getElementById("printPfmeaReportBtn")?.addEventListener("click", () => {
    const pfmeaTab = document.getElementById("tabPfmea");
    const wasHidden = pfmeaTab ? pfmeaTab.classList.contains("hidden") : false;
    if (wasHidden && pfmeaTab) {
      pfmeaTab.classList.remove("hidden");
    }
    updatePfmeaPrintHeader();
    drawChartsCanvas();
    window.print();
    if (wasHidden && pfmeaTab) {
      pfmeaTab.classList.add("hidden");
    }
  });

  setActiveTab(state.activeTab || "pfmea");
  renderAll();
});