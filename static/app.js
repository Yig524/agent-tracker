(() => {
  "use strict";

  const state = {
    data: null,
    agentMap: {},
    search: "",
    agentFilter: "all",
    onlyMissing: false,
    sortBy: "recent",
    selectedProjectKey: null,
    drawerAgentFilter: "all",
    miscExpanded: false,
    pollTimer: null,
  };

  // --- DOM helpers ---
  const $ = (id) => document.getElementById(id);

  function escHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function agentMeta(name) {
    return (
      state.agentMap[name] || {
        name,
        display_name: name,
        color: "#64748b",
      }
    );
  }

  // --- Time formatting ---
  function pad2(n) {
    return n < 10 ? "0" + n : String(n);
  }

  function formatFullTime(ms) {
    if (!ms || ms <= 0) return "未知时间";
    const d = new Date(ms);
    return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(
      d.getHours()
    )}:${pad2(d.getMinutes())}`;
  }

  function formatClock(ms) {
    if (!ms || ms <= 0) return "—";
    const d = new Date(ms);
    return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
  }

  function formatRelative(ms) {
    if (!ms || ms <= 0) return "未知";
    const diffSec = Math.floor((Date.now() - ms) / 1000);
    if (diffSec < 60) return "刚刚";
    const diffMin = Math.floor(diffSec / 60);
    if (diffMin < 60) return `${diffMin} 分钟前`;
    const diffHr = Math.floor(diffMin / 60);
    if (diffHr < 24) return `${diffHr} 小时前`;
    const diffDay = Math.floor(diffHr / 24);
    if (diffDay === 1) return `昨天 ${formatClock(ms)}`;
    if (diffDay < 7) return `${diffDay} 天前`;
    const d = new Date(ms);
    const now = new Date();
    if (d.getFullYear() === now.getFullYear()) {
      return `${d.getMonth() + 1}月${d.getDate()}日`;
    }
    return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
  }

  function formatDuration(startMs, endMs) {
    if (!startMs || !endMs || endMs <= startMs) return "";
    const mins = Math.round((endMs - startMs) / 60000);
    if (mins < 1) return "<1 分钟";
    if (mins < 60) return `${mins} 分钟`;
    const hrs = Math.floor(mins / 60);
    const rem = mins % 60;
    if (hrs < 24) return rem ? `${hrs} 小时 ${rem} 分` : `${hrs} 小时`;
    const days = Math.floor(hrs / 24);
    const remH = hrs % 24;
    return remH ? `${days} 天 ${remH} 小时` : `${days} 天`;
  }

  function formatDayHeading(ms) {
    if (!ms || ms <= 0) return "未知日期";
    const d = new Date(ms);
    const key = `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
    const now = new Date();
    const today = `${now.getFullYear()}-${pad2(now.getMonth() + 1)}-${pad2(now.getDate())}`;
    const yestDate = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
    const yest = `${yestDate.getFullYear()}-${pad2(yestDate.getMonth() + 1)}-${pad2(
      yestDate.getDate()
    )}`;
    const weekdays = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];
    const wd = weekdays[d.getDay()];
    if (key === today) return `${key} · 今天 (${wd})`;
    if (key === yest) return `${key} · 昨天 (${wd})`;
    return `${key} · ${wd}`;
  }

  // --- API calls ---
  async function apiJson(url, options = {}) {
    const resp = await fetch(url, {
      headers: { "Content-Type": "application/json" },
      ...options,
    });
    if (!resp.ok) {
      throw new Error(`HTTP ${resp.status}`);
    }
    return await resp.json();
  }

  async function loadDashboard() {
    const data = await apiJson("/api/dashboard");
    applyData(data);
    if (data.scanning) {
      schedulePollWhileScanning();
    }
  }

  function schedulePollWhileScanning() {
    if (state.pollTimer) return;
    state.pollTimer = setInterval(async () => {
      try {
        const data = await apiJson("/api/dashboard");
        applyData(data);
        if (!data.scanning) {
          clearInterval(state.pollTimer);
          state.pollTimer = null;
        }
      } catch (_) {
        // ignore transient errors
      }
    }, 800);
  }

  async function triggerScan(force = false) {
    setScanningUI(true);
    try {
      const data = await apiJson("/api/scan", {
        method: "POST",
        body: JSON.stringify({ force }),
      });
      applyData(data);
    } catch (err) {
      $("scanStatusText").textContent = `扫描失败: ${err.message}`;
    } finally {
      setScanningUI(false);
    }
  }

  async function addIgnored(pathStr) {
    if (!pathStr || !pathStr.trim()) return;
    const data = await apiJson("/api/ignored", {
      method: "POST",
      body: JSON.stringify({ path: pathStr.trim() }),
    });
    applyData(data);
  }

  async function removeIgnored(key) {
    const data = await apiJson(`/api/ignored?key=${encodeURIComponent(key)}`, {
      method: "DELETE",
    });
    applyData(data);
  }

  function setScanningUI(scanning) {
    const btn = $("btnRefresh");
    const btnForce = $("btnForceScan");
    const spinner = $("refreshSpinner");
    btn.disabled = scanning;
    btnForce.disabled = scanning;
    spinner.classList.toggle("spinning", scanning);
    if (scanning) {
      $("scanStatusText").textContent = "正在增量扫描各 Agent 数据…";
    }
  }

  function applyData(data) {
    state.data = data;
    state.agentMap = {};
    for (const a of data.agents || []) {
      state.agentMap[a.name] = a;
    }

    setScanningUI(Boolean(data.scanning));
    if (!data.scanning) {
      const latestScan = (data.scan_states || []).reduce(
        (max, s) => Math.max(max, s.last_scan_at || 0),
        0
      );
      $("scanStatusText").textContent = latestScan
        ? `上次扫描：${formatFullTime(latestScan)}`
        : "尚未扫描";
    }

    renderHealthBar();
    renderKPIs();
    renderAgentShareChart();
    renderWeeklyChart();
    renderFilterBar();
    renderProjectList();
    renderMiscSection();
    renderIgnoreModalList();
    if (state.selectedProjectKey) {
      renderDrawer();
    }
  }

  // --- Rendering ---
  function renderHealthBar() {
    const bar = $("agentHealthBar");
    const byName = {};
    for (const s of state.data.scan_states || []) {
      byName[s.agent] = s;
    }
    bar.innerHTML = (state.data.agents || [])
      .map((a) => {
        const st = byName[a.name];
        const status = st ? st.last_status : "never";
        const cnt = st ? st.session_count : 0;
        const cls =
          status === "error"
            ? "is-error"
            : status === "missing" || status === "never"
            ? "is-missing"
            : "";
        const tip = st
          ? `${a.display_name}: ${cnt} 条会话 (${status}${st.last_error ? " - " + st.last_error : ""})`
          : `${a.display_name}: 未扫描`;
        return `<span class="health-dot ${cls}" style="background:${a.color}" title="${escHtml(tip)}"></span>`;
      })
      .join("");
    $("ignoredCount").textContent = String((state.data.ignored_paths || []).length);
  }

  function renderKPIs() {
    const stats = state.data.stats;
    const projects = state.data.projects || [];
    const latestProj = projects[0];
    const latestAgent = latestProj ? agentMeta(latestProj.last_agent) : null;

    // 7-day active count across all sessions
    const cutoff = Date.now() - 7 * 86400 * 1000;
    let recent7d = 0;
    for (const p of projects) {
      for (const s of p.sessions) {
        if ((s.last_active_at || 0) >= cutoff) recent7d++;
      }
    }
    for (const s of state.data.misc.sessions || []) {
      if ((s.last_active_at || 0) >= cutoff) recent7d++;
    }

    const missingSub =
      stats.missing_projects > 0
        ? `其中 ${stats.missing_projects} 个文件夹已不存在`
        : "全部项目目录均存在";

    $("kpiGrid").innerHTML = `
      <div class="kpi-card">
        <div class="kpi-label">追踪项目</div>
        <div class="kpi-value">${stats.total_projects}</div>
        <div class="kpi-sub">${escHtml(missingSub)}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">会话总数</div>
        <div class="kpi-value">${stats.total_sessions}</div>
        <div class="kpi-sub">项目内 ${stats.project_sessions} · 杂项 ${stats.misc_sessions}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">最近活跃</div>
        <div class="kpi-value" style="font-size:18px;min-height:36px">
          ${
            latestAgent
              ? `<span class="agent-badge" style="background:${latestAgent.color}">${escHtml(
                  latestAgent.display_name
                )}</span>`
              : "—"
          }
        </div>
        <div class="kpi-sub">${
          latestProj
            ? `${escHtml(latestProj.name)} · ${formatRelative(latestProj.last_active_at)}`
            : "暂无记录"
        }</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">近 7 天活跃会话</div>
        <div class="kpi-value">${recent7d}</div>
        <div class="kpi-sub">跨 ${(state.data.agents || []).length} 个 Agent 客户端</div>
      </div>
    `;
  }

  function renderAgentShareChart() {
    const wrap = $("agentShareChart");
    const totals = state.data.stats.agent_totals || {};
    const agents = state.data.agents || [];
    const items = agents
      .map((a) => ({ ...a, count: totals[a.name] || 0 }))
      .sort((a, b) => b.count - a.count);

    const grand = items.reduce((sum, x) => sum + x.count, 0);
    if (grand === 0) {
      wrap.innerHTML = `<div class="muted small">暂无会话数据</div>`;
      return;
    }

    const r = 52;
    const cx = 74;
    const cy = 74;
    const circ = 2 * Math.PI * r;
    let offset = 0;
    const arcs = items
      .filter((x) => x.count > 0)
      .map((x) => {
        const len = (x.count / grand) * circ;
        const seg = `<circle
          cx="${cx}" cy="${cy}" r="${r}"
          fill="none"
          stroke="${x.color}"
          stroke-width="20"
          stroke-dasharray="${len.toFixed(2)} ${(circ - len).toFixed(2)}"
          stroke-dashoffset="${(-offset).toFixed(2)}"
          transform="rotate(-90 ${cx} ${cy})"
          data-agent="${escHtml(x.name)}"
          style="cursor:pointer"
        ><title>${escHtml(x.display_name)}: ${x.count} 条 (${((x.count / grand) * 100).toFixed(
          1
        )}%)</title></circle>`;
        offset += len;
        return seg;
      })
      .join("");

    const legend = items
      .map((x) => {
        const pct = ((x.count / grand) * 100).toFixed(1);
        const active = state.agentFilter === x.name ? "is-active" : "";
        return `
          <div class="legend-item ${active}" data-agent-toggle="${escHtml(x.name)}">
            <div class="legend-left">
              <span class="dot" style="background:${x.color}"></span>
              <span class="legend-name">${escHtml(x.display_name)}</span>
            </div>
            <span class="legend-val"><strong>${x.count}</strong> · ${pct}%</span>
          </div>
        `;
      })
      .join("");

    wrap.innerHTML = `
      <svg class="donut-svg" viewBox="0 0 148 148" width="148" height="148">
        <circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="#f1f5f9" stroke-width="20"></circle>
        ${arcs}
        <text x="${cx}" y="${cy - 3}" text-anchor="middle" font-size="20" font-weight="700" fill="#0f172a">${grand}</text>
        <text x="${cx}" y="${cy + 15}" text-anchor="middle" font-size="11" fill="#64748b">总会话</text>
      </svg>
      <div class="donut-legend">${legend}</div>
    `;

    wrap.querySelectorAll("[data-agent-toggle], circle[data-agent]").forEach((el) => {
      el.addEventListener("click", () => {
        const ag = el.getAttribute("data-agent-toggle") || el.getAttribute("data-agent");
        state.agentFilter = state.agentFilter === ag ? "all" : ag;
        renderAgentShareChart();
        renderFilterBar();
        renderProjectList();
      });
    });
  }

  function renderWeeklyChart() {
    const wrap = $("weeklyChart");
    const weekly = state.data.stats.weekly || [];
    const agents = state.data.agents || [];
    if (!weekly.length) {
      wrap.innerHTML = `<div class="muted small">暂无周度数据</div>`;
      return;
    }

    const W = 540;
    const H = 162;
    const padL = 28;
    const padR = 10;
    const padT = 12;
    const padB = 26;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const maxVal = Math.max(4, ...weekly.map((w) => w.total));
    const step = Math.ceil(maxVal / 4);
    const yMax = step * 4;

    // Horizontal grid lines
    let gridSvg = "";
    for (let i = 0; i <= 4; i++) {
      const val = step * i;
      const y = padT + plotH - (val / yMax) * plotH;
      gridSvg += `
        <line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}"
              stroke="#e2e8f0" stroke-dasharray="${i === 0 ? "" : "3 3"}" />
        <text x="${padL - 6}" y="${(y + 3.5).toFixed(1)}" text-anchor="end" font-size="10" fill="#94a3b8">${val}</text>
      `;
    }

    const slotW = plotW / weekly.length;
    const barW = Math.min(26, slotW * 0.56);

    const barsSvg = weekly
      .map((w, idx) => {
        const xCenter = padL + idx * slotW + slotW / 2;
        const xBar = xCenter - barW / 2;
        let curY = padT + plotH;
        let segs = "";

        for (const a of agents) {
          const cnt = (w.by_agent && w.by_agent[a.name]) || 0;
          if (cnt <= 0) continue;
          const h = (cnt / yMax) * plotH;
          curY -= h;
          segs += `<rect x="${xBar.toFixed(1)}" y="${curY.toFixed(1)}" width="${barW.toFixed(
            1
          )}" height="${Math.max(1.5, h).toFixed(1)}" rx="2" fill="${a.color}" />`;
        }

        const showLabel = idx % 2 === 0 || idx === weekly.length - 1;
        return `
          <g class="week-bar-group" data-week-idx="${idx}">
            <rect class="week-hover-bg" x="${(padL + idx * slotW).toFixed(
              1
            )}" y="${padT}" width="${slotW.toFixed(1)}" height="${plotH}" fill="transparent" rx="4" />
            ${segs}
            ${
              showLabel
                ? `<text x="${xCenter.toFixed(1)}" y="${H - 8}" text-anchor="middle" font-size="10" fill="#64748b">${escHtml(
                    w.label
                  )}</text>`
                : ""
            }
          </g>
        `;
      })
      .join("");

    wrap.innerHTML = `<svg class="weekly-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">${gridSvg}${barsSvg}</svg>`;

    const tooltip = $("chartTooltip");
    wrap.querySelectorAll(".week-bar-group").forEach((g) => {
      g.addEventListener("mouseenter", (e) => {
        const w = weekly[Number(g.getAttribute("data-week-idx"))];
        const lines = [`<strong>${escHtml(w.week_start)} 起一周</strong>`, `共 ${w.total} 条会话`];
        for (const a of agents) {
          const cnt = (w.by_agent && w.by_agent[a.name]) || 0;
          if (cnt > 0) {
            lines.push(
              `<span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:${a.color};margin-right:6px"></span>${escHtml(
                a.display_name
              )}: ${cnt}`
            );
          }
        }
        tooltip.innerHTML = lines.join("<br/>");
        tooltip.hidden = false;
        positionTooltip(e);
      });
      g.addEventListener("mousemove", positionTooltip);
      g.addEventListener("mouseleave", () => {
        tooltip.hidden = true;
      });
    });
  }

  function positionTooltip(e) {
    const tt = $("chartTooltip");
    const pad = 14;
    let x = e.clientX + pad;
    let y = e.clientY + pad;
    const rect = tt.getBoundingClientRect();
    if (x + rect.width > window.innerWidth - 10) {
      x = e.clientX - rect.width - pad;
    }
    if (y + rect.height > window.innerHeight - 10) {
      y = e.clientY - rect.height - pad;
    }
    tt.style.left = `${x}px`;
    tt.style.top = `${y}px`;
  }

  function renderFilterBar() {
    const agents = state.data.agents || [];
    const projects = state.data.projects || [];
    const totals = {};
    for (const p of projects) {
      for (const a of p.agent_list) {
        totals[a.agent] = (totals[a.agent] || 0) + 1;
      }
    }

    const pills = [
      `<button class="filter-pill ${state.agentFilter === "all" ? "active" : ""}" data-filter="all" type="button">全部 (${projects.length})</button>`,
      ...agents.map((a) => {
        const active = state.agentFilter === a.name ? "active" : "";
        return `
          <button class="filter-pill ${active}" data-filter="${escHtml(a.name)}" type="button">
            <span class="dot" style="background:${a.color}"></span>
            ${escHtml(a.display_name)} (${totals[a.name] || 0})
          </button>
        `;
      }),
    ];

    const container = $("agentFilterPills");
    container.innerHTML = pills.join("");
    container.querySelectorAll(".filter-pill").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.agentFilter = btn.getAttribute("data-filter");
        renderAgentShareChart();
        renderFilterBar();
        renderProjectList();
      });
    });

    const hasMissing = (state.data.stats.missing_projects || 0) > 0;
    $("missingFilterWrap").style.display = hasMissing ? "inline-flex" : "none";
  }

  function getFilteredProjects() {
    const q = state.search.trim().toLowerCase();
    const list = (state.data.projects || []).filter((p) => {
      if (state.onlyMissing && p.exists) return false;
      if (state.agentFilter !== "all") {
        const hasAgent = p.agent_list.some((a) => a.agent === state.agentFilter);
        if (!hasAgent) return false;
      }
      if (q) {
        const matchProj =
          p.name.toLowerCase().includes(q) || p.path.toLowerCase().includes(q);
        const matchSess =
          !matchProj &&
          p.sessions.some((s) => (s.title || "").toLowerCase().includes(q));
        if (!matchProj && !matchSess) return false;
      }
      return true;
    });

    const sorted = [...list];
    if (state.sortBy === "sessions") {
      sorted.sort((a, b) => b.session_count - a.session_count || b.last_active_at - a.last_active_at);
    } else if (state.sortBy === "name") {
      sorted.sort((a, b) => a.name.localeCompare(b.name, "zh-CN"));
    } else {
      sorted.sort((a, b) => b.last_active_at - a.last_active_at);
    }
    return sorted;
  }

  function renderProjectList() {
    const list = getFilteredProjects();
    const total = (state.data.projects || []).length;
    $("projectCountLabel").textContent =
      list.length === total ? `(${total})` : `(${list.length} / ${total})`;

    const container = $("projectList");
    if (!list.length) {
      container.innerHTML = `<div class="empty-state">没有匹配的项目。尝试清空搜索词或切换 Agent 筛选。</div>`;
      return;
    }

    container.innerHTML = list
      .map((p) => {
        const lastMeta = agentMeta(p.last_agent);
        const missingBadge = p.exists
          ? ""
          : `<span class="badge-warn" title="磁盘上找不到该目录，可能已被移动或删除">文件夹不存在</span>`;

        const chips = p.agent_list
          .map((a) => {
            const m = agentMeta(a.agent);
            return `
              <span class="agent-chip" title="最后活动：${escHtml(formatFullTime(a.last_active_at))}">
                <span class="dot" style="background:${m.color}"></span>
                <strong>${escHtml(m.display_name)}</strong>
                <span class="chip-sep">·</span>
                <span>${escHtml(formatRelative(a.last_active_at))}</span>
                <span class="chip-sep">·</span>
                <span>${a.session_count} 次</span>
              </span>
            `;
          })
          .join("");

        const trail = p.agent_trail || [];
        let trailHtml = "";
        if (trail.length >= 2) {
          const shown = trail.slice(-6);
          const dots = shown
            .map((ag) => {
              const m = agentMeta(ag);
              return `<span class="dot" style="background:${m.color}" title="${escHtml(
                m.display_name
              )}"></span>`;
            })
            .join(`<span class="trail-arrow">→</span>`);
          const fullTitle = trail.map((ag) => agentMeta(ag).display_name).join(" → ");
          trailHtml = `<span class="trail-inline" title="Agent 切换轨迹（旧→新）：${escHtml(
            fullTitle
          )}">${trail.length > 6 ? '<span class="trail-arrow">…</span>' : ""}${dots}</span>`;
        }

        return `
          <article class="project-card ${p.exists ? "" : "is-missing"}" data-project-key="${escHtml(
          p.key
        )}">
            <div class="project-top">
              <div class="project-info">
                <div class="project-name-row">
                  <span class="project-name">${escHtml(p.name)}</span>
                  ${missingBadge}
                  ${trailHtml}
                </div>
                <div class="project-path mono">${escHtml(p.path)}</div>
              </div>

              <div class="last-used-box" title="最后活动时间：${escHtml(
                formatFullTime(p.last_active_at)
              )}">
                <span class="last-used-label">最后使用</span>
                <span class="agent-badge" style="background:${lastMeta.color}">
                  ${escHtml(lastMeta.display_name)}
                </span>
                <span class="last-used-time">${escHtml(formatRelative(p.last_active_at))}</span>
              </div>
            </div>

            <div class="project-bottom">
              <div class="agent-chips">${chips}</div>
              <div class="project-actions">
                <span class="muted small">共 ${p.session_count} 次会话</span>
                <button class="mini-link-btn" data-ignore-path="${escHtml(
                  p.path
                )}" type="button" title="将此项目目录加入忽略列表">忽略</button>
              </div>
            </div>
          </article>
        `;
      })
      .join("");

    container.querySelectorAll(".project-card").forEach((card) => {
      card.addEventListener("click", (e) => {
        const ignBtn = e.target.closest("[data-ignore-path]");
        if (ignBtn) {
          e.stopPropagation();
          const pathStr = ignBtn.getAttribute("data-ignore-path");
          if (confirm(`确定将 "${pathStr}" 加入忽略列表？\n（会话会移入底部的“无项目 / 杂项”，可随时恢复）`)) {
            addIgnored(pathStr);
          }
          return;
        }
        openDrawer(card.getAttribute("data-project-key"));
      });
    });
  }

  function renderMiscSection() {
    const misc = state.data.misc || { session_count: 0, sessions: [] };
    $("miscCountBadge").textContent = `${misc.session_count} 条会话`;
    const body = $("miscBody");
    body.hidden = !state.miscExpanded;
    $("miscChevron").classList.toggle("open", state.miscExpanded);
    $("miscToggleHint").textContent = state.miscExpanded ? "收起" : "展开";

    if (!state.miscExpanded) return;

    if (!misc.sessions.length) {
      body.innerHTML = `<div class="muted small">暂无杂项会话。</div>`;
      return;
    }

    body.innerHTML = misc.sessions
      .map((s) => {
        const m = agentMeta(s.agent);
        const msgText = s.message_count != null ? `${s.message_count} 条消息` : "消息数未知";
        const delBadge = s.source_deleted
          ? `<span class="badge-deleted">源已清理</span>`
          : "";
        return `
          <div class="misc-row">
            <div class="misc-row-main">
              <div class="misc-row-top">
                <span class="agent-badge" style="background:${m.color}">${escHtml(m.display_name)}</span>
                <span class="pill-muted">${escHtml(s.misc_reason || "无工作区")}</span>
                ${delBadge}
                ${
                  s.norm_path
                    ? `<span class="mono small muted">${escHtml(s.norm_path)}</span>`
                    : ""
                }
              </div>
              <div class="misc-row-title">${escHtml(s.title || "(未命名会话)")}</div>
            </div>
            <div class="misc-row-meta">
              <span title="开始：${escHtml(formatFullTime(s.started_at))}">最后：${escHtml(
          formatFullTime(s.last_active_at)
        )}</span>
              <span>${escHtml(msgText)}</span>
            </div>
          </div>
        `;
      })
      .join("");
  }

  // --- Drawer (Project Session Timeline) ---
  function openDrawer(projectKey) {
    state.selectedProjectKey = projectKey;
    state.drawerAgentFilter = "all";
    $("drawerBackdrop").hidden = false;
    $("detailDrawer").classList.add("open");
    $("detailDrawer").setAttribute("aria-hidden", "false");
    renderDrawer();
  }

  function closeDrawer() {
    state.selectedProjectKey = null;
    $("drawerBackdrop").hidden = true;
    $("detailDrawer").classList.remove("open");
    $("detailDrawer").setAttribute("aria-hidden", "true");
  }

  function renderDrawer() {
    const proj = (state.data.projects || []).find(
      (p) => p.key === state.selectedProjectKey
    );
    if (!proj) {
      closeDrawer();
      return;
    }

    $("drawerProjectName").textContent = proj.name;
    $("drawerProjectPath").textContent = proj.path;
    $("drawerMissingBadge").hidden = proj.exists;
    $("drawerIgnoreBtn").onclick = () => {
      if (confirm(`确定将 "${proj.path}" 加入忽略列表？`)) {
        addIgnored(proj.path);
        closeDrawer();
      }
    };

    const pillsWrap = $("drawerAgentPills");
    pillsWrap.innerHTML = [
      `<button class="filter-pill ${state.drawerAgentFilter === "all" ? "active" : ""}" data-da="all" type="button">全部 (${proj.session_count})</button>`,
      ...proj.agent_list.map((a) => {
        const m = agentMeta(a.agent);
        const active = state.drawerAgentFilter === a.agent ? "active" : "";
        return `
          <button class="filter-pill ${active}" data-da="${escHtml(a.agent)}" type="button">
            <span class="dot" style="background:${m.color}"></span>
            ${escHtml(m.display_name)} (${a.session_count})
          </button>
        `;
      }),
    ].join("");

    pillsWrap.querySelectorAll(".filter-pill").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.drawerAgentFilter = btn.getAttribute("data-da");
        renderDrawer();
      });
    });

    // Agent switch trail bar (oldest -> newest)
    const trail = proj.agent_trail || [];
    const trailEl = $("drawerTrail");
    if (trail.length >= 2) {
      const shown = trail.slice(-10);
      const chips = shown
        .map((ag) => {
          const m = agentMeta(ag);
          return `<span class="trail-chip"><span class="dot" style="background:${m.color}"></span>${escHtml(
            m.display_name
          )}</span>`;
        })
        .join(`<span class="trail-arrow">→</span>`);
      trailEl.innerHTML = `<span class="small muted">切换轨迹：</span>${
        trail.length > 10 ? '<span class="trail-arrow">…</span>' : ""
      }${chips}`;
      trailEl.hidden = false;
    } else {
      trailEl.hidden = true;
    }

    const allSegments = proj.timeline || proj.sessions || [];
    const segments = allSegments.filter(
      (s) => state.drawerAgentFilter === "all" || s.agent === state.drawerAgentFilter
    );
    const splitCount = segments.filter((s) => (s.segment_total || 1) > 1).length;
    const summaryBase =
      segments.length === proj.session_count
        ? `共 ${proj.session_count} 次会话`
        : `${segments.length} 条活动段（共 ${proj.session_count} 次会话）`;
    $("drawerSessionSummary").textContent =
      splitCount > 0 ? `${summaryBase} · 已按交替切换拆分` : summaryBase;

    // Group by calendar date (based on last_active_at)
    const groups = new Map();
    for (const s of segments) {
      const heading = formatDayHeading(s.last_active_at || s.started_at);
      if (!groups.has(heading)) groups.set(heading, []);
      groups.get(heading).push(s);
    }

    const timeline = $("drawerTimeline");
    if (!segments.length) {
      timeline.innerHTML = `<div class="empty-state">暂无会话记录</div>`;
      return;
    }

    let html = "";
    for (const [dayLabel, items] of groups.entries()) {
      const itemsHtml = items
        .map((s) => {
          const m = agentMeta(s.agent);
          const dur = formatDuration(s.started_at, s.last_active_at);
          const segTotal = s.segment_total || 1;
          const segIdx = s.segment_index || 1;
          const isSplit = segTotal > 1;
          const sessionKey = `${s.agent}::${s.session_id}`;

          let msgText = "消息数未知";
          if (isSplit) {
            const segCnt = s.segment_message_count;
            const totCnt = s.total_message_count;
            if (segCnt != null && totCnt != null && totCnt !== segCnt) {
              msgText = `本段 ${segCnt} 条消息（该会话共 ${totCnt} 条）`;
            } else if (segCnt != null) {
              msgText = `本段 ${segCnt} 条消息`;
            }
          } else {
            const cnt = s.total_message_count ?? s.message_count ?? s.segment_message_count;
            if (cnt != null) msgText = `${cnt} 条消息`;
          }

          const segBadge = isSplit
            ? `<span class="badge-segment" title="同一会话因中途切换其他 Agent 被拆分为 ${segTotal} 段，悬停可联动高亮同会话所有段落">${
                segIdx > 1 ? "续接 · " : ""
              }同会话 ${segIdx}/${segTotal}</span>`
            : "";
          const subdirTag = s.subdir
            ? `<span class="badge-subdir" title="子目录会话">📁 ${escHtml(s.subdir)}</span>`
            : "";
          const delTag = s.source_deleted
            ? `<span class="badge-deleted" title="客户端本地源文件已被清理，记录保留在统计库中">源已清理</span>`
            : "";

          const sameDay =
            s.started_at > 0 &&
            s.last_active_at > 0 &&
            new Date(s.started_at).toDateString() ===
              new Date(s.last_active_at).toDateString();

          const timeRange =
            s.started_at && s.last_active_at && s.started_at !== s.last_active_at
              ? sameDay
                ? `${formatClock(s.started_at)} → ${formatClock(s.last_active_at)}`
                : `${formatFullTime(s.started_at)} → ${formatFullTime(s.last_active_at)}`
              : formatFullTime(s.last_active_at || s.started_at);

          return `
            <div class="timeline-item" data-session-key="${escHtml(sessionKey)}" data-is-split="${
            isSplit ? "1" : "0"
          }">
              <span class="timeline-node" style="background:${m.color}"></span>
              <div class="timeline-item-top">
                <span class="agent-badge" style="background:${m.color}">${escHtml(
            m.display_name
          )}</span>
                ${segBadge}
                ${subdirTag}
                ${delTag}
              </div>
              <div class="timeline-item-title">${escHtml(s.title || "(未命名会话)")}</div>
              <div class="timeline-item-meta">
                <span title="本段开始：${escHtml(formatFullTime(s.started_at))}&#10;本段结束：${escHtml(
            formatFullTime(s.last_active_at)
          )}">🕒 ${escHtml(timeRange)}${dur ? ` (${escHtml(dur)})` : ""}</span>
                <span>💬 ${escHtml(msgText)}</span>
              </div>
            </div>
          `;
        })
        .join("");

      html += `
        <div class="timeline-day">
          <div class="timeline-day-label">${escHtml(dayLabel)}</div>
          <div class="timeline-items">${itemsHtml}</div>
        </div>
      `;
    }

    timeline.innerHTML = html;

    // Hovering a split segment highlights all segments of the same session
    timeline.querySelectorAll('.timeline-item[data-is-split="1"]').forEach((el) => {
      const sk = el.getAttribute("data-session-key");
      el.addEventListener("mouseenter", () => {
        timeline
          .querySelectorAll(`.timeline-item[data-session-key="${CSS.escape(sk)}"]`)
          .forEach((peer) => peer.classList.add("is-linked-hover"));
      });
      el.addEventListener("mouseleave", () => {
        timeline
          .querySelectorAll(".timeline-item.is-linked-hover")
          .forEach((peer) => peer.classList.remove("is-linked-hover"));
      });
    });
  }

  // --- Ignore Modal ---
  function openIgnoreModal() {
    $("ignoreModalBackdrop").hidden = false;
    renderIgnoreModalList();
    $("ignorePathInput").focus();
  }

  function closeIgnoreModal() {
    $("ignoreModalBackdrop").hidden = true;
  }

  function renderIgnoreModalList() {
    const list = (state.data && state.data.ignored_paths) || [];
    const wrap = $("ignoreListContainer");
    if (!list.length) {
      wrap.innerHTML = `<div class="muted small">当前没有手动添加的忽略目录。</div>`;
      return;
    }
    wrap.innerHTML = list
      .map(
        (item) => `
        <div class="ignore-item">
          <span class="mono small">${escHtml(item.display_path)}</span>
          <button class="btn btn-ghost btn-sm" data-remove-ign="${escHtml(
            item.norm_key
          )}" type="button">恢复</button>
        </div>
      `
      )
      .join("");

    wrap.querySelectorAll("[data-remove-ign]").forEach((btn) => {
      btn.addEventListener("click", () => {
        removeIgnored(btn.getAttribute("data-remove-ign"));
      });
    });
  }

  // --- Heartbeat (keeps local server alive while tab is open) ---
  function startHeartbeat() {
    const beat = () => {
      fetch("/api/heartbeat", { method: "POST" }).catch(() => {});
    };
    beat();
    setInterval(beat, 30000);
  }

  // --- Event wiring ---
  function init() {
    $("btnRefresh").addEventListener("click", () => triggerScan(false));
    $("btnForceScan").addEventListener("click", () => triggerScan(true));

    $("searchInput").addEventListener("input", (e) => {
      state.search = e.target.value;
      renderProjectList();
    });

    $("onlyMissingCheck").addEventListener("change", (e) => {
      state.onlyMissing = e.target.checked;
      renderProjectList();
    });

    $("sortSelect").addEventListener("change", (e) => {
      state.sortBy = e.target.value;
      renderProjectList();
    });

    $("miscToggle").addEventListener("click", () => {
      state.miscExpanded = !state.miscExpanded;
      $("miscToggle").setAttribute("aria-expanded", String(state.miscExpanded));
      renderMiscSection();
    });

    $("drawerBackdrop").addEventListener("click", closeDrawer);
    $("drawerCloseBtn").addEventListener("click", closeDrawer);

    $("btnIgnored").addEventListener("click", openIgnoreModal);
    $("ignoreModalClose").addEventListener("click", closeIgnoreModal);
    $("ignoreModalBackdrop").addEventListener("click", (e) => {
      if (e.target === $("ignoreModalBackdrop")) closeIgnoreModal();
    });

    $("ignoreForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const input = $("ignorePathInput");
      const val = input.value.trim();
      if (!val) return;
      await addIgnored(val);
      input.value = "";
    });

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        if (!$("ignoreModalBackdrop").hidden) closeIgnoreModal();
        else if (state.selectedProjectKey) closeDrawer();
      }
    });

    startHeartbeat();
    loadDashboard();
  }

  document.addEventListener("DOMContentLoaded", init);
})();
