(() => {
  "use strict";

  const CAT_COLORS = {
    video: "#f43f5e",
    archive: "#f59e0b",
    app: "#8b5cf6",
    image: "#06b6d4",
    audio: "#ec4899",
    document: "#3b82f6",
    code: "#10b981",
    system: "#64748b",
    other: "#94a3b8",
  };

  const state = {
    drives: [],
    quickFolders: [],
    selectedTargets: [],
    scanStatus: "idle",
    summary: null,
    pollTimer: null,
    activeTab: "files",
    filesQuery: {
      offset: 0,
      limit: 100,
      q: "",
      drive: "",
      category: "",
      ext: "",
      min_size: 0,
      sort: "size_desc",
    },
    filesTotalMatched: 0,
    folderCurrentPath: "",
    treemapMode: "folders",
    treemapData: { top_files: [], top_folders: [] },
    junkQuery: {
      offset: 0,
      limit: 100,
      group: "",
      safety: "",
      q: "",
    },
    junkTotalMatched: 0,
    junkItemsCurrentPage: [],
    selectedJunkMap: new Map(), // path -> size_bytes
    pendingTrashPath: "",
    pendingTrashBatch: [],
  };

  const $ = (id) => document.getElementById(id);

  function formatBytes(bytes) {
    if (!bytes || bytes <= 0) return "0 B";
    const units = ["B", "KB", "MB", "GB", "TB", "PB"];
    const exp = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
    const val = bytes / Math.pow(1024, exp);
    return `${val >= 100 || exp === 0 ? val.toFixed(0) : val.toFixed(2).replace(".", ",")} ${units[exp]}`;
  }

  function formatNum(num) {
    return new Intl.NumberFormat("pt-BR").format(num || 0);
  }

  function formatDate(epoch) {
    if (!epoch) return "—";
    const d = new Date(epoch * 1000);
    return d.toLocaleDateString("pt-BR");
  }

  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function showToast(message, type = "info") {
    const container = $("toastContainer");
    const toast = document.createElement("div");
    toast.className = `toast ${type}`;
    toast.textContent = message;
    container.appendChild(toast);
    setTimeout(() => toast.remove(), 3400);
  }

  async function api(url, options = {}) {
    const res = await fetch(url, {
      headers: { "Content-Type": "application/json" },
      ...options,
    });
    const data = await res.json();
    if (!res.ok && data.error) {
      throw new Error(data.error);
    }
    return data;
  }

  // --- Target Selection ---

  function normalizePath(p) {
    return p.trim().replace(/[\\/]+$/, (m, offset, str) => {
      if (offset === 2 && str[1] === ":") return "\\";
      return "";
    });
  }

  function hasTarget(path) {
    const low = path.toLowerCase();
    return state.selectedTargets.some((t) => t.toLowerCase() === low);
  }

  function toggleTarget(path) {
    const clean = path.length === 2 && path[1] === ":" ? `${path}\\` : path;
    const low = clean.toLowerCase();
    const idx = state.selectedTargets.findIndex((t) => t.toLowerCase() === low);
    if (idx >= 0) {
      state.selectedTargets.splice(idx, 1);
    } else {
      state.selectedTargets.push(clean);
    }
    renderTargetControls();
  }

  function addTarget(path) {
    const trimmed = path.trim();
    if (!trimmed) return;
    const clean = trimmed.length === 2 && trimmed[1] === ":" ? `${trimmed}\\` : trimmed;
    if (!hasTarget(clean)) {
      state.selectedTargets.push(clean);
      renderTargetControls();
    }
  }

  function renderTargetControls() {
    const drivesGrid = $("drivesGrid");
    drivesGrid.innerHTML = state.drives
      .map((d) => {
        const selected = hasTarget(d.path);
        const barClass = d.used_percent >= 85 ? "drive-bar-fill high" : "drive-bar-fill";
        return `
          <button class="drive-card ${selected ? "selected" : ""}" data-drive="${escapeHtml(d.path)}">
            <div class="drive-card-top">
              <span class="drive-letter">💽 ${escapeHtml(d.path)} <span class="muted small">${escapeHtml(d.label)}</span></span>
              <span class="drive-fs">${escapeHtml(d.filesystem || "Disco")}</span>
            </div>
            <div class="drive-bar-track">
              <div class="${barClass}" style="width: ${Math.min(100, d.used_percent)}%"></div>
            </div>
            <div class="drive-usage-text">
              <span>${formatBytes(d.used_bytes)} usados</span>
              <span>${formatBytes(d.free_bytes)} livres (${d.used_percent}%)</span>
            </div>
          </button>
        `;
      })
      .join("");

    drivesGrid.querySelectorAll(".drive-card").forEach((btn) => {
      btn.addEventListener("click", () => toggleTarget(btn.dataset.drive));
    });

    const quickWrap = $("quickFolders");
    quickWrap.innerHTML = state.quickFolders
      .map((f) => {
        const selected = hasTarget(f.path);
        return `<button class="chip-btn ${selected ? "selected" : ""}" data-qpath="${escapeHtml(f.path)}">${escapeHtml(f.label)}</button>`;
      })
      .join("");

    quickWrap.querySelectorAll(".chip-btn").forEach((btn) => {
      btn.addEventListener("click", () => toggleTarget(btn.dataset.qpath));
    });

    const chipsWrap = $("selectedTargetsChips");
    if (state.selectedTargets.length === 0) {
      chipsWrap.innerHTML = `<span class="muted small">Nenhum selecionado (clique em um disco, pasta ou "Selecionar Todo o PC")</span>`;
    } else {
      chipsWrap.innerHTML = state.selectedTargets
        .map(
          (t) => `
            <span class="target-chip">
              <span class="mono">${escapeHtml(t)}</span>
              <button type="button" data-remove="${escapeHtml(t)}" aria-label="Remover">×</button>
            </span>
          `
        )
        .join("");

      chipsWrap.querySelectorAll("button[data-remove]").forEach((btn) => {
        btn.addEventListener("click", () => toggleTarget(btn.dataset.remove));
      });
    }
  }

  // --- Scan Lifecycle ---

  function setStatusPill(status, text) {
    const pill = $("statusBadge");
    pill.className = `status-pill status-${status}`;
    $("statusText").textContent = text;
  }

  async function startScan(mode = "custom") {
    let targets = state.selectedTargets;
    if (mode === "all") {
      targets = state.drives.map((d) => d.path);
      state.selectedTargets = [...targets];
      renderTargetControls();
    }
    if (!targets.length) {
      showToast("Selecione ao menos um disco ou pasta para analisar.", "error");
      return;
    }

    try {
      const res = await api("/api/scan", {
        method: "POST",
        body: JSON.stringify({ targets }),
      });
      if (!res.ok) {
        showToast(res.message || "Não foi possível iniciar.", "error");
        return;
      }
      $("welcomeState").classList.add("hidden");
      $("progressPanel").classList.remove("hidden");
      $("btnStartScan").disabled = true;
      $("btnScanAll").disabled = true;
      $("btnCancelScan").classList.remove("hidden");
      setStatusPill("scanning", "Escaneando...");
      startPolling();
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function cancelScan() {
    try {
      await api("/api/scan/cancel", { method: "POST", body: "{}" });
      showToast("Cancelando escaneamento...", "info");
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  function startPolling() {
    stopPolling();
    pollStatus();
    state.pollTimer = setInterval(pollStatus, 250);
  }

  function stopPolling() {
    if (state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
  }

  async function pollStatus() {
    try {
      const data = await api("/api/scan/status");
      state.scanStatus = data.status;
      const p = data.progress || {};

      const pct = Math.max(0, Math.min(100, Number(p.progress_percent || 0)));
      const pctLabel = `${pct.toFixed(pct >= 100 || pct === 0 ? 0 : 1).replace(".", ",")}%`;
      $("progressPercentBadge").textContent = pctLabel;
      $("progPercentText").textContent = pctLabel;
      $("progressBarFill").style.width = `${pct}%`;
      $("progressTrack").setAttribute("aria-valuenow", String(Math.round(pct)));

      $("progFiles").textContent = formatNum(p.files_scanned);
      $("progDirs").textContent = formatNum(p.dirs_scanned);
      $("progBytes").textContent =
        p.estimated_total_bytes > 0
          ? `${formatBytes(p.bytes_scanned)} de ~${formatBytes(p.estimated_total_bytes)}`
          : formatBytes(p.bytes_scanned);
      const elapsed = Math.max(0.1, p.elapsed_seconds || 0.1);
      $("progSpeed").textContent = `${formatNum(Math.round((p.files_scanned || 0) / elapsed))} arq/s`;
      $("progressElapsed").textContent = `${elapsed.toFixed(1)}s`;
      $("progPath").textContent = p.current_path || "—";
      $("progressPhase").textContent =
        data.status === "sorting"
          ? "Organizando arquivos e detectando itens desnecessários..."
          : "Escaneando discos e pastas...";

      if (data.status === "completed") {
        stopPolling();
        $("progressPanel").classList.add("hidden");
        $("btnStartScan").disabled = false;
        $("btnScanAll").disabled = false;
        $("btnCancelScan").classList.add("hidden");
        setStatusPill("completed", `Concluído em ${data.summary.duration_seconds}s`);

        state.summary = data.summary;
        state.selectedJunkMap.clear();
        resetFiltersToDefault();
        renderSummary(data.summary);
        $("dashboard").classList.remove("hidden");
        await Promise.all([loadFiles(), loadFolders(""), loadTreemap(), loadJunk()]);
      } else if (data.status === "cancelled") {
        stopPolling();
        $("progressPanel").classList.add("hidden");
        $("btnStartScan").disabled = false;
        $("btnScanAll").disabled = false;
        $("btnCancelScan").classList.add("hidden");
        setStatusPill("idle", "Escaneamento cancelado");
        if (!state.summary) {
          $("welcomeState").classList.remove("hidden");
        }
      } else if (data.status === "error") {
        stopPolling();
        $("progressPanel").classList.add("hidden");
        $("btnStartScan").disabled = false;
        $("btnScanAll").disabled = false;
        $("btnCancelScan").classList.add("hidden");
        setStatusPill("error", "Erro na varredura");
        showToast(data.error || "Erro desconhecido ao escanear.", "error");
      }
    } catch (err) {
      stopPolling();
      showToast("Conexão perdida com o servidor local.", "error");
    }
  }

  // --- Summary Rendering ---

  function renderSummary(summary) {
    $("kpiTotalBytes").textContent = formatBytes(summary.total_bytes);
    $("kpiDuration").textContent = `Varredura em ${summary.duration_seconds}s`;
    $("kpiTotalFiles").textContent = formatNum(summary.total_files);
    const avg = summary.total_files ? summary.total_bytes / summary.total_files : 0;
    $("kpiAvgSize").textContent = `Média de ${formatBytes(avg)} por arquivo`;
    $("tabFilesCount").textContent = formatNum(summary.total_files);

    if (summary.largest_file) {
      $("kpiLargestSize").textContent = formatBytes(summary.largest_file.size_bytes);
      $("kpiLargestName").textContent = summary.largest_file.name;
      $("kpiLargestCard").onclick = () => {
        switchTab("files");
        state.filesQuery.q = summary.largest_file.name;
        state.filesQuery.offset = 0;
        $("filterSearch").value = summary.largest_file.name;
        loadFiles();
      };
    } else {
      $("kpiLargestSize").textContent = "—";
      $("kpiLargestName").textContent = "Nenhum arquivo encontrado";
    }

    $("kpiTotalDirs").textContent = formatNum(summary.total_dirs);
    $("kpiErrors").textContent =
      summary.errors_count > 0
        ? `${formatNum(summary.errors_count)} pastas protegidas ignoradas`
        : "Sem erros de acesso";

    // Populate root/drive dropdown
    const driveSelect = $("filterDrive");
    driveSelect.innerHTML = `<option value="">Todos os locais</option>` +
      (summary.roots || [])
        .map((r) => `<option value="${escapeHtml(r.path)}">${escapeHtml(r.path)} (${formatBytes(r.total_bytes)})</option>`)
        .join("");

    renderCleanupSummary(summary.junk_summary);

    // Category stacked bar & legend
    const bar = $("categoryBar");
    const legend = $("categoryLegend");
    const cats = (summary.categories || []).filter((c) => c.bytes > 0);

    bar.innerHTML = cats
      .map((c) => {
        const w = Math.max(0.6, c.percent);
        const color = CAT_COLORS[c.key] || CAT_COLORS.other;
        return `<div class="cat-segment" data-cat="${c.key}" style="width:${w}%;background:${color}" title="${escapeHtml(c.label)}: ${formatBytes(c.bytes)} (${c.percent}%)"></div>`;
      })
      .join("");

    legend.innerHTML = cats
      .map((c) => {
        const color = CAT_COLORS[c.key] || CAT_COLORS.other;
        const active = state.filesQuery.category === c.key ? "active" : "";
        return `
          <div class="cat-legend-item ${active}" data-cat="${c.key}">
            <div class="cat-legend-left">
              <span class="cat-dot" style="background:${color}"></span>
              <span class="cat-name">${escapeHtml(c.label)}</span>
            </div>
            <span class="cat-val mono">${formatBytes(c.bytes)}</span>
          </div>
        `;
      })
      .join("");

    bar.querySelectorAll("[data-cat]").forEach((el) => {
      el.addEventListener("click", () => toggleCategoryFilter(el.dataset.cat));
    });
    legend.querySelectorAll("[data-cat]").forEach((el) => {
      el.addEventListener("click", () => toggleCategoryFilter(el.dataset.cat));
    });

    // Top extensions
    const extWrap = $("extChips");
    extWrap.innerHTML = (summary.top_extensions || [])
      .slice(0, 14)
      .map((e) => {
        const active = state.filesQuery.ext === e.raw_ext ? "active" : "";
        return `
          <button class="ext-chip ${active}" data-ext="${escapeHtml(e.raw_ext)}" title="${formatNum(e.count)} arquivos">
            <span class="mono">${escapeHtml(e.ext)}</span>
            <span class="muted">${formatBytes(e.bytes)}</span>
          </button>
        `;
      })
      .join("");

    extWrap.querySelectorAll(".ext-chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        const extVal = btn.dataset.ext;
        if (!extVal) return;
        state.filesQuery.ext = state.filesQuery.ext === extVal ? "" : extVal;
        state.filesQuery.offset = 0;
        switchTab("files");
        updateBreakdownActiveStates();
        loadFiles();
      });
    });
  }

  function updateBreakdownActiveStates() {
    document.querySelectorAll(".cat-legend-item").forEach((el) => {
      el.classList.toggle("active", el.dataset.cat === state.filesQuery.category);
    });
    document.querySelectorAll(".ext-chip").forEach((el) => {
      el.classList.toggle("active", el.dataset.ext === state.filesQuery.ext);
    });
  }

  function toggleCategoryFilter(catKey) {
    state.filesQuery.category = state.filesQuery.category === catKey ? "" : catKey;
    state.filesQuery.offset = 0;
    $("filterCategory").value = state.filesQuery.category;
    switchTab("files");
    updateBreakdownActiveStates();
    loadFiles();
  }

  function resetFiltersToDefault() {
    state.filesQuery = {
      offset: 0,
      limit: Number($("pageSizeSelect").value) || 100,
      q: "",
      drive: "",
      category: "",
      ext: "",
      min_size: 0,
      sort: "size_desc",
    };
    $("filterSearch").value = "";
    $("filterDrive").value = "";
    $("filterCategory").value = "";
    $("filterMinSize").value = "0";
    $("filterSort").value = "size_desc";
  }

  // --- Ranked Files Table ---

  function renderActiveFilterChips() {
    const wrap = $("activeFilterChips");
    const chips = [];
    if (state.filesQuery.q) chips.push({ key: "q", label: `Busca: "${state.filesQuery.q}"` });
    if (state.filesQuery.drive) chips.push({ key: "drive", label: `Local: ${state.filesQuery.drive}` });
    if (state.filesQuery.category) chips.push({ key: "category", label: `Categoria: ${state.filesQuery.category}` });
    if (state.filesQuery.ext) chips.push({ key: "ext", label: `Extensão: ${state.filesQuery.ext}` });
    if (state.filesQuery.min_size > 0) chips.push({ key: "min_size", label: `Mínimo: ${formatBytes(state.filesQuery.min_size)}` });

    $("btnClearFilters").classList.toggle("hidden", chips.length === 0);
    if (!chips.length) {
      wrap.classList.add("hidden");
      wrap.innerHTML = "";
      return;
    }

    wrap.classList.remove("hidden");
    wrap.innerHTML = chips
      .map(
        (c) => `
          <span class="target-chip">
            <span>${escapeHtml(c.label)}</span>
            <button type="button" data-clear="${c.key}">×</button>
          </span>
        `
      )
      .join("");

    wrap.querySelectorAll("button[data-clear]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const k = btn.dataset.clear;
        if (k === "min_size") state.filesQuery.min_size = 0;
        else state.filesQuery[k] = "";
        if (k === "q") $("filterSearch").value = "";
        if (k === "drive") $("filterDrive").value = "";
        if (k === "category") $("filterCategory").value = "";
        if (k === "min_size") $("filterMinSize").value = "0";
        state.filesQuery.offset = 0;
        updateBreakdownActiveStates();
        loadFiles();
      });
    });
  }

  async function loadFiles() {
    renderActiveFilterChips();
    const params = new URLSearchParams({
      offset: String(state.filesQuery.offset),
      limit: String(state.filesQuery.limit),
      q: state.filesQuery.q,
      drive: state.filesQuery.drive,
      category: state.filesQuery.category,
      ext: state.filesQuery.ext,
      min_size: String(state.filesQuery.min_size),
      sort: state.filesQuery.sort,
    });

    const data = await api(`/api/files?${params.toString()}`);
    state.filesTotalMatched = data.total_matched;
    const items = data.items || [];
    const maxBytes = Math.max(1, data.max_item_bytes || 1);

    const startIdx = items.length ? state.filesQuery.offset + 1 : 0;
    const endIdx = state.filesQuery.offset + items.length;
    $("tableRangeInfo").textContent =
      `Mostrando ${formatNum(startIdx)} – ${formatNum(endIdx)} de ${formatNum(data.total_matched)} arquivos • Soma filtrada: ${formatBytes(data.total_bytes_matched)}`;

    const pageNum = Math.floor(state.filesQuery.offset / state.filesQuery.limit) + 1;
    const totalPages = Math.max(1, Math.ceil(data.total_matched / state.filesQuery.limit));
    $("pageIndicator").textContent = `Página ${formatNum(pageNum)} de ${formatNum(totalPages)}`;
    $("btnPrevPage").disabled = state.filesQuery.offset <= 0;
    $("btnNextPage").disabled = endIdx >= data.total_matched;

    const tbody = $("filesTableBody");
    if (!items.length) {
      tbody.innerHTML = `
        <tr>
          <td colspan="6" style="text-align:center; padding: 36px; color: var(--text-muted);">
            Nenhum arquivo encontrado com os filtros atuais.
          </td>
        </tr>
      `;
      return;
    }

    tbody.innerHTML = items
      .map((item) => {
        const color = CAT_COLORS[item.category] || CAT_COLORS.other;
        const extBadge = (item.ext || "arq").replace(".", "").slice(0, 5);
        const pct = Math.max(2, Math.round((item.size_bytes / maxBytes) * 100));
        const rankClass = item.rank <= 3 ? `rank-badge rank-${item.rank}` : "rank-badge";

        return `
          <tr>
            <td><span class="${rankClass}">#${formatNum(item.rank)}</span></td>
            <td>
              <div class="file-cell">
                <div class="file-ext-badge" style="color:${color}; background:${color}1f;">${escapeHtml(extBadge)}</div>
                <div class="file-info">
                  <span class="file-name" title="${escapeHtml(item.name)}">${escapeHtml(item.name)}</span>
                  <span class="file-dir" data-open-dir="${escapeHtml(item.dir)}" title="Abrir pasta: ${escapeHtml(item.dir)}">${escapeHtml(item.dir)}</span>
                </div>
              </div>
            </td>
            <td class="col-cat">
              <span class="cat-pill" style="color:${color}; border:1px solid ${color}40;">
                ${escapeHtml(item.category_label)}
              </span>
            </td>
            <td>
              <div class="size-cell">
                <span class="size-value mono">${formatBytes(item.size_bytes)}</span>
                <div class="size-bar-track">
                  <div class="size-bar-fill" style="width:${pct}%; background:${color};"></div>
                </div>
              </div>
            </td>
            <td class="col-date mono small muted">${formatDate(item.mtime)}</td>
            <td class="col-actions">
              <div class="row-actions">
                <button class="icon-btn" data-explore="${escapeHtml(item.path)}" title="Mostrar no Windows Explorer">📂</button>
                <button class="icon-btn" data-copy="${escapeHtml(item.path)}" title="Copiar caminho completo">📋</button>
                <button class="icon-btn danger" data-trash="${escapeHtml(item.path)}" data-tname="${escapeHtml(item.name)}" data-tsize="${item.size_bytes}" title="Mover para Lixeira">🗑️</button>
              </div>
            </td>
          </tr>
        `;
      })
      .join("");

    tbody.querySelectorAll("[data-open-dir]").forEach((el) => {
      el.addEventListener("click", () => {
        switchTab("folders");
        loadFolders(el.dataset.openDir);
      });
    });

    tbody.querySelectorAll("[data-explore]").forEach((btn) => {
      btn.addEventListener("click", () => openLocation(btn.dataset.explore));
    });

    tbody.querySelectorAll("[data-copy]").forEach((btn) => {
      btn.addEventListener("click", () => copyPath(btn.dataset.copy));
    });

    tbody.querySelectorAll("[data-trash]").forEach((btn) => {
      btn.addEventListener("click", () =>
        openTrashModal(btn.dataset.trash, btn.dataset.tname, Number(btn.dataset.tsize))
      );
    });
  }

  // --- Folder Explorer ---

  async function loadFolders(path = "") {
    state.folderCurrentPath = path;
    const data = await api(`/api/folders?path=${encodeURIComponent(path)}`);

    $("btnFolderUp").disabled = !data.current_path;
    $("btnFolderUp").onclick = () => loadFolders(data.parent_path || "");

    const crumbs = $("folderBreadcrumbs");
    const parts = [
      `<button class="crumb-btn" data-crumb="">Raízes</button>`,
      ...(data.breadcrumbs || []).map(
        (b) => `<span class="muted">›</span><button class="crumb-btn" data-crumb="${escapeHtml(b.path)}">${escapeHtml(b.name)}</button>`
      ),
    ];
    crumbs.innerHTML = parts.join("");
    crumbs.querySelectorAll("[data-crumb]").forEach((btn) => {
      btn.addEventListener("click", () => loadFolders(btn.dataset.crumb));
    });

    const list = $("folderList");
    const total = Math.max(1, data.total_bytes || 1);
    const folders = data.folders || [];
    const directFiles = data.files || [];

    let html = "";
    if (folders.length) {
      html += `<div class="folder-section-title">Subpastas (${folders.length})</div>`;
      html += folders
        .map((f) => {
          const pct = Math.max(1, Math.round((f.total_bytes / total) * 100));
          return `
            <div class="folder-row" data-folder-path="${escapeHtml(f.path)}">
              <div class="folder-name-wrap">
                <span>📁</span>
                <div class="file-info">
                  <span class="file-name">${escapeHtml(f.name)}</span>
                  <span class="small muted truncate">${escapeHtml(f.path)}</span>
                </div>
              </div>
              <div class="size-bar-wrap">
                <div class="size-bar-track">
                  <div class="size-bar-fill" style="width:${pct}%; background: linear-gradient(90deg, #38bdf8, #818cf8);"></div>
                </div>
              </div>
              <span class="mono" style="font-weight:700; text-align:right;">${formatBytes(f.total_bytes)}</span>
              <span class="small muted folder-files-col" style="text-align:right;">${formatNum(f.total_files)} arq.</span>
            </div>
          `;
        })
        .join("");
    }

    if (directFiles.length) {
      html += `<div class="folder-section-title">Arquivos diretamente nesta pasta</div>`;
      html += directFiles
        .map((file) => {
          const color = CAT_COLORS[file.category] || CAT_COLORS.other;
          const pct = Math.max(1, Math.round((file.size_bytes / total) * 100));
          return `
            <div class="folder-row is-file">
              <div class="folder-name-wrap">
                <span>📄</span>
                <div class="file-info">
                  <span class="file-name">${escapeHtml(file.name)}</span>
                  <span class="small muted">${escapeHtml(file.category_label)}</span>
                </div>
              </div>
              <div class="size-bar-wrap">
                <div class="size-bar-track">
                  <div class="size-bar-fill" style="width:${pct}%; background:${color};"></div>
                </div>
              </div>
              <span class="mono" style="font-weight:700; text-align:right;">${formatBytes(file.size_bytes)}</span>
              <div class="row-actions">
                <button class="icon-btn" data-explore="${escapeHtml(file.path)}" title="Abrir no Explorer">📂</button>
              </div>
            </div>
          `;
        })
        .join("");
    }

    if (!html) {
      html = `<div class="muted" style="padding: 28px; text-align:center;">Pasta vazia ou sem arquivos indexados.</div>`;
    }

    list.innerHTML = html;
    list.querySelectorAll("[data-folder-path]").forEach((row) => {
      row.addEventListener("click", () => loadFolders(row.dataset.folderPath));
    });
    list.querySelectorAll("[data-explore]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        openLocation(btn.dataset.explore);
      });
    });
  }

  // --- Treemap (Squarified Layout) ---

  async function loadTreemap() {
    state.treemapData = await api("/api/treemap?limit=40");
    renderTreemap();
  }

  function layoutTreemap(items, x, y, w, h) {
    if (!items.length || w <= 2 || h <= 2) return [];
    if (items.length === 1) {
      return [{ ...items[0], x, y, w, h }];
    }
    const total = items.reduce((sum, it) => sum + it.size_bytes, 0);
    if (total <= 0) return [];

    // Split into two balanced groups recursively (binary treemap partition)
    let halfSum = 0;
    let splitIdx = 1;
    for (let i = 0; i < items.length - 1; i++) {
      halfSum += items[i].size_bytes;
      splitIdx = i + 1;
      if (halfSum >= total / 2) break;
    }

    const first = items.slice(0, splitIdx);
    const second = items.slice(splitIdx);
    const ratio = halfSum / total;

    if (w >= h) {
      const w1 = w * ratio;
      return [
        ...layoutTreemap(first, x, y, w1, h),
        ...layoutTreemap(second, x + w1, y, w - w1, h),
      ];
    } else {
      const h1 = h * ratio;
      return [
        ...layoutTreemap(first, x, y, w, h1),
        ...layoutTreemap(second, x, y + h1, w, h - h1),
      ];
    }
  }

  function renderTreemap() {
    const canvas = $("treemapCanvas");
    const items =
      state.treemapMode === "files"
        ? state.treemapData.top_files || []
        : state.treemapData.top_folders || [];

    if (!items.length) {
      canvas.innerHTML = `<div class="muted" style="padding:40px; text-align:center;">Sem dados suficientes para exibir o mapa.</div>`;
      return;
    }

    const width = canvas.clientWidth || 1000;
    const height = canvas.clientHeight || 520;
    const rects = layoutTreemap(items, 0, 0, width, height);

    const palette = ["#0284c7", "#4f46e5", "#7c3aed", "#db2777", "#e11d48", "#d97706", "#059669", "#0d9488"];

    canvas.innerHTML = rects
      .map((r, idx) => {
        const color =
          state.treemapMode === "files"
            ? CAT_COLORS[r.category] || palette[idx % palette.length]
            : palette[idx % palette.length];
        const showLabel = r.w > 65 && r.h > 36;
        return `
          <div class="treemap-tile"
               data-tpath="${escapeHtml(r.path)}"
               style="left:${r.x}px; top:${r.y}px; width:${r.w}px; height:${r.h}px; background:${color}cc;"
               title="${escapeHtml(r.path)} — ${formatBytes(r.size_bytes)}">
            ${
              showLabel
                ? `<div class="treemap-tile-name">${escapeHtml(r.name)}</div>
                   <div class="treemap-tile-size">${formatBytes(r.size_bytes)}</div>`
                : ""
            }
          </div>
        `;
      })
      .join("");

    canvas.querySelectorAll(".treemap-tile").forEach((tile) => {
      tile.addEventListener("click", () => {
        if (state.treemapMode === "folders") {
          switchTab("folders");
          loadFolders(tile.dataset.tpath);
        } else {
          openLocation(tile.dataset.tpath);
        }
      });
    });
  }

  // --- Actions ---

  async function openLocation(path) {
    try {
      const res = await api("/api/open-location", {
        method: "POST",
        body: JSON.stringify({ path }),
      });
      if (!res.ok) showToast(res.message, "error");
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function copyPath(path) {
    try {
      await navigator.clipboard.writeText(path);
      showToast("Caminho copiado para a área de transferência!", "success");
    } catch {
      showToast("Não foi possível copiar o caminho.", "error");
    }
  }

  // --- Cleanup / Unnecessary Files ---

  function renderCleanupSummary(junkSummary) {
    const js = junkSummary || {
      total_bytes: 0,
      total_files: 0,
      safe_bytes: 0,
      safe_files: 0,
      groups: [],
    };
    $("tabCleanupBadge").textContent = formatBytes(js.total_bytes);
    $("cleanupTotalSize").textContent = `${formatBytes(js.total_bytes)} (${formatNum(js.total_files)} arq.)`;
    $("cleanupSafeSize").textContent = `${formatBytes(js.safe_bytes)} (${formatNum(js.safe_files)} arq.)`;

    const chipsWrap = $("cleanupGroupChips");
    chipsWrap.innerHTML = (js.groups || [])
      .map((g) => {
        const active = state.junkQuery.group === g.key ? "active" : "";
        return `
          <button class="cleanup-group-card ${active}" data-jgroup="${escapeHtml(g.key)}">
            <div class="cleanup-group-top">
              <span>${escapeHtml(g.label)}</span>
              <span class="mono">${formatBytes(g.bytes)}</span>
            </div>
            <span class="small muted">${formatNum(g.count)} arquivo(s)</span>
          </button>
        `;
      })
      .join("");

    chipsWrap.querySelectorAll("[data-jgroup]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const k = btn.dataset.jgroup;
        state.junkQuery.group = state.junkQuery.group === k ? "" : k;
        state.junkQuery.offset = 0;
        $("junkGroupFilter").value = state.junkQuery.group;
        renderCleanupSummary(state.summary ? state.summary.junk_summary : null);
        loadJunk();
      });
    });
  }

  function updateJunkSelectionUI() {
    const count = state.selectedJunkMap.size;
    let totalSelBytes = 0;
    state.selectedJunkMap.forEach((sz) => {
      totalSelBytes += sz;
    });
    $("btnTrashSelected").disabled = count === 0;
    $("btnTrashSelected").textContent = `🗑️ Eliminar selecionados (${count})`;
    $("btnClearJunkSelection").classList.toggle("hidden", count === 0);
    $("junkSelectionInfo").textContent =
      count > 0 ? `${formatNum(count)} selecionado(s) • ${formatBytes(totalSelBytes)} a liberar` : "";

    const selectAllEl = $("junkSelectAllVisible");
    const visible = state.junkItemsCurrentPage || [];
    selectAllEl.checked =
      visible.length > 0 && visible.every((it) => state.selectedJunkMap.has(it.path));
  }

  async function loadJunk() {
    const params = new URLSearchParams({
      offset: String(state.junkQuery.offset),
      limit: String(state.junkQuery.limit),
      group: state.junkQuery.group,
      safety: state.junkQuery.safety,
      q: state.junkQuery.q,
    });
    const data = await api(`/api/junk?${params.toString()}`);
    state.junkTotalMatched = data.total_matched;
    const items = data.items || [];
    state.junkItemsCurrentPage = items;
    const maxBytes = Math.max(1, data.max_item_bytes || 1);

    const startIdx = items.length ? state.junkQuery.offset + 1 : 0;
    const endIdx = state.junkQuery.offset + items.length;
    $("junkRangeInfo").textContent =
      `Mostrando ${formatNum(startIdx)} – ${formatNum(endIdx)} de ${formatNum(data.total_matched)} itens desnecessários • Soma: ${formatBytes(data.total_bytes_matched)}`;

    const pageNum = Math.floor(state.junkQuery.offset / state.junkQuery.limit) + 1;
    const totalPages = Math.max(1, Math.ceil(data.total_matched / state.junkQuery.limit));
    $("junkPageIndicator").textContent = `Página ${formatNum(pageNum)} de ${formatNum(totalPages)}`;
    $("btnJunkPrevPage").disabled = state.junkQuery.offset <= 0;
    $("btnJunkNextPage").disabled = endIdx >= data.total_matched;

    const tbody = $("junkTableBody");
    if (!items.length) {
      tbody.innerHTML = `
        <tr>
          <td colspan="5" style="text-align:center; padding: 36px; color: var(--text-muted);">
            Nenhum arquivo desnecessário encontrado com esses filtros.
          </td>
        </tr>
      `;
      updateJunkSelectionUI();
      return;
    }

    tbody.innerHTML = items
      .map((item) => {
        const checked = state.selectedJunkMap.has(item.path) ? "checked" : "";
        const safetyClass = item.safety === "safe" ? "safety-safe" : "safety-review";
        const safetyLabel = item.safety === "safe" ? "✓ Seguro remover" : "⚠ Revisar antes";
        const pct = Math.max(2, Math.round((item.size_bytes / maxBytes) * 100));
        const barColor = item.safety === "safe" ? "#10b981" : "#f59e0b";

        return `
          <tr>
            <td class="col-check">
              <input type="checkbox" class="junk-row-check" data-jpath="${escapeHtml(item.path)}" data-jsize="${item.size_bytes}" ${checked} />
            </td>
            <td>
              <div class="file-info">
                <span class="file-name" title="${escapeHtml(item.name)}">${escapeHtml(item.name)}</span>
                <span class="file-dir" data-open-dir="${escapeHtml(item.dir)}" title="Abrir pasta">${escapeHtml(item.dir)}</span>
                <span class="junk-reason">${escapeHtml(item.reason)}</span>
              </div>
            </td>
            <td class="col-cat">
              <div style="display:flex; flex-direction:column; gap:4px; align-items:flex-start;">
                <span class="safety-badge ${safetyClass}">${safetyLabel}</span>
                <span class="small muted">${escapeHtml(item.group_label)}</span>
              </div>
            </td>
            <td>
              <div class="size-cell">
                <span class="size-value mono">${formatBytes(item.size_bytes)}</span>
                <div class="size-bar-track">
                  <div class="size-bar-fill" style="width:${pct}%; background:${barColor};"></div>
                </div>
              </div>
            </td>
            <td class="col-actions">
              <div class="row-actions">
                <button class="icon-btn" data-explore="${escapeHtml(item.path)}" title="Mostrar no Windows Explorer">📂</button>
                <button class="icon-btn danger" data-trash="${escapeHtml(item.path)}" data-tname="${escapeHtml(item.name)}" data-tsize="${item.size_bytes}" title="Mover para Lixeira">🗑️</button>
              </div>
            </td>
          </tr>
        `;
      })
      .join("");

    tbody.querySelectorAll(".junk-row-check").forEach((chk) => {
      chk.addEventListener("change", () => {
        const p = chk.dataset.jpath;
        const sz = Number(chk.dataset.jsize) || 0;
        if (chk.checked) state.selectedJunkMap.set(p, sz);
        else state.selectedJunkMap.delete(p);
        updateJunkSelectionUI();
      });
    });

    tbody.querySelectorAll("[data-open-dir]").forEach((el) => {
      el.addEventListener("click", () => {
        switchTab("folders");
        loadFolders(el.dataset.openDir);
      });
    });

    tbody.querySelectorAll("[data-explore]").forEach((btn) => {
      btn.addEventListener("click", () => openLocation(btn.dataset.explore));
    });

    tbody.querySelectorAll("[data-trash]").forEach((btn) => {
      btn.addEventListener("click", () =>
        openTrashModal(btn.dataset.trash, btn.dataset.tname, Number(btn.dataset.tsize))
      );
    });

    updateJunkSelectionUI();
  }

  async function selectAllSafeJunk() {
    try {
      const grp = state.junkQuery.group || "";
      const res = await api(`/api/junk?group=${encodeURIComponent(grp)}&safety=safe&limit=500&offset=0`);
      const items = res.items || [];
      if (!items.length) {
        showToast("Nenhum arquivo seguro encontrado nesse filtro.", "info");
        return;
      }
      items.forEach((it) => state.selectedJunkMap.set(it.path, it.size_bytes));
      await loadJunk();
      showToast(`${items.length} arquivo(s) seguros selecionados.`, "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  function openTrashModal(path, name, size) {
    state.pendingTrashPath = path;
    state.pendingTrashBatch = [];
    $("modalTitle").textContent = "Enviar arquivo para a Lixeira?";
    $("modalDesc").textContent =
      "O arquivo será movido para a Lixeira do Windows (você poderá restaurá-lo de lá se precisar).";
    $("modalFileName").textContent = name;
    $("modalFilePath").textContent = path;
    $("modalFileSize").textContent = formatBytes(size);
    $("confirmModal").classList.remove("hidden");
  }

  function openBatchTrashModal() {
    const paths = Array.from(state.selectedJunkMap.keys());
    if (!paths.length) return;
    let totalBytes = 0;
    state.selectedJunkMap.forEach((sz) => {
      totalBytes += sz;
    });
    state.pendingTrashPath = "";
    state.pendingTrashBatch = paths;
    $("modalTitle").textContent = `Enviar ${paths.length} arquivo(s) para a Lixeira?`;
    $("modalDesc").textContent =
      "Todos os itens selecionados serão movidos para a Lixeira do Windows (pastas críticas do sistema são bloqueadas).";
    $("modalFileName").textContent = `${paths.length} arquivo(s) selecionado(s)`;
    $("modalFilePath").textContent = paths.slice(0, 3).join(" • ") + (paths.length > 3 ? " • ..." : "");
    $("modalFileSize").textContent = `${formatBytes(totalBytes)} a liberar`;
    $("confirmModal").classList.remove("hidden");
  }

  function closeTrashModal() {
    state.pendingTrashPath = "";
    state.pendingTrashBatch = [];
    $("confirmModal").classList.add("hidden");
  }

  async function confirmTrash() {
    const singleTarget = state.pendingTrashPath;
    const batchTargets = state.pendingTrashBatch;
    if (!singleTarget && !batchTargets.length) return;

    $("btnModalConfirm").disabled = true;
    try {
      let res;
      if (batchTargets.length) {
        res = await api("/api/trash-batch", {
          method: "POST",
          body: JSON.stringify({ paths: batchTargets }),
        });
        batchTargets.forEach((p) => state.selectedJunkMap.delete(p));
      } else {
        res = await api("/api/trash", {
          method: "POST",
          body: JSON.stringify({ path: singleTarget }),
        });
        state.selectedJunkMap.delete(singleTarget);
      }
      closeTrashModal();
      showToast(res.message, res.ok ? "success" : "error");
      if (res.ok) {
        const statusData = await api("/api/scan/status");
        if (statusData.summary) {
          state.summary = statusData.summary;
          renderSummary(statusData.summary);
        }
        await Promise.all([
          loadFiles(),
          loadFolders(state.folderCurrentPath),
          loadTreemap(),
          loadJunk(),
        ]);
      }
    } catch (err) {
      closeTrashModal();
      showToast(err.message, "error");
    } finally {
      $("btnModalConfirm").disabled = false;
    }
  }

  // --- Tabs ---

  function switchTab(tabName) {
    state.activeTab = tabName;
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tab === tabName);
    });
    document.querySelectorAll(".tab-panel").forEach((panel) => {
      panel.classList.toggle("hidden", panel.id !== `tab-${tabName}`);
    });
    if (tabName === "treemap") {
      renderTreemap();
    }
  }

  // --- Init ---

  function debounce(fn, ms) {
    let timer = null;
    return (...args) => {
      clearTimeout(timer);
      timer = setTimeout(() => fn(...args), ms);
    };
  }

  async function init() {
    try {
      const info = await api("/api/drives");
      state.drives = info.drives || [];
      state.quickFolders = info.quick_folders || [];
      if (state.drives.length) {
        state.selectedTargets = [state.drives[0].path];
      }
      renderTargetControls();
    } catch (err) {
      showToast("Erro ao listar discos do computador.", "error");
    }

    $("btnScanAll").addEventListener("click", () => startScan("all"));
    $("btnStartScan").addEventListener("click", () => startScan("custom"));
    $("btnCancelScan").addEventListener("click", cancelScan);

    $("btnAddCustomPath").addEventListener("click", () => {
      const input = $("customPathInput");
      if (input.value.trim()) {
        addTarget(normalizePath(input.value));
        input.value = "";
      }
    });

    $("customPathInput").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        $("btnAddCustomPath").click();
      }
    });

    $("btnPickFolder").addEventListener("click", async () => {
      try {
        const res = await api("/api/pick-folder", { method: "POST", body: "{}" });
        if (res.ok && res.path) {
          addTarget(res.path);
        }
      } catch {
        showToast("Não foi possível abrir o seletor de pastas.", "error");
      }
    });

    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });

    $("filterSearch").addEventListener(
      "input",
      debounce((e) => {
        state.filesQuery.q = e.target.value;
        state.filesQuery.offset = 0;
        loadFiles();
      }, 220)
    );

    $("filterDrive").addEventListener("change", (e) => {
      state.filesQuery.drive = e.target.value;
      state.filesQuery.offset = 0;
      loadFiles();
    });

    $("filterCategory").addEventListener("change", (e) => {
      state.filesQuery.category = e.target.value;
      state.filesQuery.offset = 0;
      updateBreakdownActiveStates();
      loadFiles();
    });

    $("filterMinSize").addEventListener("change", (e) => {
      state.filesQuery.min_size = Number(e.target.value) || 0;
      state.filesQuery.offset = 0;
      loadFiles();
    });

    $("filterSort").addEventListener("change", (e) => {
      state.filesQuery.sort = e.target.value;
      state.filesQuery.offset = 0;
      loadFiles();
    });

    $("pageSizeSelect").addEventListener("change", (e) => {
      state.filesQuery.limit = Number(e.target.value) || 100;
      state.filesQuery.offset = 0;
      loadFiles();
    });

    $("btnClearFilters").addEventListener("click", () => {
      resetFiltersToDefault();
      updateBreakdownActiveStates();
      loadFiles();
    });

    $("btnPrevPage").addEventListener("click", () => {
      state.filesQuery.offset = Math.max(0, state.filesQuery.offset - state.filesQuery.limit);
      loadFiles();
    });

    $("btnNextPage").addEventListener("click", () => {
      if (state.filesQuery.offset + state.filesQuery.limit < state.filesTotalMatched) {
        state.filesQuery.offset += state.filesQuery.limit;
        loadFiles();
      }
    });

    document.querySelectorAll("[data-treemap-mode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.treemapMode = btn.dataset.treemapMode;
        document.querySelectorAll("[data-treemap-mode]").forEach((b) =>
          b.classList.toggle("active", b === btn)
        );
        renderTreemap();
      });
    });

    window.addEventListener(
      "resize",
      debounce(() => {
        if (state.activeTab === "treemap" && state.summary) {
          renderTreemap();
        }
      }, 180)
    );

    $("btnModalCancel").addEventListener("click", closeTrashModal);
    $("btnModalConfirm").addEventListener("click", confirmTrash);
    $("confirmModal").addEventListener("click", (e) => {
      if (e.target === $("confirmModal")) closeTrashModal();
    });

    // Cleanup tab bindings
    $("junkSearch").addEventListener(
      "input",
      debounce((e) => {
        state.junkQuery.q = e.target.value;
        state.junkQuery.offset = 0;
        loadJunk();
      }, 220)
    );

    $("junkGroupFilter").addEventListener("change", (e) => {
      state.junkQuery.group = e.target.value;
      state.junkQuery.offset = 0;
      renderCleanupSummary(state.summary ? state.summary.junk_summary : null);
      loadJunk();
    });

    $("junkSafetyFilter").addEventListener("change", (e) => {
      state.junkQuery.safety = e.target.value;
      state.junkQuery.offset = 0;
      loadJunk();
    });

    $("junkSelectAllVisible").addEventListener("change", (e) => {
      const items = state.junkItemsCurrentPage || [];
      if (e.target.checked) {
        items.forEach((it) => state.selectedJunkMap.set(it.path, it.size_bytes));
      } else {
        items.forEach((it) => state.selectedJunkMap.delete(it.path));
      }
      loadJunk();
    });

    $("btnSelectSafeJunk").addEventListener("click", selectAllSafeJunk);
    $("btnClearJunkSelection").addEventListener("click", () => {
      state.selectedJunkMap.clear();
      loadJunk();
    });
    $("btnTrashSelected").addEventListener("click", openBatchTrashModal);

    $("btnJunkPrevPage").addEventListener("click", () => {
      state.junkQuery.offset = Math.max(0, state.junkQuery.offset - state.junkQuery.limit);
      loadJunk();
    });

    $("btnJunkNextPage").addEventListener("click", () => {
      if (state.junkQuery.offset + state.junkQuery.limit < state.junkTotalMatched) {
        state.junkQuery.offset += state.junkQuery.limit;
        loadJunk();
      }
    });

    // Resume UI if a scan is already running or finished
    try {
      const statusData = await api("/api/scan/status");
      if (statusData.status === "scanning" || statusData.status === "sorting") {
        $("welcomeState").classList.add("hidden");
        $("progressPanel").classList.remove("hidden");
        $("btnStartScan").disabled = true;
        $("btnScanAll").disabled = true;
        $("btnCancelScan").classList.remove("hidden");
        startPolling();
      } else if (statusData.status === "completed" && statusData.summary) {
        $("welcomeState").classList.add("hidden");
        state.summary = statusData.summary;
        renderSummary(statusData.summary);
        $("dashboard").classList.remove("hidden");
        await Promise.all([loadFiles(), loadFolders(""), loadTreemap(), loadJunk()]);
      }
    } catch {
      // Ignore on fresh startup
    }
  }

  init();
})();
