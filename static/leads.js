// static/leads.js — Modern CRM Leads UI (sorted newest created first)
document.addEventListener("DOMContentLoaded", function () {
  const statusPillsWrap = document.getElementById("status-pills");
  const filterLocation = document.getElementById("filter-location");
  const searchInput = document.getElementById("lead-search");
  const clearBtn = document.getElementById("clear-filters");
  const countEl = document.getElementById("leads-count");
  const loadingEl = document.getElementById("leads-loading");
  const emptyEl = document.getElementById("leads-empty");
  const gridEl = document.getElementById("leads-grid");
  const tableWrapEl = document.getElementById("leads-table-wrap");
  const tableBodyEl = document.querySelector("#leads-table tbody");

  const btnViewCards = document.getElementById("btn-view-cards");
  const btnViewTable = document.getElementById("btn-view-table");

  const addLeadForm = document.getElementById("add-lead-form");
  const addLocationSelect = document.getElementById("lead-location");
  const editLeadForm = document.getElementById("edit-lead-form");
  const editLocationSelect = document.getElementById("edit-lead-location");
  const editStatusSelect = document.getElementById("edit-lead-status");

  let allLeads = [];
  let locations = [];
  let activeStatus = "ALL";
  let viewMode = localStorage.getItem("leads_view_mode") || "table";

  function escapeHtml(s) {
    if (s === null || s === undefined) return "";
    return String(s).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;");
  }

  function formatDate(iso) {
    if (!iso) return "—";
    const d = new Date(iso.endsWith("Z") ? iso : iso + "Z");
    if (isNaN(d.getTime())) return iso.slice(0, 10);
    return d.toLocaleDateString("en-IN", { day: "2-digit", month: "short", year: "numeric" });
  }

  function statusClass(st) {
    const s = (st || "").toLowerCase();
    if (s.includes("visit")) return "st-visit";
    if (s.includes("discuss")) return "st-discuss";
    if (s.includes("closed")) return "st-closed";
    if (s.includes("reject")) return "st-rejected";
    return "st-default";
  }

  function initials(name) {
    const parts = (name || "?").trim().split(/\s+/);
    return (parts[0][0] + (parts[1] ? parts[1][0] : "")).toUpperCase();
  }

  function setViewMode(mode) {
    viewMode = mode;
    localStorage.setItem("leads_view_mode", mode);
    btnViewCards.classList.toggle("active", mode === "cards");
    btnViewTable.classList.toggle("active", mode === "table");
    render();
  }

  btnViewCards.addEventListener("click", () => setViewMode("cards"));
  btnViewTable.addEventListener("click", () => setViewMode("table"));
  setViewMode(viewMode);

  // Populate edit status dropdown
  editStatusSelect.innerHTML = DEAL_CHOICES.map(s => `<option value="${escapeHtml(s)}">${escapeHtml(s)}</option>`).join("");

  async function fetchLocations() {
    try {
      const resp = await fetch("/api/locations", { credentials: "same-origin" });
      locations = await resp.json();
      const opts = locations.map(l => `<option value="${l.id}">${escapeHtml(l.name)}</option>`).join("");
      filterLocation.innerHTML = `<option value="">All locations</option>` + opts;
      addLocationSelect.innerHTML = `<option value="">Select location</option>` + opts;
      editLocationSelect.innerHTML = `<option value="">Select location</option>` + opts;
    } catch (e) {
      console.error("fetchLocations error:", e);
    }
  }

  async function fetchLeads() {
    loadingEl.classList.remove("d-none");
    gridEl.classList.add("d-none");
    tableWrapEl.classList.add("d-none");
    emptyEl.classList.add("d-none");
    try {
      const resp = await fetch("/api/leads", { credentials: "same-origin" });
      const data = await resp.json();
      // Ensure newest created first
      allLeads = data.sort((a, b) => {
        const da = a.created_at ? new Date(a.created_at).getTime() : 0;
        const db = b.created_at ? new Date(b.created_at).getTime() : 0;
        return db - da || (b.id - a.id);
      });
      render();
    } catch (e) {
      console.error("fetchLeads error:", e);
      loadingEl.innerHTML = `<span class="text-danger">Failed to load leads.</span>`;
    }
  }

  function getFilteredLeads(ignoreStatus = false) {
    const locId = filterLocation.value;
    const q = (searchInput.value || "").trim().toLowerCase();
    return allLeads.filter(l => {
      if (locId && String(l.location_id || "") !== locId) return false;
      if (!ignoreStatus && activeStatus !== "ALL" && (l.deal_status || "") !== activeStatus) return false;
      if (q) {
        const hay = `${l.name || ""} ${l.address || ""} ${l.comments || ""} ${l.location_name || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }

  function renderPills() {
    const base = getFilteredLeads(true);
    const counts = { ALL: base.length };
    DEAL_CHOICES.forEach(s => { counts[s] = 0; });
    base.forEach(l => {
      const st = l.deal_status || "";
      counts[st] = (counts[st] || 0) + 1;
    });

    const pills = [{ key: "ALL", label: "All" }].concat(DEAL_CHOICES.map(s => ({ key: s, label: s })));
    statusPillsWrap.innerHTML = pills.map(p => `
      <button type="button" class="status-pill ${activeStatus === p.key ? "active" : ""}" data-status="${escapeHtml(p.key)}">
        <span>${escapeHtml(p.label)}</span>
        <span class="pill-cnt">${counts[p.key] || 0}</span>
      </button>
    `).join("");

    statusPillsWrap.querySelectorAll(".status-pill").forEach(btn => {
      btn.addEventListener("click", () => {
        activeStatus = btn.dataset.status;
        render();
      });
    });
  }

  function statusOptionsHtml(current) {
    return DEAL_CHOICES.map(s => `<option value="${escapeHtml(s)}" ${s === current ? "selected" : ""}>${escapeHtml(s)}</option>`).join("");
  }

  function render() {
    loadingEl.classList.add("d-none");
    renderPills();
    const list = getFilteredLeads(false);
    countEl.textContent = `${list.length} of ${allLeads.length} lead(s) · Sorted newest first`;

    if (!list.length) {
      gridEl.classList.add("d-none");
      tableWrapEl.classList.add("d-none");
      emptyEl.classList.remove("d-none");
      return;
    }
    emptyEl.classList.add("d-none");

    if (viewMode === "cards") {
      tableWrapEl.classList.add("d-none");
      gridEl.classList.remove("d-none");
      gridEl.innerHTML = list.map(l => `
        <div class="col">
          <div class="lead-card shadow-sm p-3 ${statusClass(l.deal_status)}">
            <div class="d-flex align-items-start gap-2 mb-2">
              <div class="lead-avatar">${escapeHtml(initials(l.name))}</div>
              <div class="flex-grow-1 min-w-0">
                <div class="fw-bold text-truncate" title="${escapeHtml(l.name)}">${escapeHtml(l.name)}</div>
                <div class="small text-muted d-flex flex-wrap gap-2">
                  <span><i class="bi bi-calendar3 me-1"></i>${escapeHtml(formatDate(l.created_at))}</span>
                  ${l.location_name ? `<span><i class="bi bi-geo-alt me-1"></i>${escapeHtml(l.location_name)}</span>` : ""}
                </div>
              </div>
            </div>

            ${l.address ? `<div class="small text-muted mb-2"><i class="bi bi-house me-1"></i>${escapeHtml(l.address)}</div>` : ""}
            ${l.comments ? `<div class="lead-comments mb-2">${escapeHtml(l.comments)}</div>` : ""}

            <div class="mt-auto pt-2 border-top d-flex flex-wrap justify-content-between align-items-center gap-2">
              <select class="form-select form-select-sm status-select-inline w-auto" data-lead-id="${l.id}" onchange="quickStatusChange(this)">
                ${statusOptionsHtml(l.deal_status)}
              </select>
              <div class="d-flex align-items-center gap-1">
                ${l.google_maps_link ? `<a href="${escapeHtml(l.google_maps_link)}" target="_blank" class="btn btn-sm btn-outline-danger py-0 px-2" title="Open in Google Maps"><i class="bi bi-geo-alt-fill"></i></a>` : ""}
                ${l.indiamart_link ? `<a href="${escapeHtml(l.indiamart_link)}" target="_blank" class="btn btn-sm btn-outline-info py-0 px-2" title="IndiaMART"><i class="bi bi-box-arrow-up-right"></i></a>` : ""}
                <button type="button" class="btn btn-sm btn-outline-secondary py-0 px-2" onclick="openEditLead(${l.id})" title="Edit"><i class="bi bi-pencil"></i></button>
                <button type="button" class="btn btn-sm btn-outline-danger py-0 px-2" onclick="deleteLead(${l.id})" title="Delete"><i class="bi bi-trash"></i></button>
              </div>
            </div>
          </div>
        </div>
      `).join("");
    } else {
      gridEl.classList.add("d-none");
      tableWrapEl.classList.remove("d-none");
      tableBodyEl.innerHTML = list.map(l => `
        <tr>
          <td class="ps-3 text-nowrap small text-muted">${escapeHtml(formatDate(l.created_at))}</td>
          <td>
            <div class="fw-bold">${escapeHtml(l.name)}</div>
            <div class="d-flex flex-wrap gap-2">
              ${l.google_maps_link ? `<a href="${escapeHtml(l.google_maps_link)}" target="_blank" class="small text-danger text-decoration-none"><i class="bi bi-geo-alt-fill me-1"></i>Maps</a>` : ""}
              ${l.indiamart_link ? `<a href="${escapeHtml(l.indiamart_link)}" target="_blank" class="small text-decoration-none"><i class="bi bi-box-arrow-up-right me-1"></i>IndiaMART</a>` : ""}
            </div>
          </td>
          <td class="small">${escapeHtml(l.location_name || "—")}</td>
          <td>
            <select class="form-select form-select-sm status-select-inline" style="min-width: 140px;" data-lead-id="${l.id}" onchange="quickStatusChange(this)">
              ${statusOptionsHtml(l.deal_status)}
            </select>
          </td>
          <td class="small text-muted" style="max-width: 280px;">
            ${l.address ? `<div><i class="bi bi-house me-1"></i>${escapeHtml(l.address)}</div>` : ""}
            ${l.comments ? `<div>${escapeHtml(l.comments)}</div>` : ""}
          </td>
          <td class="text-end pe-3 text-nowrap">
            <button type="button" class="btn btn-sm btn-outline-secondary me-1" onclick="openEditLead(${l.id})" title="Edit"><i class="bi bi-pencil"></i></button>
            <button type="button" class="btn btn-sm btn-outline-danger" onclick="deleteLead(${l.id})" title="Delete"><i class="bi bi-trash"></i></button>
          </td>
        </tr>
      `).join("");
    }
  }

  // Inline 1-click status update
  window.quickStatusChange = async function (sel) {
    const id = sel.dataset.leadId;
    const newStatus = sel.value;
    sel.disabled = true;
    try {
      const resp = await fetch(`/api/leads/${id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({ deal_status: newStatus }),
      });
      if (resp.ok) {
        const updated = await resp.json();
        const idx = allLeads.findIndex(x => String(x.id) === String(id));
        if (idx !== -1) allLeads[idx] = updated;
        render();
      }
    } finally {
      sel.disabled = false;
    }
  };

  // Add Lead
  addLeadForm.addEventListener("submit", async function (e) {
    e.preventDefault();
    const payload = {
      name: document.getElementById("lead-name").value.trim(),
      location_id: addLocationSelect.value || null,
      indiamart_link: document.getElementById("lead-indiamart").value.trim(),
      google_maps_link: document.getElementById("lead-gmaps").value.trim(),
      deal_status: document.getElementById("lead-deal-status").value,
      address: document.getElementById("lead-address").value.trim(),
      comments: document.getElementById("lead-comments").value.trim(),
    };
    const resp = await fetch("/api/leads", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify(payload),
    });
    if (resp.ok) {
      const created = await resp.json();
      allLeads.unshift(created);
      addLeadForm.reset();
      bootstrap.Modal.getOrCreateInstance(document.getElementById("addLeadModal")).hide();
      render();
    } else {
      alert("Failed to add lead.");
    }
  });

  // Edit Lead
  window.openEditLead = function (id) {
    const l = allLeads.find(x => x.id === id);
    if (!l) return;
    document.getElementById("edit-lead-id").value = l.id;
    document.getElementById("edit-lead-name").value = l.name || "";
    editLocationSelect.value = l.location_id || "";
    document.getElementById("edit-lead-indiamart").value = l.indiamart_link || "";
    document.getElementById("edit-lead-gmaps").value = l.google_maps_link || "";
    editStatusSelect.value = l.deal_status || DEAL_CHOICES[0];
    document.getElementById("edit-lead-address").value = l.address || "";
    document.getElementById("edit-lead-comments").value = l.comments || "";
    bootstrap.Modal.getOrCreateInstance(document.getElementById("editLeadModal")).show();
  };

  editLeadForm.addEventListener("submit", async function (e) {
    e.preventDefault();
    const id = document.getElementById("edit-lead-id").value;
    const payload = {
      name: document.getElementById("edit-lead-name").value.trim(),
      location_id: editLocationSelect.value || null,
      indiamart_link: document.getElementById("edit-lead-indiamart").value.trim(),
      google_maps_link: document.getElementById("edit-lead-gmaps").value.trim(),
      deal_status: editStatusSelect.value,
      address: document.getElementById("edit-lead-address").value.trim(),
      comments: document.getElementById("edit-lead-comments").value.trim(),
    };
    const resp = await fetch(`/api/leads/${id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify(payload),
    });
    if (resp.ok) {
      const updated = await resp.json();
      const idx = allLeads.findIndex(x => String(x.id) === String(id));
      if (idx !== -1) allLeads[idx] = updated;
      bootstrap.Modal.getOrCreateInstance(document.getElementById("editLeadModal")).hide();
      render();
    } else {
      alert("Failed to save changes.");
    }
  });

  // Delete Lead
  window.deleteLead = async function (id) {
    if (!confirm("Delete this lead?")) return;
    const resp = await fetch(`/api/leads/${id}`, { method: "DELETE", credentials: "same-origin" });
    if (resp.ok) {
      allLeads = allLeads.filter(x => x.id !== id);
      render();
    }
  };

  filterLocation.addEventListener("change", render);
  searchInput.addEventListener("input", render);
  clearBtn.addEventListener("click", () => {
    activeStatus = "ALL";
    filterLocation.value = "";
    searchInput.value = "";
    render();
  });

  fetchLocations().then(fetchLeads);
});
