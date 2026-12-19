(() => {
  const stage = document.getElementById("network-stage");
  const svg = document.getElementById("trace-layer");
  const routerHub = document.getElementById("router-hub");

  const gateCaps = document.getElementById("gate-caps");
  const gatePolicy = document.getElementById("gate-policy");
  const gateMode = document.getElementById("gate-mode");
  const gateCapsVal = document.getElementById("gate-caps-val");
  const gatePolicyVal = document.getElementById("gate-policy-val");
  const gateModeVal = document.getElementById("gate-mode-val");
  const hubCost = document.getElementById("hub-cost");
  const traceReq = document.getElementById("trace-req");
  const traceRes = document.getElementById("trace-res");
  const keyToggle = document.getElementById("key-toggle");
  const keyedBadge = document.getElementById("keyed-badge");
  const sendBtn = document.getElementById("send-packet");

  const callerCards = [...document.querySelectorAll(".caller-card")];
  const destCards = [...document.querySelectorAll(".dest-card")];
  const toolBtns = [...document.querySelectorAll(".seg-btn")];

  const state = {
    caller: "mcp",
    tool: "search",
    dest: "exa:free",
    hasKey: false,
  };

  const callerNodeMap = {
    mcp: "caller-mcp",
    http: "caller-http",
    cli: "caller-cli",
  };

  const destNodeMap = {
    "exa:free": "dest-exa",
    "parallel:free": "dest-parallel",
    freeserp: "dest-freeserp",
    fetch: "dest-fetch",
    keyed: "dest-keyed",
  };

  const toolMeta = {
    search: {
      grant: "search allowed",
      defaultDest: "exa:free",
      query: 'search("sqlite wal mode")',
      policy: "public host ok",
    },
    fetch: {
      grant: "fetch allowed",
      defaultDest: "fetch",
      query: 'fetch("https://sqlite.org/wal.html")',
      policy: "private IPs blocked",
    },
  };

  const destLabel = {
    "exa:free": "exa:free",
    "parallel:free": "parallel:free",
    freeserp: "freeserp",
    fetch: "target URL",
    keyed: "tavily / exa",
  };

  const SVG_NS = "http://www.w3.org/2000/svg";
  const pathStore = new Map();
  let animLayer = null;
  let activeAnimations = [];
  let autoTimer = null;

  function themeColor(varName, fallback) {
    const val = getComputedStyle(document.documentElement).getPropertyValue(varName).trim();
    return val || fallback;
  }

  window.addEventListener("sw-theme-change", () => {
    drawTraces();
  });

  function el(tag, attrs = {}) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) {
      node.setAttribute(k, String(v));
    }
    return node;
  }

  function orthoPath(x1, y1, x2, y2, midX) {
    const dy = y2 - y1;
    if (Math.abs(dy) < 2) {
      return `M ${x1} ${y1} L ${x2} ${y2}`;
    }
    const r = Math.min(12, Math.abs(dy) / 2, Math.abs(midX - x1) / 2, Math.abs(x2 - midX) / 2);
    const dirY = dy > 0 ? 1 : -1;
    const dirX = x2 > x1 ? 1 : -1;

    return [
      `M ${x1} ${y1}`,
      `L ${midX - dirX * r} ${y1}`,
      `Q ${midX} ${y1} ${midX} ${y1 + dirY * r}`,
      `L ${midX} ${y2 - dirY * r}`,
      `Q ${midX} ${y2} ${midX + dirX * r} ${y2}`,
      `L ${x2} ${y2}`,
    ].join(" ");
  }

  function getBox(nodeName) {
    const node = stage.querySelector(`[data-node="${nodeName}"]`);
    if (!node) return null;
    const sr = stage.getBoundingClientRect();
    const nr = node.getBoundingClientRect();
    return {
      left: nr.left - sr.left,
      right: nr.right - sr.left,
      top: nr.top - sr.top,
      bottom: nr.bottom - sr.top,
      midY: nr.top - sr.top + nr.height / 2,
      height: nr.height,
    };
  }

  function isBlocked() {
    return state.dest === "keyed" && !state.hasKey;
  }

  function drawTraces() {
    if (!stage || !svg) return;
    if (window.innerWidth <= 1100) {
      svg.innerHTML = "";
      pathStore.clear();
      return;
    }

    const sr = stage.getBoundingClientRect();
    svg.setAttribute("viewBox", `0 0 ${sr.width} ${sr.height}`);
    svg.innerHTML = "";
    pathStore.clear();

    const hub = getBox("router");
    if (!hub) return;

    const bgGroup = el("g");
    const fgGroup = el("g");
    animLayer = el("g");
    svg.append(bgGroup, fgGroup, animLayer);

    const activeCallerNode = callerNodeMap[state.caller];
    const activeDestNode = destNodeMap[state.dest];

    const callerKeys = Object.values(callerNodeMap);
    callerKeys.forEach((nodeId, idx) => {
      const box = getBox(nodeId);
      if (!box) return;
      const portOffset = (idx - 1) * 26;
      const x1 = box.right;
      const y1 = box.midY;
      const x2 = hub.left;
      const y2 = hub.midY + portOffset;
      const midX = x1 + (x2 - x1) * (0.48 + (idx - 1) * 0.08);
      const d = orthoPath(x1, y1, x2, y2, midX);

      const isActive = nodeId === activeCallerNode;
      const p = el("path", {
        d,
        class: isActive ? "trace-active" : "trace-bg",
      });
      (isActive ? fgGroup : bgGroup).appendChild(p);
      pathStore.set(`in:${nodeId}`, p);

      const dotColor = isActive ? themeColor("--accent", "#1b4dff") : themeColor("--trace-dot-idle", "#c7c6be");
      (isActive ? fgGroup : bgGroup).appendChild(el("circle", { cx: x1, cy: y1, r: 3, fill: dotColor }));
      (isActive ? fgGroup : bgGroup).appendChild(el("circle", { cx: x2, cy: y2, r: 3, fill: dotColor }));
    });

    const destKeys = Object.values(destNodeMap);
    destKeys.forEach((nodeId, idx) => {
      const box = getBox(nodeId);
      if (!box) return;
      const portOffset = (idx - 2) * 18;
      const x1 = hub.right;
      const y1 = hub.midY + portOffset;
      const x2 = box.left;
      const y2 = box.midY;
      const stagger = [0.34, 0.44, 0.54, 0.44, 0.34][idx] || 0.5;
      const midX = x1 + (x2 - x1) * stagger;
      const d = orthoPath(x1, y1, x2, y2, midX);

      const isActive = nodeId === activeDestNode;
      const blocked = isActive && isBlocked();
      const cls = blocked ? "trace-blocked" : isActive ? "trace-active" : "trace-bg";

      const p = el("path", { d, class: cls });
      (isActive ? fgGroup : bgGroup).appendChild(p);
      pathStore.set(`out:${nodeId}`, p);

      const dotColor = blocked
        ? themeColor("--warn", "#c43e1c")
        : isActive
          ? themeColor("--accent", "#1b4dff")
          : themeColor("--trace-dot-idle", "#c7c6be");
      (isActive ? fgGroup : bgGroup).appendChild(el("circle", { cx: x1, cy: y1, r: 3, fill: dotColor }));
      (isActive ? fgGroup : bgGroup).appendChild(el("circle", { cx: x2, cy: y2, r: 3, fill: dotColor }));
    });
  }

  function animatePacket(pathEl, { duration = 560, reverse = false, color = "#1b4dff", radius = 4.2 } = {}) {
    return new Promise((resolve) => {
      if (!pathEl || !animLayer) {
        resolve();
        return;
      }
      const totalLen = pathEl.getTotalLength();
      const group = el("g");
      const halo = el("circle", { r: radius * 2.1, fill: color, opacity: 0.18 });
      const dot = el("circle", { r: radius, fill: color });
      group.append(halo, dot);
      animLayer.appendChild(group);

      const start = performance.now();
      let cancelled = false;
      const handle = {
        cancel() {
          cancelled = true;
          group.remove();
        },
      };
      activeAnimations.push(handle);

      function step(now) {
        if (cancelled) {
          resolve();
          return;
        }
        const rawT = Math.min(1, (now - start) / duration);
        const t = rawT < 0.5 ? 4 * rawT * rawT * rawT : 1 - Math.pow(-2 * rawT + 2, 3) / 2;
        const dist = reverse ? totalLen * (1 - t) : totalLen * t;
        const pt = pathEl.getPointAtLength(dist);
        dot.setAttribute("cx", pt.x);
        dot.setAttribute("cy", pt.y);
        halo.setAttribute("cx", pt.x);
        halo.setAttribute("cy", pt.y);

        if (rawT < 1) {
          requestAnimationFrame(step);
        } else {
          group.remove();
          resolve();
        }
      }
      requestAnimationFrame(step);
    });
  }

  function clearAnimations() {
    activeAnimations.forEach((a) => a.cancel());
    activeAnimations = [];
  }

  function flashClass(element, cls, ms = 360) {
    if (!element) return;
    element.classList.add(cls);
    setTimeout(() => element.classList.remove(cls), ms);
  }

  function syncUI() {
    const meta = toolMeta[state.tool];
    const blocked = isBlocked();

    callerCards.forEach((c) => {
      c.classList.toggle("active", c.dataset.caller === state.caller);
    });

    toolBtns.forEach((b) => {
      const active = b.dataset.tool === state.tool;
      b.classList.toggle("active", active);
      b.setAttribute("aria-selected", String(active));
    });

    destCards.forEach((d) => {
      const active = d.dataset.dest === state.dest;
      d.classList.toggle("active", active);
      d.classList.toggle("is-blocked", active && blocked);
    });

    keyedBadge.textContent = state.hasKey ? "env key set" : "locked";
    gateCapsVal.textContent = meta.grant;
    gatePolicyVal.textContent = meta.policy;

    if (blocked) {
      gateModeVal.textContent = "blocked (no key)";
      gateMode.classList.add("gate-deny");
      hubCost.textContent = "blocked";
      hubCost.className = "hub-cost is-blocked";
      traceReq.textContent = `→ ${meta.query}`;
      traceRes.textContent = '✕ blocked: mode="free" does not call paid providers';
      traceRes.classList.add("is-blocked");
    } else if (state.dest === "keyed") {
      gateModeVal.textContent = "keyed opt-in";
      gateMode.classList.remove("gate-deny");
      hubCost.textContent = "API key";
      hubCost.className = "hub-cost is-keyed";
      traceReq.textContent = `→ ${meta.query}`;
      traceRes.textContent = `← 200 OK · ${destLabel[state.dest]} · normalized JSON`;
      traceRes.classList.remove("is-blocked");
    } else {
      gateModeVal.textContent = 'mode="free"';
      gateMode.classList.remove("gate-deny");
      hubCost.textContent = "$0.00";
      hubCost.className = "hub-cost";
      traceReq.textContent = `→ ${meta.query}`;
      traceRes.textContent = `← 200 OK · ${destLabel[state.dest]} · normalized JSON`;
      traceRes.classList.remove("is-blocked");
    }

    drawTraces();
  }

  async function fireRoute() {
    clearAnimations();
    const inPath = pathStore.get(`in:${callerNodeMap[state.caller]}`);
    const outPath = pathStore.get(`out:${destNodeMap[state.dest]}`);
    const destEl = stage.querySelector(`[data-node="${destNodeMap[state.dest]}"]`);
    const blocked = isBlocked();
    const accent = themeColor("--accent", "#1b4dff");
    const ok = themeColor("--ok", "#0e8a4c");
    const warn = themeColor("--warn", "#c43e1c");

    await animatePacket(inPath, { duration: 480, color: accent, radius: 4.2 });

    flashClass(gateCaps, "gate-pass", 280);
    setTimeout(() => flashClass(gatePolicy, "gate-pass", 280), 90);

    if (blocked) {
      setTimeout(() => flashClass(routerHub, "hub-blocked", 420), 160);
      await animatePacket(inPath, { duration: 420, reverse: true, color: warn, radius: 3.8 });
      return;
    }

    setTimeout(() => flashClass(gateMode, "gate-pass", 280), 170);
    flashClass(routerHub, "hub-flash", 320);

    await animatePacket(outPath, { duration: 500, color: accent, radius: 4.2 });
    flashClass(destEl, "pulse-hit", 360);

    await animatePacket(outPath, { duration: 420, reverse: true, color: ok, radius: 3.4 });
    await animatePacket(inPath, { duration: 400, reverse: true, color: ok, radius: 3.4 });
  }

  function resetAutoTimer() {
    if (autoTimer) clearInterval(autoTimer);
    autoTimer = setInterval(() => {
      if (document.visibilityState === "visible") {
        fireRoute();
      }
    }, 3400);
  }

  callerCards.forEach((btn) => {
    btn.addEventListener("click", () => {
      state.caller = btn.dataset.caller;
      syncUI();
      fireRoute();
      resetAutoTimer();
    });
  });

  toolBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      state.tool = btn.dataset.tool;
      state.dest = toolMeta[state.tool].defaultDest;
      syncUI();
      fireRoute();
      resetAutoTimer();
    });
  });

  destCards.forEach((btn) => {
    btn.addEventListener("click", () => {
      state.dest = btn.dataset.dest;
      if (state.dest === "fetch") state.tool = "fetch";
      else if (state.tool === "fetch") state.tool = "search";
      syncUI();
      fireRoute();
      resetAutoTimer();
    });
  });

  keyToggle.addEventListener("change", () => {
    state.hasKey = keyToggle.checked;
    syncUI();
    fireRoute();
    resetAutoTimer();
  });

  sendBtn.addEventListener("click", () => {
    fireRoute();
    resetAutoTimer();
  });

  window.addEventListener("resize", () => {
    drawTraces();
  });

  const snippets = {
    stdio: {
      file: "mcp-config.json",
      code: `{
  "mcpServers": {
    "seekwright": {
      "command": "seekwright"
    }
  }
}`,
    },
    docker: {
      file: "terminal",
      code: `docker run --rm -i \\
  --read-only \\
  --tmpfs /tmp \\
  --cap-drop=ALL \\
  --security-opt=no-new-privileges:true \\
  ghcr.io/scalefold/seekwright:__SEEKWRIGHT_VERSION__`,
    },
    http: {
      file: "terminal",
      code: `SEEKWRIGHT_API_KEY="change-me" \\
  seekwright --http --host 0.0.0.0 --port 8000`,
    },
    cli: {
      file: "terminal",
      code: `# Requires a running \`seekwright --http\` server (default http://127.0.0.1:8000)
# Set SEEKWRIGHT_API_KEY when auth is enabled
export SEEKWRIGHT_API_KEY="change-me"

# Keyless $0 default search
seekwright search "sqlite wal mode"

# Fetch readable text from a public URL
seekwright fetch https://sqlite.org/wal.html`,
    },
  };

  const qsTabs = [...document.querySelectorAll(".qs-tab")];
  const qsCode = document.getElementById("qs-code");
  const qsFile = document.getElementById("qs-filename");
  const copyBtn = document.getElementById("copy-qs");
  let currentQs = "stdio";

  function setQs(key) {
    currentQs = key;
    qsTabs.forEach((t) => {
      const active = t.dataset.qs === key;
      t.classList.toggle("active", active);
      t.setAttribute("aria-selected", String(active));
    });
    qsFile.textContent = snippets[key].file;
    qsCode.textContent = snippets[key].code;
  }

  qsTabs.forEach((t) => t.addEventListener("click", () => setQs(t.dataset.qs)));

  copyBtn.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(snippets[currentQs].code);
      copyBtn.textContent = "Copied";
      setTimeout(() => {
        copyBtn.textContent = "Copy";
      }, 1500);
    } catch {
      copyBtn.textContent = "Copy failed";
      setTimeout(() => {
        copyBtn.textContent = "Copy";
      }, 1500);
    }
  });

  const copyPromptBtn = document.getElementById("copy-agent-prompt");
  const promptCode = document.getElementById("agent-prompt-code");
  if (copyPromptBtn && promptCode) {
    copyPromptBtn.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(promptCode.textContent.trim());
        copyPromptBtn.textContent = "Copied";
        setTimeout(() => {
          copyPromptBtn.textContent = "Copy prompt";
        }, 1500);
      } catch {
        copyPromptBtn.textContent = "Copy failed";
        setTimeout(() => {
          copyPromptBtn.textContent = "Copy prompt";
        }, 1500);
      }
    });
  }

  setQs("stdio");
  syncUI();
  requestAnimationFrame(() => {
    drawTraces();
    setTimeout(fireRoute, 450);
  });
  resetAutoTimer();
})();
