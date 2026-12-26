(function () {
  let state = {
    catalog: [],
    templates: [],
    workflows: [],
    runs: [],
    vaultSites: [],
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC",
    current: null,
  };

  const HEADERS = {
    "Content-Type": "application/json",
    "X-Brain-Request": "local",
  };

  function el(id) {
    return document.getElementById(id);
  }

  function toast(msg, isError) {
    const node = el("statusToast");
    if (!node) return;
    node.style.color = isError ? "#fca5a5" : "#6ee7b7";
    node.textContent = msg;
  }

  function defaultLocalDatetime(timeHHMM) {
    const now = new Date(Date.now() + 10 * 60 * 1000);
    const yyyy = now.getFullYear();
    const mm = String(now.getMonth() + 1).padStart(2, "0");
    const dd = String(now.getDate()).padStart(2, "0");
    const hhmm = timeHHMM || `${String(now.getHours()).padStart(2, "0")}:${String(now.getMinutes()).padStart(2, "0")}`;
    return `${yyyy}-${mm}-${dd}T${hhmm}`;
  }

  function emptyWorkflow() {
    return {
      id: "",
      name: "New Automated Workflow",
      description: "",
      trigger_type: "schedule",
      schedule_when: defaultLocalDatetime("08:30"),
      repeat: "weekdays",
      interval_minutes: 60,
      timezone: state.timezone,
      enabled: true,
      steps: [
        {
          id: "step_1",
          type: "browser_open",
          name: "Open Browser / URL",
          on_error: "stop",
          config: { url: "https://www.google.com", auto_login_vault: true, prompt_login_if_needed: true, show_window: false },
        },
      ],
    };
  }

  async function apiGet(path) {
    const res = await fetch(path, { headers: { "X-Brain-Request": "local" } });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Request failed");
    return data;
  }

  async function apiPost(path, body) {
    const res = await fetch(path, {
      method: "POST",
      headers: HEADERS,
      body: JSON.stringify(body || {}),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Request failed");
    return data;
  }

  function renderSidebar() {
    const list = el("workflowsList");
    list.innerHTML = "";
    if (!state.workflows.length) {
      list.innerHTML = `<div style="font-size:12px;color:var(--text-muted);margin-bottom:10px;">No saved workflows yet. Pick a 1-click template below or save your pipeline.</div>`;
    } else {
      state.workflows.forEach((wf) => {
        const card = document.createElement("div");
        card.className = "wf-item" + (state.current && state.current.id === wf.id ? " active" : "");
        const mode = wf.trigger_type === "schedule" ? `⏰ ${wf.repeat}` : "⚡ Manual";
        const status = wf.enabled ? "Active" : "Paused";
        card.innerHTML = `
          <div class="wf-item-title">${escapeHtml(wf.name)}</div>
          <div class="wf-item-meta">
            <span>${escapeHtml(mode)} · ${wf.steps.length} step(s)</span>
            <span>${escapeHtml(status)}</span>
          </div>
        `;
        card.addEventListener("click", () => selectWorkflow(wf));
        list.appendChild(card);
      });
    }

    const tplBox = el("templatesList");
    tplBox.innerHTML = "";
    state.templates.forEach((tpl) => {
      const card = document.createElement("div");
      card.className = "tpl-card";
      card.innerHTML = `
        <div class="tpl-title">✦ ${escapeHtml(tpl.name)}</div>
        <div class="tpl-desc">${escapeHtml(tpl.description)}</div>
      `;
      card.addEventListener("click", () => loadTemplate(tpl));
      tplBox.appendChild(card);
    });

    const vBox = el("vaultSitesBox");
    if (!state.vaultSites.length) {
      vBox.textContent = "No browser logins saved in Vault yet. Log into any site in In-App Chromium to store encrypted credentials.";
    } else {
      vBox.innerHTML = state.vaultSites
        .map((s) => `<div style="margin-bottom:5px;">🔐 <strong>${escapeHtml(s.domain || s.title)}</strong> (${escapeHtml(s.username || "saved")})</div>`)
        .join("");
    }
  }

  function renderPalette() {
    const box = el("stepPalette");
    box.innerHTML = "";
    state.catalog.forEach((spec) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn btn-sm";
      btn.textContent = "+ " + spec.label;
      btn.title = spec.description || "";
      btn.addEventListener("click", () => addStep(spec.type));
      box.appendChild(btn);
    });
  }

  function syncScheduleVisibility() {
    const isSched = el("wfTrigger").value === "schedule";
    el("scheduleFieldsRow").style.display = isSched ? "grid" : "none";
    el("intervalFieldBox").style.display = el("wfRepeat").value === "interval" ? "block" : "none";
  }

  function selectWorkflow(wf) {
    state.current = JSON.parse(JSON.stringify(wf));
    populateForm();
    renderSidebar();
  }

  function loadTemplate(tpl) {
    state.current = {
      id: "",
      name: tpl.name,
      description: tpl.description,
      trigger_type: tpl.trigger_type || "schedule",
      schedule_when: defaultLocalDatetime(tpl.default_time || "08:30"),
      repeat: tpl.repeat || "weekdays",
      interval_minutes: 60,
      timezone: state.timezone,
      enabled: true,
      steps: JSON.parse(JSON.stringify(tpl.steps || [])).map((s, idx) => ({
        id: `step_${idx + 1}`,
        type: s.type,
        name: s.name || s.type,
        on_error: s.on_error || "stop",
        config: s.config || {},
      })),
    };
    populateForm();
    renderSidebar();
    toast(`Loaded template '${tpl.name}'. Customize URLs/topics and click Save Workflow.`);
  }

  function populateForm() {
    const wf = state.current || emptyWorkflow();
    el("wfName").value = wf.name || "";
    el("wfDesc").value = wf.description || "";
    el("wfTrigger").value = wf.trigger_type || "manual";
    el("wfEnabled").value = wf.enabled !== false ? "true" : "false";
    el("wfWhen").value = (wf.schedule_when || defaultLocalDatetime("08:30")).slice(0, 16);
    el("wfRepeat").value = wf.repeat || "weekdays";
    el("wfInterval").value = wf.interval_minutes || 60;
    el("wfTimezone").value = wf.timezone || state.timezone;
    el("deleteWorkflowBtn").style.display = wf.id ? "inline-block" : "none";
    syncScheduleVisibility();
    renderSteps();
  }

  function addStep(stepType) {
    const spec = state.catalog.find((s) => s.type === stepType);
    if (!spec) return;
    const cfg = {};
    (spec.fields || []).forEach((f) => {
      if (f.default !== undefined) cfg[f.name] = f.default;
      else cfg[f.name] = f.type === "boolean" ? false : "";
    });
    state.current.steps.push({
      id: `step_${state.current.steps.length + 1}`,
      type: spec.type,
      name: spec.label,
      on_error: "stop",
      config: cfg,
    });
    renderSteps();
  }

  function renderSteps() {
    const box = el("stepsContainer");
    box.innerHTML = "";
    const steps = (state.current && state.current.steps) || [];
    steps.forEach((step, idx) => {
      const spec = state.catalog.find((s) => s.type === step.type) || { label: step.type, fields: [] };
      const card = document.createElement("div");
      card.className = "step-card";

      const hdr = document.createElement("div");
      hdr.className = "step-header";
      hdr.innerHTML = `
        <div style="display:flex;align-items:center;gap:8px;flex:1;">
          <span class="step-badge">Step ${idx + 1} · ${escapeHtml(spec.category || step.type)}</span>
          <input type="text" class="step-name-input" value="${escapeAttr(step.name || spec.label)}"
                 style="background:var(--bg-input);border:1px solid var(--border-subtle);border-radius:6px;padding:5px 9px;color:var(--text-main);font-size:12.5px;font-weight:600;flex:1;" />
        </div>
        <div style="display:flex;align-items:center;gap:5px;">
          <select class="step-onerror" style="background:var(--bg-input);border:1px solid var(--border-subtle);border-radius:6px;padding:4px 7px;color:var(--text-muted);font-size:11px;">
            <option value="stop" ${step.on_error !== "continue" ? "selected" : ""}>On Error: Stop</option>
            <option value="continue" ${step.on_error === "continue" ? "selected" : ""}>On Error: Continue</option>
          </select>
          <button type="button" class="btn btn-sm move-up" ${idx === 0 ? "disabled" : ""}>↑</button>
          <button type="button" class="btn btn-sm move-down" ${idx === steps.length - 1 ? "disabled" : ""}>↓</button>
          <button type="button" class="btn btn-sm btn-danger remove-step">✕</button>
        </div>
      `;
      hdr.querySelector(".step-name-input").addEventListener("input", (e) => {
        step.name = e.target.value;
      });
      hdr.querySelector(".step-onerror").addEventListener("change", (e) => {
        step.on_error = e.target.value;
      });
      hdr.querySelector(".move-up").addEventListener("click", () => {
        if (idx > 0) {
          const tmp = steps[idx - 1];
          steps[idx - 1] = steps[idx];
          steps[idx] = tmp;
          renderSteps();
        }
      });
      hdr.querySelector(".move-down").addEventListener("click", () => {
        if (idx < steps.length - 1) {
          const tmp = steps[idx + 1];
          steps[idx + 1] = steps[idx];
          steps[idx] = tmp;
          renderSteps();
        }
      });
      hdr.querySelector(".remove-step").addEventListener("click", () => {
        if (steps.length <= 1) {
          toast("A workflow requires at least 1 step.", true);
          return;
        }
        steps.splice(idx, 1);
        renderSteps();
      });
      card.appendChild(hdr);

      const fieldsGrid = document.createElement("div");
      fieldsGrid.className = "form-grid";
      step.config = step.config || {};

      (spec.fields || []).forEach((f) => {
        const wrap = document.createElement("div");
        wrap.className = "field";
        if (f.type === "textarea") wrap.style.gridColumn = "1 / -1";

        if (f.type === "boolean") {
          const checked = step.config[f.name] !== undefined ? Boolean(step.config[f.name]) : Boolean(f.default);
          step.config[f.name] = checked;
          wrap.innerHTML = `
            <label style="display:flex;align-items:center;gap:7px;margin-top:18px;color:var(--text-main);">
              <input type="checkbox" ${checked ? "checked" : ""} />
              <span>${escapeHtml(f.label)}</span>
            </label>
          `;
          wrap.querySelector("input").addEventListener("change", (e) => {
            step.config[f.name] = e.target.checked;
          });
        } else if (f.type === "select") {
          const curVal = step.config[f.name] || f.default || f.options[0];
          step.config[f.name] = curVal;
          wrap.innerHTML = `
            <label>${escapeHtml(f.label)}</label>
            <select>${f.options.map((o) => `<option value="${escapeAttr(o)}" ${o === curVal ? "selected" : ""}>${escapeHtml(o)}</option>`).join("")}</select>
          `;
          wrap.querySelector("select").addEventListener("change", (e) => {
            step.config[f.name] = e.target.value;
          });
        } else if (f.type === "textarea") {
          const val = step.config[f.name] !== undefined ? step.config[f.name] : (f.default || "");
          wrap.innerHTML = `<label>${escapeHtml(f.label)}</label><textarea placeholder="${escapeAttr(f.placeholder || "")}">${escapeHtml(val)}</textarea>`;
          wrap.querySelector("textarea").addEventListener("input", (e) => {
            step.config[f.name] = e.target.value;
          });
        } else {
          const val = step.config[f.name] !== undefined ? step.config[f.name] : (f.default !== undefined ? f.default : "");
          const inputType = f.type === "number" ? "number" : "text";
          wrap.innerHTML = `<label>${escapeHtml(f.label)}</label><input type="${inputType}" value="${escapeAttr(String(val))}" placeholder="${escapeAttr(f.placeholder || "")}" />`;
          wrap.querySelector("input").addEventListener("input", (e) => {
            step.config[f.name] = f.type === "number" ? Number(e.target.value || 1) : e.target.value;
          });
        }
        fieldsGrid.appendChild(wrap);
      });

      card.appendChild(fieldsGrid);
      box.appendChild(card);
    });
  }

  function renderRuns() {
    const box = el("runsContainer");
    box.innerHTML = "";
    if (!state.runs.length) {
      box.innerHTML = `<div style="font-size:12px;color:var(--text-muted);">No runs recorded yet. Click <strong>▶ Run Workflow Now</strong> to test any workflow and inspect per-step outputs.</div>`;
      return;
    }
    state.runs.forEach((run) => {
      const card = document.createElement("div");
      card.className = "run-card";
      const pillClass =
        run.status === "completed" ? "status-completed" : run.status === "failed" ? "status-failed" : "status-running";
      const ts = run.started_at ? new Date(run.started_at * 1000).toLocaleString() : "";
      const stepsHtml = (run.step_results || [])
        .map((sr) => {
          const outText = sr.output ? (sr.output.text || sr.output.url || JSON.stringify(sr.output)) : (sr.error || "");
          return `<div style="margin-top:6px;padding-top:6px;border-top:1px solid var(--border-subtle);">
            <div><strong>#${sr.index} ${escapeHtml(sr.name)}</strong> · <span>${escapeHtml(sr.status)}</span> (${sr.duration_ms || 0} ms)</div>
            ${outText ? `<div class="output-pre">${escapeHtml(String(outText).slice(0, 900))}</div>` : ""}
          </div>`;
        })
        .join("");
      card.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:5px;">
          <strong>${escapeHtml(run.workflow_name)}</strong>
          <span class="status-pill ${pillClass}">${escapeHtml(run.status)}</span>
        </div>
        <div style="color:var(--text-muted);font-size:11px;margin-bottom:4px;">${escapeHtml(ts)} · Trigger: ${escapeHtml(run.trigger_source)}</div>
        <div>${escapeHtml(run.summary || run.error || "")}</div>
        ${stepsHtml}
      `;
      box.appendChild(card);
    });
  }

  function collectFormPayload() {
    return {
      workflow_id: (state.current && state.current.id) || "",
      name: el("wfName").value.trim(),
      description: el("wfDesc").value.trim(),
      trigger_type: el("wfTrigger").value,
      enabled: el("wfEnabled").value === "true",
      schedule_when: el("wfWhen").value,
      repeat: el("wfRepeat").value,
      interval_minutes: Number(el("wfInterval").value || 60),
      timezone: el("wfTimezone").value.trim() || state.timezone,
      steps: (state.current && state.current.steps) || [],
    };
  }

  async function saveCurrentWorkflow() {
    try {
      const payload = collectFormPayload();
      const res = await apiPost("/api/workflows", payload);
      state.current = res.workflow;
      toast(`Saved workflow '${res.workflow.name}'.`);
      await refreshAll(res.workflow.id);
      return res.workflow;
    } catch (err) {
      toast(err.message, true);
      throw err;
    }
  }

  async function runCurrentWorkflow() {
    try {
      const saved = await saveCurrentWorkflow();
      toast(`Executing '${saved.name}' in In-App Chromium…`);
      const res = await apiPost("/api/workflows/run", { workflow_id: saved.id });
      toast(res.run.summary || `Completed: ${res.run.status}`, res.run.status === "failed");
      await refreshAll(saved.id);
    } catch (err) {
      toast(err.message, true);
    }
  }

  async function deleteCurrentWorkflow() {
    if (!state.current || !state.current.id) return;
    try {
      await apiPost("/api/workflows/delete", { workflow_id: state.current.id });
      state.current = emptyWorkflow();
      toast("Deleted workflow.");
      await refreshAll();
    } catch (err) {
      toast(err.message, true);
    }
  }

  async function refreshAll(preferredId) {
    const [wfData, browserData] = await Promise.all([
      apiGet("/api/workflows"),
      apiGet("/api/browser"),
    ]);
    state.catalog = wfData.catalog || [];
    state.templates = wfData.templates || [];
    state.workflows = wfData.workflows || [];
    state.runs = wfData.runs || [];
    state.vaultSites = browserData.saved_vault_sites || [];
    if (browserData.chromium_version) {
      el("chromiumBadge").textContent =
        `In-App Open-Source Chromium ${browserData.chromium_version} · Vault Auto-Login (${state.vaultSites.length} site(s))`;
    }
    renderPalette();
    if (preferredId) {
      const found = state.workflows.find((w) => w.id === preferredId);
      if (found) state.current = JSON.parse(JSON.stringify(found));
    } else if (!state.current) {
      state.current = state.workflows.length ? JSON.parse(JSON.stringify(state.workflows[0])) : emptyWorkflow();
    }
    populateForm();
    renderSidebar();
    renderRuns();
  }

  function escapeHtml(s) {
    return String(s || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function escapeAttr(s) {
    return escapeHtml(s).replace(/'/g, "&#39;");
  }

  document.addEventListener("DOMContentLoaded", () => {
    el("wfTrigger").addEventListener("change", syncScheduleVisibility);
    el("wfRepeat").addEventListener("change", syncScheduleVisibility);
    el("newWorkflowBtn").addEventListener("click", () => {
      state.current = emptyWorkflow();
      populateForm();
      renderSidebar();
    });
    el("saveWorkflowBtn").addEventListener("click", () => saveCurrentWorkflow());
    el("runNowBtn").addEventListener("click", () => runCurrentWorkflow());
    el("deleteWorkflowBtn").addEventListener("click", () => deleteCurrentWorkflow());
    el("openBrowserBtn").addEventListener("click", async () => {
      try {
        await apiPost("/api/browser/open", { url: "https://www.google.com", show_window: true });
        toast("Opened In-App Chromium window.");
      } catch (err) {
        toast(err.message, true);
      }
    });
    refreshAll().catch((err) => toast(err.message, true));
  });
})();
