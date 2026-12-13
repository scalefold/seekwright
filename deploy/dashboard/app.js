"use strict";

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null) {
    node.textContent = String(text);
  }
  if (className) {
    node.className = className;
  }
  return node;
}

function fmtUsd(value) {
  if (value === null || value === undefined) return "—";
  return "$" + Number(value).toFixed(4);
}

function fmtNum(value) {
  if (value === null || value === undefined) return "—";
  return String(value);
}

function renderCards(totals, answers) {
  const container = document.getElementById("summary-cards");
  const items = [
    ["Searches", fmtNum(totals.searches)],
    ["Fetches", fmtNum(totals.fetches)],
    ["Answers", fmtNum(answers.calls)],
    ["Errors", fmtNum(totals.errors)],
    ["Search Spend", fmtUsd(totals.search_cost_usd)],
  ];
  const nodes = items.map(([label, val]) => {
    const card = el("div", null, "card");
    card.appendChild(el("div", label, "card-label"));
    card.appendChild(el("div", val, "card-value"));
    return card;
  });
  container.replaceChildren(...nodes);
}

function renderProviders(providers) {
  const tbody = document.getElementById("providers-body");
  if (!Array.isArray(providers) || providers.length === 0) {
    const tr = el("tr");
    const td = el("td", "No provider calls recorded yet.", "muted");
    td.colSpan = 5;
    tr.appendChild(td);
    tbody.replaceChildren(tr);
    return;
  }
  const rows = providers.map((p) => {
    const tr = el("tr");
    tr.appendChild(el("td", p.provider || "—"));
    tr.appendChild(el("td", fmtNum(p.calls)));
    tr.appendChild(el("td", fmtNum(p.errors)));
    tr.appendChild(el("td", fmtUsd(p.cost_usd)));
    tr.appendChild(el("td", fmtNum(p.avg_ms)));
    return tr;
  });
  tbody.replaceChildren(...rows);
}

function renderDays(days) {
  const tbody = document.getElementById("days-body");
  if (!Array.isArray(days) || days.length === 0) {
    const tr = el("tr");
    const td = el("td", "No daily buckets yet.", "muted");
    td.colSpan = 6;
    tr.appendChild(td);
    tbody.replaceChildren(tr);
    return;
  }
  const rows = days.slice(-14).reverse().map((d) => {
    const tr = el("tr");
    tr.appendChild(el("td", d.date || "—"));
    tr.appendChild(el("td", fmtNum(d.searches)));
    tr.appendChild(el("td", fmtNum(d.fetches)));
    tr.appendChild(el("td", fmtNum(d.answers)));
    tr.appendChild(el("td", fmtNum(d.errors)));
    tr.appendChild(el("td", fmtUsd(d.cost_usd)));
    return tr;
  });
  tbody.replaceChildren(...rows);
}

function renderRecent(recent) {
  const tbody = document.getElementById("recent-body");
  if (!Array.isArray(recent) || recent.length === 0) {
    const tr = el("tr");
    const td = el("td", "No recent calls yet.", "muted");
    td.colSpan = 5;
    tr.appendChild(td);
    tbody.replaceChildren(tr);
    return;
  }
  const rows = recent.slice(0, 50).map((entry) => {
    const tr = el("tr");
    tr.appendChild(el("td", entry.ts || "—"));
    tr.appendChild(el("td", entry.tool || "—"));
    tr.appendChild(el("td", entry.provider || entry.fallback || "local"));
    tr.appendChild(el("td", fmtNum(entry.ms)));
    tr.appendChild(el("td", entry.error ? "error" : "ok", entry.error ? "err" : "ok"));
    return tr;
  });
  tbody.replaceChildren(...rows);
}

async function refresh() {
  const status = document.getElementById("status");
  try {
    const res = await fetch("/api/data", { cache: "no-store" });
    const data = await res.json();
    if (!res.ok) {
      status.textContent = "Upstream error: " + (data.error || res.status);
      return;
    }
    renderCards(data.totals || {}, data.answers || {});
    renderProviders(data.providers || []);
    renderDays(data.days || []);
    renderRecent(data.recent || []);
    status.textContent = "Updated " + new Date().toLocaleTimeString();
  } catch (_err) {
    status.textContent = "Unable to reach companion proxy.";
  }
}

document.getElementById("refresh-btn").addEventListener("click", refresh);
setInterval(() => {
  if (document.getElementById("auto-refresh").checked) {
    refresh();
  }
}, 10000);
refresh();
