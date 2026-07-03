(() => {
  const grid = document.getElementById("grid");
  const recList = document.getElementById("rec-list");
  const recFilter = document.getElementById("rec-camera-filter");
  const recTriggerFilter = document.getElementById("rec-trigger-filter");
  const recAfter = document.getElementById("rec-after");
  const recBefore = document.getElementById("rec-before");
  const recRangeWrap = document.getElementById("rec-range");
  const recPresets = document.querySelectorAll(".rec-presets .preset");
  const recCount = document.getElementById("rec-count");
  const recClear = document.getElementById("rec-clear");
  const recRefresh = document.getElementById("rec-refresh");
  const recBulkBar = document.getElementById("rec-bulkbar");
  const recSelCount = document.getElementById("rec-selected-count");
  const recSelectAll = document.getElementById("rec-select-all");
  const recClearSel = document.getElementById("rec-clear-sel");
  const recDelSelected = document.getElementById("rec-del-selected");
  const statusPill = document.getElementById("status-pill");
  const clockEl = document.getElementById("clock");
  const tabs = document.querySelectorAll(".tab");
  const views = { live: document.getElementById("view-live"), recordings: document.getElementById("view-recordings") };
  const player = document.getElementById("player");
  const playerVideo = document.getElementById("player-video");
  const playerMeta = document.getElementById("player-meta");
  const playerClose = document.getElementById("player-close");

  let cameras = [];
  let cameraTiles = new Map();
  let activeView = "live";
  let selectedRecs = new Set();

  function fmtTime(epoch) {
    if (!epoch) return "--";
    const d = new Date(epoch * 1000);
    return d.toLocaleString();
  }

  function fmtDuration(secs) {
    if (!secs || secs < 0) return "--:--";
    const m = Math.floor(secs / 60);
    const s = Math.floor(secs % 60);
    return `${m}:${s.toString().padStart(2, "0")}`;
  }

  function fmtBytes(b) {
    if (!b || b <= 0) return "0 B";
    const u = ["B", "KB", "MB", "GB", "TB"];
    let i = 0;
    let v = b;
    while (v >= 1024 && i < u.length - 1) {
      v /= 1024;
      i++;
    }
    return `${v.toFixed(v < 10 ? 1 : 0)} ${u[i]}`;
  }

  function tickClock() {
    const d = new Date();
    const hh = d.getHours().toString().padStart(2, "0");
    const mm = d.getMinutes().toString().padStart(2, "0");
    const ss = d.getSeconds().toString().padStart(2, "0");
    clockEl.textContent = `${hh}:${mm}:${ss}`;
  }
  setInterval(tickClock, 1000);
  tickClock();

  function setStatus(state, label) {
    statusPill.className = `pill ${state}`;
    statusPill.querySelector(".label").textContent = label;
  }

  function createTile(cam) {
    const tile = document.createElement("div");
    tile.className = "cam-tile";
    tile.dataset.id = cam.id;
    tile.innerHTML = `
      <img class="cam-feed" alt="${cam.name}" />
      <div class="cam-corners"><span class="tl"></span><span class="tr"></span><span class="bl"></span><span class="br"></span></div>
      <div class="cam-overlay">
        <div class="top">
          <span class="cam-name">${cam.name}</span>
          <span class="det-state"></span>
        </div>
        <div class="bot">
          <span class="cam-stats">--</span>
          <span class="cam-id">${cam.id.toUpperCase()}</span>
        </div>
      </div>
      <button class="tile-expand" aria-label="Expand" title="Fullscreen"></button>
      <button class="tile-config" aria-label="Configure" title="Configure detection"></button>
    `;
    const img = tile.querySelector(".cam-feed");
    img.src = `/api/cameras/${cam.id}/stream?t=${Date.now()}`;
    img.addEventListener("error", () => tile.classList.add("offline"));
    img.addEventListener("load", () => tile.classList.remove("offline"));

    tile.querySelector(".tile-config").addEventListener("click", e => {
      e.stopPropagation();
      openEditor(cam.id);
    });
    tile.addEventListener("click", e => {
      // Don't toggle fullscreen when clicking the embedded buttons
      if (e.target.closest(".tile-config") || e.target.closest(".tile-expand")) return;
      toggleFullscreen(tile);
    });
    return tile;
  }

  function toggleFullscreen(tile) {
    const expanded = tile.classList.toggle("expanded");
    grid.classList.toggle("has-expanded", expanded);
    // When one tile expands, hide the others (keeps streams alive but offscreen)
    cameraTiles.forEach(t => {
      if (t !== tile) t.classList.toggle("hidden-by-expand", expanded);
    });
  }

  function exitFullscreen() {
    cameraTiles.forEach(t => {
      t.classList.remove("expanded");
      t.classList.remove("hidden-by-expand");
    });
    grid.classList.remove("has-expanded");
  }

  function renderGrid() {
    grid.innerHTML = "";
    cameraTiles.clear();
    const visible = cameras.filter(c => c.enabled);
    grid.dataset.count = Math.min(visible.length, 6);
    for (const cam of visible) {
      const tile = createTile(cam);
      grid.appendChild(tile);
      cameraTiles.set(cam.id, tile);
    }
  }

  function updateTileStatus(cam) {
    const tile = cameraTiles.get(cam.id);
    if (!tile) return;
    if (!cam.connected) tile.classList.add("offline"); else tile.classList.remove("offline");
    tile.classList.toggle("recording", !!cam.is_recording);
    const stats = tile.querySelector(".cam-stats");
    const detState = tile.querySelector(".det-state");
    const res = cam.width && cam.height ? `${cam.width}x${cam.height}` : "--";
    stats.textContent = `${res}  ·  ${cam.fps || 0} fps`;

    let badge = "";
    const d = cam.last_detection;
    const recentDet = d && (Date.now() / 1000 - d.at) < 8;
    if (cam.is_recording && d) {
      badge = `<span class="rec-badge">REC · ${d.name.toUpperCase()} ${Math.round(d.confidence * 100)}%</span>`;
    } else if (cam.is_recording) {
      badge = `<span class="rec-badge">REC</span>`;
    } else if (recentDet) {
      badge = `<span class="det-badge">${d.name.toUpperCase()} ${Math.round(d.confidence * 100)}%</span>`;
    }
    detState.innerHTML = badge;
  }

  async function pollCameras() {
    try {
      const r = await fetch("/api/cameras");
      const j = await r.json();
      const incoming = j.cameras || [];
      const sigPrev = cameras.map(c => c.id + ":" + (c.enabled ? 1 : 0)).join(",");
      const sigNew = incoming.map(c => c.id + ":" + (c.enabled ? 1 : 0)).join(",");
      if (sigPrev !== sigNew) {
        cameras = incoming;
        renderGrid();
        populateCameraFilter();
      } else {
        cameras = incoming;
      }
      let anyConnected = false;
      for (const cam of cameras) {
        updateTileStatus(cam);
        if (cam.connected) anyConnected = true;
      }
      const connectedCount = cameras.filter(c => c.connected).length;
      if (connectedCount === cameras.length && cameras.length > 0) setStatus("ok", `${connectedCount}/${cameras.length} ONLINE`);
      else if (anyConnected) setStatus("", `${connectedCount}/${cameras.length} ONLINE`);
      else setStatus("err", "OFFLINE");
    } catch (e) {
      setStatus("err", "API DOWN");
    }
  }

  function populateCameraFilter() {
    const current = recFilter.value;
    recFilter.innerHTML = `<option value="">All cameras</option>` +
      cameras.map(c => `<option value="${c.id}">${c.name}</option>`).join("");
    if (current) recFilter.value = current;
  }

  let activePreset = "all";

  function toLocalDateTime(epoch) {
    const d = new Date(epoch * 1000);
    const pad = n => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth()+1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }
  function fromLocalDateTime(s) {
    if (!s) return null;
    const t = new Date(s);
    return isNaN(t.getTime()) ? null : t.getTime() / 1000;
  }

  function applyPreset(preset) {
    activePreset = preset;
    recPresets.forEach(b => b.classList.toggle("active", b.dataset.preset === preset));
    recRangeWrap.hidden = preset !== "custom";
    const now = Date.now() / 1000;
    const presets = { "1h": 3600, "24h": 86400, "7d": 7 * 86400 };
    if (preset in presets) {
      recAfter.value = toLocalDateTime(now - presets[preset]);
      recBefore.value = "";
    } else if (preset === "all") {
      recAfter.value = "";
      recBefore.value = "";
    } else if (preset === "custom") {
      if (!recAfter.value) recAfter.value = toLocalDateTime(now - 86400);
    }
  }

  async function loadTriggerOptions() {
    try {
      const r = await fetch("/api/recordings/triggers");
      const j = await r.json();
      const cur = recTriggerFilter.value;
      recTriggerFilter.innerHTML = `<option value="">All</option>` +
        (j.triggers || []).map(t => `<option value="${t}">${t.toUpperCase()}</option>`).join("");
      if (cur) recTriggerFilter.value = cur;
    } catch (e) { /* non-fatal */ }
  }

  async function loadRecordings() {
    try {
      const params = new URLSearchParams();
      if (recFilter.value) params.set("camera_id", recFilter.value);
      if (recTriggerFilter.value) params.set("trigger", recTriggerFilter.value);
      const a = fromLocalDateTime(recAfter.value);
      const b = fromLocalDateTime(recBefore.value);
      if (a !== null) params.set("after", a);
      if (b !== null) params.set("before", b);
      params.set("limit", 500);
      const url = "/api/recordings?" + params.toString();
      const r = await fetch(url);
      const j = await r.json();
      const rows = j.recordings || [];
      if (rows.length) {
        const total = rows.reduce((s, r) => s + (r.size_bytes || 0), 0);
        recCount.textContent = `· ${rows.length} (${fmtBytes(total)})`;
      } else {
        recCount.textContent = "";
      }
      renderRecordings(rows);
    } catch (e) {
      recList.innerHTML = `<p style="color:var(--text-dim);font-family:var(--mono)">Failed to load recordings.</p>`;
    }
  }

  let recDebounce = null;
  function scheduleReload() {
    clearTimeout(recDebounce);
    recDebounce = setTimeout(loadRecordings, 200);
  }

  function updateBulkBar() {
    const n = selectedRecs.size;
    if (recSelCount) recSelCount.textContent = `${n} selected`;
    if (recBulkBar) recBulkBar.hidden = n === 0;
    if (recDelSelected) recDelSelected.disabled = n === 0;
  }

  function clearSelection() {
    selectedRecs.clear();
    updateBulkBar();
    // remove visual from any cards currently in DOM
    recList.querySelectorAll(".rec-card.selected").forEach(c => c.classList.remove("selected"));
    recList.querySelectorAll(".rec-check").forEach(cb => cb.checked = false);
  }

  function renderRecordings(rows) {
    if (!rows.length) {
      recList.innerHTML = `<p style="color:var(--text-faint);font-family:var(--mono);letter-spacing:0.2em">NO EVENTS RECORDED YET</p>`;
      updateBulkBar();
      return;
    }
    recList.innerHTML = rows.map(r => {
      const thumb = r.thumbnail_path
        ? `<img src="/api/recordings/${r.id}/thumbnail" alt="" loading="lazy" />`
        : "";
      const checked = selectedRecs.has(String(r.id)) ? "checked" : "";
      return `
        <div class="rec-card" data-id="${r.id}">
          <div class="rec-thumb">
            ${thumb}
            <span class="badge">${(r.trigger || "EVENT").toUpperCase()}</span>
            <input type="checkbox" class="rec-check" data-id="${r.id}" ${checked} />
          </div>
          <div class="rec-meta">
            <span class="rec-cam">${r.camera_name}</span>
            <span class="rec-time">${fmtTime(r.started_at)}</span>
            <span class="rec-dur">DUR ${fmtDuration(r.duration_seconds)}</span>
            <div class="rec-actions">
              <button class="btn play">PLAY</button>
              <button class="btn del">DELETE</button>
            </div>
          </div>
        </div>
      `;
    }).join("");

    recList.querySelectorAll(".rec-card").forEach(card => {
      const id = card.dataset.id;
      const numId = String(id);
      if (selectedRecs.has(numId)) card.classList.add("selected");

      const check = card.querySelector(".rec-check");
      if (check) {
        check.addEventListener("click", e => e.stopPropagation());
        check.addEventListener("change", () => {
          if (check.checked) {
            selectedRecs.add(numId);
            card.classList.add("selected");
          } else {
            selectedRecs.delete(numId);
            card.classList.remove("selected");
          }
          updateBulkBar();
        });
      }

      card.querySelector(".play").addEventListener("click", e => { e.stopPropagation(); openPlayer(id); });
      card.querySelector(".del").addEventListener("click", async e => {
        e.stopPropagation();
        if (!confirm("Delete this recording?")) return;
        selectedRecs.delete(numId);
        await fetch(`/api/recordings/${id}`, { method: "DELETE" });
        loadRecordings();
      });
      card.addEventListener("click", () => openPlayer(id));
    });
    updateBulkBar();
  }

  function openPlayer(id) {
    playerVideo.src = `/api/recordings/${id}/file`;
    fetch(`/api/recordings/${id}`).then(r => r.json()).then(meta => {
      playerMeta.textContent = `${meta.camera_name}  ·  ${fmtTime(meta.started_at)}  ·  ${fmtDuration(meta.duration_seconds)}`;
    }).catch(() => { playerMeta.textContent = ""; });
    player.classList.remove("hidden");
  }
  function closePlayer() {
    playerVideo.pause();
    playerVideo.removeAttribute("src");
    playerVideo.load();
    player.classList.add("hidden");
  }
  playerClose.addEventListener("click", closePlayer);
  player.addEventListener("click", e => { if (e.target === player) closePlayer(); });
  document.addEventListener("keydown", e => {
    if (e.key === "Escape") {
      if (!player.classList.contains("hidden")) closePlayer();
      else exitFullscreen();
    }
  });

  // Tabs
  tabs.forEach(t => t.addEventListener("click", () => {
    tabs.forEach(x => x.classList.remove("active"));
    t.classList.add("active");
    activeView = t.dataset.view;
    Object.entries(views).forEach(([k, v]) => v.classList.toggle("active", k === activeView));
    if (activeView === "recordings") {
      loadTriggerOptions();
      loadRecordings();
    }
  }));

  recRefresh.addEventListener("click", () => { loadTriggerOptions(); loadRecordings(); });
  recFilter.addEventListener("change", () => { clearSelection(); loadRecordings(); });
  recTriggerFilter.addEventListener("change", () => { clearSelection(); loadRecordings(); });
  recAfter.addEventListener("change", () => { clearSelection(); scheduleReload(); });
  recBefore.addEventListener("change", () => { clearSelection(); scheduleReload(); });
  recPresets.forEach(btn => btn.addEventListener("click", () => {
    clearSelection();
    applyPreset(btn.dataset.preset);
    loadRecordings();
  }));
  recClear.addEventListener("click", () => {
    clearSelection();
    recFilter.value = "";
    recTriggerFilter.value = "";
    applyPreset("all");
    loadRecordings();
  });

  // Bulk selection actions (multi-delete)
  recSelectAll?.addEventListener("click", () => {
    recList.querySelectorAll(".rec-card").forEach(card => {
      const id = String(card.dataset.id);
      selectedRecs.add(id);
      card.classList.add("selected");
      const cb = card.querySelector(".rec-check");
      if (cb) cb.checked = true;
    });
    updateBulkBar();
  });
  recClearSel?.addEventListener("click", () => {
    clearSelection();
  });
  recDelSelected?.addEventListener("click", async () => {
    if (!selectedRecs.size) return;
    if (!confirm(`Delete ${selectedRecs.size} recording(s)? This cannot be undone.`)) return;
    const ids = Array.from(selectedRecs);
    try {
      const r = await fetch("/api/recordings", {
        method: "DELETE",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ids }),
      });
      if (!r.ok) throw new Error(await r.text());
    } catch (e) {
      alert("Bulk delete failed: " + (e.message || e));
    } finally {
      selectedRecs.clear();
      loadRecordings();
    }
  });

  // ----- Editor (per-camera classes + ignore zones) -----
  const editor = document.getElementById("editor");
  const editorTitle = document.getElementById("editor-title");
  const editorSnap = document.getElementById("editor-snapshot");
  const editorCanvas = document.getElementById("editor-canvas");
  const editorClassesEl = document.getElementById("editor-classes");
  const editorZonesEl = document.getElementById("editor-zones");
  const editorClose = document.getElementById("editor-close");
  const editorCancel = document.getElementById("editor-cancel");
  const editorSave = document.getElementById("editor-save");
  const editorNewZone = document.getElementById("editor-new-zone");
  const editorClearZones = document.getElementById("editor-clear-zones");

  let editorState = null; // { camId, classesAll, classesEnabled, zones, currentZone, selectedZone }
  let allClasses = null;

  async function loadAllClasses() {
    if (allClasses) return allClasses;
    const r = await fetch("/api/detector/classes");
    const j = await r.json();
    allClasses = j.classes;
    return allClasses;
  }

  async function openEditor(camId) {
    const cam = cameras.find(c => c.id === camId);
    if (!cam) return;
    await loadAllClasses();
    editorState = {
      camId,
      classesEnabled: new Set(cam.classes || []),
      zones: (cam.ignore_zones || []).map(p => p.map(pt => [pt[0], pt[1]])),
      currentZone: null,
      selectedZone: null,
    };
    editorTitle.textContent = `CONFIGURE · ${cam.name.toUpperCase()}`;
    editorSnap.src = `/api/cameras/${camId}/snapshot?t=${Date.now()}`;
    renderEditorClasses();
    renderEditorZones();
    editor.classList.remove("hidden");
    // Wait for snapshot to load to size canvas
    editorSnap.onload = () => {
      sizeEditorCanvas();
      drawEditorCanvas();
    };
  }

  function closeEditor() {
    editor.classList.add("hidden");
    editorState = null;
  }

  function renderEditorClasses() {
    editorClassesEl.innerHTML = allClasses.map(name => {
      const checked = editorState.classesEnabled.has(name);
      return `<label class="class-chip ${checked ? "on" : ""}"><input type="checkbox" data-name="${name}" ${checked ? "checked" : ""}/>${name}</label>`;
    }).join("");
    editorClassesEl.querySelectorAll("input").forEach(inp => {
      inp.addEventListener("change", () => {
        const name = inp.dataset.name;
        if (inp.checked) editorState.classesEnabled.add(name);
        else editorState.classesEnabled.delete(name);
        inp.parentElement.classList.toggle("on", inp.checked);
      });
    });
  }

  function renderEditorZones() {
    if (!editorState.zones.length) {
      editorZonesEl.innerHTML = `<p class="editor-hint" style="margin:0">No zones yet. Click NEW ZONE, then click on the snapshot to add points.</p>`;
      return;
    }
    editorZonesEl.innerHTML = editorState.zones.map((z, i) => `
      <div class="zone-row ${editorState.selectedZone === i ? "sel" : ""}" data-idx="${i}">
        <span>ZONE ${i + 1}  ·  ${z.length} pts</span>
        <button class="btn" data-act="del">DEL</button>
      </div>
    `).join("");
    editorZonesEl.querySelectorAll(".zone-row").forEach(row => {
      row.addEventListener("click", () => {
        editorState.selectedZone = parseInt(row.dataset.idx, 10);
        renderEditorZones();
        drawEditorCanvas();
      });
      row.querySelector(`[data-act="del"]`).addEventListener("click", e => {
        e.stopPropagation();
        editorState.zones.splice(parseInt(row.dataset.idx, 10), 1);
        editorState.selectedZone = null;
        renderEditorZones();
        drawEditorCanvas();
      });
    });
  }

  function sizeEditorCanvas() {
    const r = editorSnap.getBoundingClientRect();
    editorCanvas.width = r.width;
    editorCanvas.height = r.height;
    editorCanvas.style.width = r.width + "px";
    editorCanvas.style.height = r.height + "px";
  }

  function drawEditorCanvas() {
    const ctx = editorCanvas.getContext("2d");
    const W = editorCanvas.width;
    const H = editorCanvas.height;
    ctx.clearRect(0, 0, W, H);

    const drawPoly = (poly, color, fill, closed) => {
      if (!poly.length) return;
      ctx.beginPath();
      poly.forEach(([nx, ny], i) => {
        const x = nx * W, y = ny * H;
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      });
      if (closed) ctx.closePath();
      ctx.lineWidth = 2;
      ctx.strokeStyle = color;
      if (fill && closed) {
        ctx.fillStyle = fill;
        ctx.fill();
      }
      ctx.stroke();
      poly.forEach(([nx, ny]) => {
        const x = nx * W, y = ny * H;
        ctx.beginPath();
        ctx.arc(x, y, 5, 0, Math.PI * 2);
        ctx.fillStyle = color;
        ctx.fill();
      });
    };

    editorState.zones.forEach((poly, i) => {
      const sel = editorState.selectedZone === i;
      drawPoly(poly, sel ? "#ff1a1a" : "#ffae3b", sel ? "rgba(255,26,26,0.18)" : "rgba(255,174,59,0.14)", true);
    });

    if (editorState.currentZone) {
      drawPoly(editorState.currentZone, "#ff1a1a", "rgba(255,26,26,0.10)", false);
    }
  }

  function canvasToNorm(evt) {
    const r = editorCanvas.getBoundingClientRect();
    const x = (evt.clientX - r.left) / r.width;
    const y = (evt.clientY - r.top) / r.height;
    return [Math.max(0, Math.min(1, x)), Math.max(0, Math.min(1, y))];
  }

  editorCanvas.addEventListener("click", e => {
    if (!editorState) return;
    if (!editorState.currentZone) return; // only add points when actively drawing
    editorState.currentZone.push(canvasToNorm(e));
    drawEditorCanvas();
  });

  editorCanvas.addEventListener("dblclick", e => {
    if (!editorState || !editorState.currentZone) return;
    finishCurrentZone();
  });

  editorCanvas.addEventListener("contextmenu", e => {
    e.preventDefault();
    if (!editorState) return;
    // Right-click on a point in any zone removes it
    const r = editorCanvas.getBoundingClientRect();
    const cx = (e.clientX - r.left) / r.width;
    const cy = (e.clientY - r.top) / r.height;
    const hitR = 8 / r.width; // tolerance ~8px in normalized x
    let removed = false;
    if (editorState.currentZone) {
      for (let i = 0; i < editorState.currentZone.length; i++) {
        const [x, y] = editorState.currentZone[i];
        if (Math.hypot(x - cx, y - cy) < hitR) {
          editorState.currentZone.splice(i, 1);
          removed = true;
          break;
        }
      }
    }
    if (!removed) {
      for (let zi = 0; zi < editorState.zones.length; zi++) {
        const poly = editorState.zones[zi];
        for (let i = 0; i < poly.length; i++) {
          const [x, y] = poly[i];
          if (Math.hypot(x - cx, y - cy) < hitR) {
            poly.splice(i, 1);
            if (poly.length < 3) editorState.zones.splice(zi, 1);
            removed = true;
            break;
          }
        }
        if (removed) break;
      }
    }
    if (removed) {
      renderEditorZones();
      drawEditorCanvas();
    }
  });

  function finishCurrentZone() {
    if (!editorState.currentZone || editorState.currentZone.length < 3) {
      editorState.currentZone = null;
      drawEditorCanvas();
      return;
    }
    editorState.zones.push(editorState.currentZone);
    editorState.currentZone = null;
    editorState.selectedZone = editorState.zones.length - 1;
    renderEditorZones();
    drawEditorCanvas();
  }

  editorNewZone.addEventListener("click", () => {
    if (!editorState) return;
    if (editorState.currentZone && editorState.currentZone.length >= 3) finishCurrentZone();
    editorState.currentZone = [];
    drawEditorCanvas();
  });

  editorClearZones.addEventListener("click", () => {
    if (!editorState) return;
    if (!confirm("Remove all ignore zones for this camera?")) return;
    editorState.zones = [];
    editorState.currentZone = null;
    editorState.selectedZone = null;
    renderEditorZones();
    drawEditorCanvas();
  });

  document.addEventListener("keydown", e => {
    if (editor.classList.contains("hidden")) return;
    if (e.key === "Enter" && editorState && editorState.currentZone) finishCurrentZone();
    if (e.key === "Escape") closeEditor();
  });

  window.addEventListener("resize", () => {
    if (editor.classList.contains("hidden")) return;
    sizeEditorCanvas();
    drawEditorCanvas();
  });

  editorClose.addEventListener("click", closeEditor);
  editorCancel.addEventListener("click", closeEditor);
  editor.addEventListener("click", e => { if (e.target === editor) closeEditor(); });

  editorSave.addEventListener("click", async () => {
    if (!editorState) return;
    const camId = editorState.camId;
    const classes = Array.from(editorState.classesEnabled);
    // Finalize in-progress polygon if it has 3+ points; otherwise drop it
    if (editorState.currentZone && editorState.currentZone.length >= 3) {
      editorState.zones.push(editorState.currentZone);
      editorState.currentZone = null;
    }
    try {
      editorSave.disabled = true;
      const r1 = await fetch(`/api/cameras/${camId}/classes`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ classes }),
      });
      if (!r1.ok) throw new Error(await r1.text());
      const r2 = await fetch(`/api/cameras/${camId}/zones`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ zones: editorState.zones }),
      });
      if (!r2.ok) throw new Error(await r2.text());
      closeEditor();
      pollCameras();
    } catch (err) {
      alert("Save failed: " + err.message);
    } finally {
      editorSave.disabled = false;
    }
  });

  // ----- Settings modal -----
  const settingsModal = document.getElementById("settings-modal");
  const settingsClose = document.getElementById("settings-close");
  const settingsCancel = document.getElementById("settings-cancel");
  const settingsSave = document.getElementById("settings-save");
  const settingsOpen = document.getElementById("open-settings");
  const settingsPrune = document.getElementById("settings-prune-now");
  const retentionEnabled = document.getElementById("settings-retention-enabled");
  const retentionDays = document.getElementById("settings-retention-days");

  async function openSettings() {
    try {
      const r = await fetch("/api/settings");
      const s = await r.json();
      retentionEnabled.checked = !!s.retention_enabled;
      retentionDays.value = s.retention_days > 0 ? s.retention_days : 14;
      retentionDays.disabled = !s.retention_enabled;
      settingsModal.classList.remove("hidden");
    } catch (e) {
      alert("Failed to load settings: " + e.message);
    }
  }

  function closeSettings() { settingsModal.classList.add("hidden"); }

  retentionEnabled.addEventListener("change", () => {
    retentionDays.disabled = !retentionEnabled.checked;
  });

  settingsSave.addEventListener("click", async () => {
    const body = {
      retention_enabled: retentionEnabled.checked,
      retention_days: parseInt(retentionDays.value || "14", 10),
    };
    try {
      settingsSave.disabled = true;
      const r = await fetch("/api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (!r.ok) throw new Error(await r.text());
      closeSettings();
    } catch (e) {
      alert("Save failed: " + e.message);
    } finally {
      settingsSave.disabled = false;
    }
  });

  settingsPrune.addEventListener("click", async () => {
    if (!confirm("Run a retention sweep right now? Files older than the retention window will be deleted.")) return;
    try {
      await fetch("/api/recordings/prune", { method: "POST" });
      // Refresh recordings view if it's open
      if (activeView === "recordings") setTimeout(loadRecordings, 1500);
    } catch (e) {
      alert("Prune failed: " + e.message);
    }
  });

  settingsOpen.addEventListener("click", openSettings);
  settingsClose.addEventListener("click", closeSettings);
  settingsCancel.addEventListener("click", closeSettings);
  settingsModal.addEventListener("click", e => { if (e.target === settingsModal) closeSettings(); });

  pollCameras();
  setInterval(pollCameras, 2000);
})();
