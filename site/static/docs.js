(() => {
  // Theme auto-detect (system default) + optional override
  const themeBtn = document.getElementById("theme-toggle");
  const systemDark = window.matchMedia("(prefers-color-scheme: dark)");

  function applyTheme(mode) {
    if (mode === "light" || mode === "dark") {
      document.documentElement.setAttribute("data-theme", mode);
      localStorage.setItem("sw-theme", mode);
    } else {
      document.documentElement.removeAttribute("data-theme");
      localStorage.removeItem("sw-theme");
    }
    if (themeBtn) {
      const label = mode || "system";
      themeBtn.textContent = mode === "dark" ? "☾" : mode === "light" ? "☀" : "◐";
      themeBtn.setAttribute("aria-label", `Theme: ${label}`);
      themeBtn.title = `Theme: ${label} (click to switch)`;
    }
    window.dispatchEvent(new Event("sw-theme-change"));
  }

  const saved = localStorage.getItem("sw-theme");
  applyTheme(saved === "light" || saved === "dark" ? saved : null);

  if (themeBtn) {
    themeBtn.addEventListener("click", () => {
      const current = document.documentElement.getAttribute("data-theme");
      const next = !current ? (systemDark.matches ? "light" : "dark") : current === "dark" ? "light" : null;
      applyTheme(next);
    });
  }

  systemDark.addEventListener("change", () => {
    if (!document.documentElement.getAttribute("data-theme")) {
      window.dispatchEvent(new Event("sw-theme-change"));
    }
  });

  // Mobile sidebar toggle
  const menuBtn = document.getElementById("mobile-menu-btn");
  const sidebar = document.getElementById("docs-sidebar");
  if (menuBtn && sidebar) {
    menuBtn.addEventListener("click", () => {
      const open = sidebar.classList.toggle("open");
      menuBtn.setAttribute("aria-expanded", String(open));
    });
  }

  // Copy buttons on fenced code blocks and editorial code cards
  document.querySelectorAll(".code-copy-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const container = btn.closest(".code-wrap") || btn.closest(".code-card");
      const pre = container?.querySelector("pre");
      if (!pre) return;
      try {
        await navigator.clipboard.writeText(pre.innerText);
        btn.textContent = "Copied";
        setTimeout(() => {
          btn.textContent = "Copy";
        }, 1400);
      } catch {
        btn.textContent = "Failed";
        setTimeout(() => {
          btn.textContent = "Copy";
        }, 1400);
      }
    });
  });

  // Copy buttons for agent setup prompts and [data-copy-target] blocks
  document.querySelectorAll(".copy-prompt-btn, [data-copy-target]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const targetId = btn.getAttribute("data-copy-target");
      const target = targetId
        ? document.getElementById(targetId)
        : btn.closest(".agent-prompt-shell")?.querySelector("code, pre");
      if (!target) return;
      const defaultLabel = btn.dataset.defaultLabel || btn.textContent.trim();
      btn.dataset.defaultLabel = defaultLabel;
      try {
        await navigator.clipboard.writeText(target.textContent.trim());
        btn.textContent = "Copied";
        setTimeout(() => {
          btn.textContent = defaultLabel;
        }, 1500);
      } catch {
        btn.textContent = "Copy failed";
        setTimeout(() => {
          btn.textContent = defaultLabel;
        }, 1500);
      }
    });
  });

  // Cmd+K / Ctrl+K instant client-side docs search
  const trigger = document.getElementById("search-trigger");
  const backdrop = document.getElementById("search-backdrop");
  const input = document.getElementById("search-input");
  const resultsEl = document.getElementById("search-results");
  let indexData = null;

  async function ensureIndex() {
    if (indexData) return indexData;
    try {
      const res = await fetch("/search-index.json");
      indexData = await res.json();
    } catch {
      indexData = [];
    }
    return indexData;
  }

  function renderResults(query) {
    if (!resultsEl || !indexData) return;
    const q = query.trim().toLowerCase();
    const terms = q.split(/\s+/).filter(Boolean);

    const scored = [];
    for (const item of indexData) {
      if (!terms.length) {
        if (!item.anchor) scored.push({ score: 1, item });
        continue;
      }
      const hayTitle = item.title.toLowerCase();
      const hayText = item.text.toLowerCase();
      let score = 0;
      let ok = true;
      for (const term of terms) {
        if (hayTitle.includes(term)) score += 6;
        else if (hayText.includes(term)) score += 2;
        else {
          ok = false;
          break;
        }
      }
      if (ok) scored.push({ score, item });
    }

    scored.sort((a, b) => b.score - a.score);
    const top = scored.slice(0, 12);

    if (!top.length) {
      const empty = document.createElement("div");
      empty.className = "search-empty";
      empty.textContent = "No matching documentation sections.";
      resultsEl.replaceChildren(empty);
      return;
    }

    const nodes = top.map(({ item }) => {
      const a = document.createElement("a");
      a.className = "search-item";
      a.href = item.anchor ? `${item.url}#${item.anchor}` : item.url;

      const head = document.createElement("div");
      const title = document.createElement("span");
      title.className = "search-item-title";
      title.textContent = item.title;
      const section = document.createElement("span");
      section.className = "search-item-section";
      section.textContent = item.section;
      head.append(title, section);

      const snippet = document.createElement("div");
      snippet.className = "search-item-snippet";
      snippet.textContent = item.snippet;

      a.append(head, snippet);
      return a;
    });
    resultsEl.replaceChildren(...nodes);
  }

  async function openSearch() {
    if (!backdrop || !input) return;
    backdrop.classList.add("open");
    input.value = "";
    input.focus();
    await ensureIndex();
    renderResults("");
  }

  function closeSearch() {
    if (backdrop) backdrop.classList.remove("open");
  }

  if (trigger) trigger.addEventListener("click", openSearch);
  if (backdrop) {
    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop) closeSearch();
    });
  }
  if (input) {
    input.addEventListener("input", () => renderResults(input.value));
  }

  window.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      if (backdrop?.classList.contains("open")) closeSearch();
      else openSearch();
    } else if (e.key === "Escape") {
      closeSearch();
    }
  });
})();
