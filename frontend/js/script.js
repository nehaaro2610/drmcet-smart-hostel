/**
 * Dr.MCET Smart Hostel Attendance & Management System
 * Shared Frontend Utilities, API Client, Charts, Maps & UI Helpers (frontend/js/script.js)
 */

(function (window) {
  "use strict";

  const DRMCET_COORDS = {
    lat: 10.6547,
    lng: 77.0458,
    radiusM: 450,
    name: "Dr. Mahalingam College of Engineering and Technology (Dr.MCET) Hostel",
    address: "Udumalai Road, Mackkinaickenpatti (Post), Pollachi - 642003, Tamil Nadu"
  };

  let csrfToken = "";

  function escapeHtml(str) {
    if (str === null || str === undefined) return "";
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function showToast(message, type = "info") {
    let container = document.getElementById("toastContainer");
    if (!container) {
      container = document.createElement("div");
      container.id = "toastContainer";
      container.className = "toast-container";
      document.body.appendChild(container);
    }
    const toast = document.createElement("div");
    toast.className = `toast ${type}`;
    toast.textContent = message;
    container.appendChild(toast);
    setTimeout(() => {
      toast.style.opacity = "0";
      toast.style.transition = "opacity 0.25s ease";
      setTimeout(() => toast.remove(), 260);
    }, 3600);
  }

  async function ensureCsrf() {
    if (csrfToken) return csrfToken;
    const res = await fetch("/api/auth/csrf", { credentials: "same-origin" });
    if (res.ok) {
      const data = await res.json();
      csrfToken = data.csrf_token || "";
    }
    return csrfToken;
  }

  async function apiFetch(url, options = {}) {
    const method = (options.method || "GET").toUpperCase();
    const headers = Object.assign({}, options.headers || {});
    if (method !== "GET" && method !== "HEAD") {
      await ensureCsrf();
      headers["X-CSRF-Token"] = csrfToken;
    }
    if (options.body && !(options.body instanceof FormData) && !headers["Content-Type"]) {
      headers["Content-Type"] = "application/json";
    }
    const res = await fetch(url, {
      credentials: "same-origin",
      ...options,
      method,
      headers
    });
    const contentType = res.headers.get("Content-Type") || "";
    const payload = contentType.includes("application/json") ? await res.json() : await res.text();
    if (!res.ok) {
      const errMsg = (payload && payload.error) ? payload.error : `Request failed (${res.status})`;
      const err = new Error(errMsg);
      err.status = res.status;
      err.payload = payload;
      throw err;
    }
    if (payload && payload.csrf_token) {
      csrfToken = payload.csrf_token;
    }
    return payload;
  }

  async function requireRole(expectedRole) {
    try {
      const sess = await apiFetch("/api/auth/session");
      if (sess.csrf_token) csrfToken = sess.csrf_token;
      if (!sess.authenticated || !sess.user) {
        window.location.href = `/login.html?role=${encodeURIComponent(expectedRole)}`;
        return null;
      }
      if (sess.user.role !== expectedRole) {
        showToast(`Redirecting to your ${sess.user.role} portal...`, "info");
        window.location.href = `/${sess.user.role}.html`;
        return null;
      }
      return sess.user;
    } catch (e) {
      window.location.href = `/login.html?role=${encodeURIComponent(expectedRole)}`;
      return null;
    }
  }

  async function logoutUser() {
    try {
      await apiFetch("/api/auth/logout", { method: "POST" });
    } catch (_) {
      // ignore
    }
    window.location.href = "/login.html";
  }

  function statusBadge(status) {
    const s = String(status || "").trim();
    const low = s.toLowerCase();
    let cls = "badge-neutral";
    if (["present", "approved", "verified", "resolved", "success", "confirmed", "available", "active", "regular (>=75%)"].includes(low)) {
      cls = "badge-success";
    } else if (["late", "pending", "pending review", "under review", "in progress", "condonation warning (65-74.9%)", "pending manual review"].includes(low)) {
      cls = "badge-warning";
    } else if (["absent", "rejected", "failed", "flagged", "declined", "urgent", "high", "attendance shortage (<65%)"].includes(low)) {
      cls = "badge-danger";
    } else if (["on leave", "submitted", "completed", "full"].includes(low)) {
      cls = "badge-info";
    }
    return `<span class="badge ${cls}">${escapeHtml(s)}</span>`;
  }

  function animateCounter(el, targetValue, suffix = "") {
    if (!el) return;
    const end = parseFloat(targetValue) || 0;
    const isFloat = String(targetValue).includes(".");
    const duration = 650;
    const startTime = performance.now();
    function frame(now) {
      const progress = Math.min(1, (now - startTime) / duration);
      const val = end * (1 - Math.pow(1 - progress, 3));
      el.textContent = (isFloat ? val.toFixed(1) : Math.round(val)) + suffix;
      if (progress < 1) requestAnimationFrame(frame);
    }
    requestAnimationFrame(frame);
  }

  function haversineMeters(lat1, lon1, lat2, lon2) {
    const R = 6371000;
    const toRad = (deg) => (deg * Math.PI) / 180;
    const p1 = toRad(lat1), p2 = toRad(lat2);
    const dp = toRad(lat2 - lat1), dl = toRad(lon2 - lon1);
    const a = Math.sin(dp / 2) ** 2 + Math.cos(p1) * Math.cos(p2) * Math.sin(dl / 2) ** 2;
    return Math.round(2 * R * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a)) * 100) / 100;
  }

  /* ---------------- Zero-Dependency Institutional Canvas Charts ---------------- */
  const McetCharts = {
    drawBarChart(canvas, labels, values, options = {}) {
      if (!canvas) return;
      const ctx = canvas.getContext("2d");
      const dpr = window.devicePixelRatio || 1;
      const rect = canvas.parentElement.getBoundingClientRect();
      const w = Math.max(280, rect.width || 420);
      const h = Math.max(210, rect.height || 240);
      canvas.width = w * dpr;
      canvas.height = h * dpr;
      ctx.scale(dpr, dpr);
      ctx.clearRect(0, 0, w, h);

      const padL = 44, padR = 16, padT = 22, padB = 34;
      const plotW = w - padL - padR;
      const plotH = h - padT - padB;
      const maxVal = options.maxVal || Math.max(10, ...values) * 1.15;

      // Grid lines
      ctx.strokeStyle = "#e2e8f0";
      ctx.lineWidth = 1;
      ctx.font = "11px Segoe UI, sans-serif";
      ctx.fillStyle = "#64748b";
      for (let i = 0; i <= 4; i++) {
        const y = padT + (plotH * i) / 4;
        const val = Math.round(maxVal * (1 - i / 4));
        ctx.beginPath();
        ctx.moveTo(padL, y);
        ctx.lineTo(w - padR, y);
        ctx.stroke();
        ctx.textAlign = "right";
        ctx.fillText(val + (options.unit || ""), padL - 6, y + 4);
      }

      if (!labels.length) {
        ctx.textAlign = "center";
        ctx.fillText("No chart data yet", w / 2, h / 2);
        return;
      }

      const slotW = plotW / labels.length;
      const barW = Math.min(42, slotW * 0.56);

      labels.forEach((lbl, idx) => {
        const val = values[idx] || 0;
        const barH = Math.max(2, (val / maxVal) * plotH);
        const x = padL + idx * slotW + (slotW - barW) / 2;
        const y = padT + plotH - barH;

        ctx.fillStyle = options.color || (idx % 2 === 0 ? "#0b2545" : "#2563eb");
        ctx.beginPath();
        ctx.roundRect ? ctx.roundRect(x, y, barW, barH, [4, 4, 0, 0]) : ctx.rect(x, y, barW, barH);
        ctx.fill();

        ctx.fillStyle = "#0f172a";
        ctx.textAlign = "center";
        ctx.font = "bold 11px Segoe UI, sans-serif";
        ctx.fillText(val + (options.unit || ""), x + barW / 2, y - 5);

        ctx.fillStyle = "#475569";
        ctx.font = "11px Segoe UI, sans-serif";
        ctx.fillText(String(lbl).slice(0, 10), x + barW / 2, padT + plotH + 16);
      });
    },

    drawDoughnutChart(canvas, items) {
      if (!canvas) return;
      const ctx = canvas.getContext("2d");
      const dpr = window.devicePixelRatio || 1;
      const rect = canvas.parentElement.getBoundingClientRect();
      const w = Math.max(260, rect.width || 360);
      const h = Math.max(210, rect.height || 240);
      canvas.width = w * dpr;
      canvas.height = h * dpr;
      ctx.scale(dpr, dpr);
      ctx.clearRect(0, 0, w, h);

      const total = items.reduce((sum, it) => sum + (it.value || 0), 0);
      const cx = Math.min(w * 0.34, 125);
      const cy = h / 2;
      const r = Math.min(cx - 16, cy - 16, 82);

      if (total === 0) {
        ctx.strokeStyle = "#cbd5e1";
        ctx.lineWidth = 22;
        ctx.beginPath();
        ctx.arc(cx, cy, r, 0, Math.PI * 2);
        ctx.stroke();
        ctx.fillStyle = "#64748b";
        ctx.font = "12px Segoe UI, sans-serif";
        ctx.textAlign = "center";
        ctx.fillText("No data", cx, cy + 4);
        return;
      }

      let startAngle = -Math.PI / 2;
      items.forEach((it) => {
        const val = it.value || 0;
        if (val <= 0) return;
        const slice = (val / total) * Math.PI * 2;
        ctx.beginPath();
        ctx.arc(cx, cy, r, startAngle, startAngle + slice);
        ctx.strokeStyle = it.color;
        ctx.lineWidth = 24;
        ctx.stroke();
        startAngle += slice;
      });

      // Center total
      ctx.fillStyle = "#0b2545";
      ctx.font = "bold 18px Segoe UI, sans-serif";
      ctx.textAlign = "center";
      ctx.fillText(String(total), cx, cy + 2);
      ctx.fillStyle = "#64748b";
      ctx.font = "11px Segoe UI, sans-serif";
      ctx.fillText("Total", cx, cy + 17);

      // Legend on right
      const legX = cx + r + 32;
      let legY = Math.max(34, cy - (items.length * 24) / 2);
      items.forEach((it) => {
        ctx.fillStyle = it.color;
        ctx.fillRect(legX, legY - 9, 12, 12);
        ctx.fillStyle = "#1e293b";
        ctx.textAlign = "left";
        ctx.font = "600 12px Segoe UI, sans-serif";
        ctx.fillText(`${it.label}: ${it.value}`, legX + 18, legY + 1);
        legY += 24;
      });
    }
  };

  /* ---------------- Interactive Map (Leaflet + Offline Campus Radar Fallback) ---------------- */
  function renderHostelMap(containerId, userCoords = null) {
    const el = document.getElementById(containerId);
    if (!el) return;

    // Use Leaflet if loaded from CDN, otherwise render interactive institutional campus coordinate map
    if (typeof window.L !== "undefined") {
      if (el._leafletMap) {
        el._leafletMap.remove();
      }
      el.innerHTML = "";
      const map = window.L.map(el).setView([DRMCET_COORDS.lat, DRMCET_COORDS.lng], 16);
      el._leafletMap = map;
      window.L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 19,
        attribution: "&copy; OpenStreetMap contributors"
      }).addTo(map);

      window.L.marker([DRMCET_COORDS.lat, DRMCET_COORDS.lng])
        .addTo(map)
        .bindPopup(`<strong>${DRMCET_COORDS.name}</strong><br>${DRMCET_COORDS.address}`)
        .openPopup();

      window.L.circle([DRMCET_COORDS.lat, DRMCET_COORDS.lng], {
        color: "#2563eb",
        fillColor: "#93c5fd",
        fillOpacity: 0.22,
        radius: DRMCET_COORDS.radiusM
      }).addTo(map);

      if (userCoords) {
        window.L.marker([userCoords.lat, userCoords.lng])
          .addTo(map)
          .bindPopup("Your Current Location")
          .openPopup();
        window.L.polyline(
          [[DRMCET_COORDS.lat, DRMCET_COORDS.lng], [userCoords.lat, userCoords.lng]],
          { color: "#0b2545", dashArray: "6, 6" }
        ).addTo(map);
        map.fitBounds([[DRMCET_COORDS.lat, DRMCET_COORDS.lng], [userCoords.lat, userCoords.lng]], { padding: [40, 40] });
      }
      return;
    }

    // Clean Offline/Fallback SVG Radar Visualization (never breaks!)
    const dist = userCoords ? haversineMeters(userCoords.lat, userCoords.lng, DRMCET_COORDS.lat, DRMCET_COORDS.lng) : null;
    const inside = dist !== null && dist <= DRMCET_COORDS.radiusM;
    el.innerHTML = `
      <div style="width:100%;height:100%;display:flex;flex-direction:column;justify-content:space-between;padding:18px;background:linear-gradient(135deg,#0b2545 0%,#13315c 100%);color:#fff;">
        <div style="display:flex;justify-content:space-between;align-items:flex-start;flex-wrap:wrap;gap:10px;">
          <div>
            <span style="font-size:0.75rem;color:#93c5fd;text-transform:uppercase;font-weight:700;">Verified Campus Geofence</span>
            <h4 style="margin:4px 0 2px;font-size:1.05rem;">${escapeHtml(DRMCET_COORDS.name)}</h4>
            <div style="font-size:0.82rem;color:#cbd5e1;">Lat: ${DRMCET_COORDS.lat}° N | Lng: ${DRMCET_COORDS.lng}° E | Radius: ${DRMCET_COORDS.radiusM}m</div>
          </div>
          <span class="badge ${dist === null ? "badge-info" : (inside ? "badge-success" : "badge-danger")}">
            ${dist === null ? "Hostel Pin Active" : (inside ? `Inside Geofence (${dist} m)` : `Outside Geofence (${dist} m)`)}
          </span>
        </div>
        <div style="display:flex;align-items:center;justify-content:center;flex:1;">
          <svg viewBox="0 0 360 180" style="max-height:190px;width:100%;">
            <circle cx="180" cy="90" r="72" fill="rgba(59,130,246,0.18)" stroke="#60a5fa" stroke-dasharray="5 4" stroke-width="1.5"/>
            <circle cx="180" cy="90" r="38" fill="rgba(59,130,246,0.22)" stroke="#93c5fd" stroke-width="1"/>
            <circle cx="180" cy="90" r="7" fill="#d4af37" stroke="#fff" stroke-width="2"/>
            <text x="180" y="112" text-anchor="middle" fill="#ffffff" font-size="10" font-weight="700">Dr.MCET Hostel (10.6547, 77.0458)</text>
            ${userCoords ? `<circle cx="${inside ? 204 : 285}" cy="${inside ? 72 : 42}" r="6" fill="${inside ? "#22c55e" : "#ef4444"}" stroke="#fff" stroke-width="2"/>
              <text x="${inside ? 204 : 285}" y="${inside ? 60 : 30}" text-anchor="middle" fill="#dbeafe" font-size="9.5">You (${dist}m)</text>` : ""}
          </svg>
        </div>
        <div style="font-size:0.78rem;color:#bfdbfe;display:flex;justify-content:space-between;flex-wrap:wrap;gap:8px;">
          <span>${escapeHtml(DRMCET_COORDS.address)}</span>
          <span>Use Google Maps / OpenStreetMap links below for turn-by-turn navigation</span>
        </div>
      </div>
    `;
  }

  function initDashboardSidebar(onTabChange) {
    const sidebar = document.getElementById("dashboardSidebar");
    const overlay = document.getElementById("sidebarOverlay");
    const toggleBtn = document.getElementById("sidebarToggleBtn");

    function closeMobileSidebar() {
      if (sidebar) sidebar.classList.remove("open");
      if (overlay) overlay.classList.remove("open");
    }

    if (toggleBtn && sidebar) {
      toggleBtn.addEventListener("click", () => {
        sidebar.classList.toggle("open");
        if (overlay) overlay.classList.toggle("open");
      });
    }
    if (overlay) {
      overlay.addEventListener("click", closeMobileSidebar);
    }

    const links = document.querySelectorAll(".sidebar-link[data-tab]");
    links.forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = btn.getAttribute("data-tab");
        if (target === "logout") {
          logoutUser();
          return;
        }
        links.forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
        const panel = document.getElementById(`tab-${target}`);
        if (panel) panel.classList.add("active");
        closeMobileSidebar();
        if (typeof onTabChange === "function") onTabChange(target);
      });
    });
  }

  /* ---------------- Landing Page Initialization ---------------- */
  document.addEventListener("DOMContentLoaded", () => {
    // Login popup dropdown toggle (on index.html)
    const loginToggleBtn = document.getElementById("loginDropdownBtn");
    const loginMenu = document.getElementById("loginPopupMenu");
    if (loginToggleBtn && loginMenu) {
      loginToggleBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        loginMenu.classList.toggle("open");
      });
      document.addEventListener("click", (e) => {
        if (!loginMenu.contains(e.target) && e.target !== loginToggleBtn) {
          loginMenu.classList.remove("open");
        }
      });
    }

    const mobileNavBtn = document.getElementById("mobileNavToggle");
    const navLinks = document.getElementById("mainNavLinks");
    if (mobileNavBtn && navLinks) {
      mobileNavBtn.addEventListener("click", () => navLinks.classList.toggle("open"));
    }
  });

  window.McetPortal = {
    DRMCET_COORDS,
    escapeHtml,
    showToast,
    apiFetch,
    ensureCsrf,
    requireRole,
    logoutUser,
    statusBadge,
    animateCounter,
    haversineMeters,
    McetCharts,
    renderHostelMap,
    initDashboardSidebar
  };
})(window);
