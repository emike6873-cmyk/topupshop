/* TOPUPSHOP interactive client behaviors (strict CSP compliant, zero inline scripts) */

function flashButton(btn, text) {
  if (!btn) return;
  const orig = btn.textContent;
  btn.textContent = text;
  setTimeout(() => {
    btn.textContent = orig;
  }, 1400);
}

document.addEventListener("click", (event) => {
  const copyBtn = event.target.closest("[data-copy], [data-copy-target]");
  if (copyBtn) {
    let text = copyBtn.getAttribute("data-copy");
    if (text === null) {
      const targetId = copyBtn.getAttribute("data-copy-target");
      const targetEl = targetId ? document.getElementById(targetId) : null;
      text = targetEl ? targetEl.textContent.trim() : "";
    }
    if (text) {
      navigator.clipboard.writeText(text).then(() => flashButton(copyBtn, "Copied!"));
    }
    return;
  }

  const navToggle = event.target.closest("#nav-toggle-btn");
  if (navToggle) {
    const links = document.getElementById("main-nav-links");
    if (links) links.classList.toggle("open");
    return;
  }

  const themeToggle = event.target.closest("#theme-toggle-btn");
  if (themeToggle) {
    const html = document.documentElement;
    const next = html.getAttribute("data-theme") === "light" ? "dark" : "light";
    html.setAttribute("data-theme", next);
    localStorage.setItem("topupshop_theme", next);
    themeToggle.textContent = next === "light" ? "🌙" : "☀️";
    return;
  }

  const aiFab = event.target.closest("#ai-fab-btn, #ai-close-btn");
  if (aiFab) {
    const drawer = document.getElementById("ai-drawer");
    if (drawer) drawer.classList.toggle("open");
  }
});

function initTheme() {
  const saved = localStorage.getItem("topupshop_theme") || "dark";
  document.documentElement.setAttribute("data-theme", saved);
  const btn = document.getElementById("theme-toggle-btn");
  if (btn) btn.textContent = saved === "light" ? "🌙" : "☀️";
}

function initAutoSubmitSelects() {
  document.querySelectorAll("[data-autosubmit='true']").forEach((el) => {
    el.addEventListener("change", () => {
      if (el.form) el.form.submit();
    });
  });
}

function initTopupCalculator() {
  const cfgEl = document.getElementById("topup-config");
  const methodEl = document.getElementById("method");
  const amountEl = document.getElementById("amount");
  const infoEl = document.getElementById("pay-info-text");
  const currEl = document.getElementById("curr-label");
  const presetsEl = document.getElementById("preset-row");
  const previewEl = document.getElementById("credit-preview");
  const refGroupEl = document.getElementById("ref-group");
  const refInputEl = document.getElementById("reference_id");

  if (!cfgEl || !methodEl || !amountEl) return;

  const methods = JSON.parse(cfgEl.dataset.methods || "[]");
  const byId = Object.fromEntries(methods.map((m) => [m.id, m]));
  const etbRate = parseFloat(cfgEl.dataset.etbRate || "125");
  const currSym = cfgEl.dataset.currSym || "$";

  function updatePreview() {
    const m = byId[methodEl.value] || {};
    const isEtb = m.currency === "ETB";
    const raw = parseFloat(amountEl.value || "0");
    const usd = !isFinite(raw) || raw <= 0 ? 0 : isEtb ? raw / etbRate : raw;
    previewEl.textContent = `Wallet credit: ${currSym}${usd.toFixed(2)}`;
  }

  function updateMethodUI() {
    const m = byId[methodEl.value] || {};
    const isEtb = m.currency === "ETB";
    const isGateway = m.mode === "gateway";
    infoEl.textContent = m.instructions || "";
    currEl.textContent = m.currency || "USD";

    if (refGroupEl && refInputEl) {
      refGroupEl.style.display = isGateway ? "none" : "block";
      refInputEl.required = !isGateway;
    }

    const presets = isEtb ? [500, 1000, 2500, 5000] : [5, 10, 25, 50];
    presetsEl.innerHTML = "";
    presets.forEach((val) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "pill";
      btn.textContent = isEtb ? `${val.toLocaleString()} ETB` : `${currSym}${val}`;
      btn.addEventListener("click", () => {
        amountEl.value = String(val);
        updatePreview();
      });
      presetsEl.appendChild(btn);
    });
    updatePreview();
  }

  methodEl.addEventListener("change", updateMethodUI);
  amountEl.addEventListener("input", updatePreview);
  updateMethodUI();
}

function initProductPackages() {
  const pkgBtns = document.querySelectorAll(".pkg-option");
  const pkgInput = document.getElementById("selected-package-input");
  const priceDisplay = document.getElementById("detail-price-display");
  const etbDisplay = document.getElementById("detail-etb-display");
  const qtyInput = document.getElementById("detail-qty-input");

  if (!pkgBtns.length || !pkgInput || !priceDisplay) return;
  const discountPct = parseInt(priceDisplay.dataset.discount || "0", 10);
  const etbRate = parseFloat(priceDisplay.dataset.etbRate || "125");
  const currSym = priceDisplay.dataset.currSym || "$";

  let activeBaseCents = parseInt(pkgBtns[0].dataset.priceCents || "0", 10);

  function refreshPrice() {
    const qty = Math.max(1, parseInt((qtyInput && qtyInput.value) || "1", 10));
    const unitCents =
      discountPct > 0 ? Math.max(1, Math.round((activeBaseCents * (100 - discountPct)) / 100)) : activeBaseCents;
    const totalUsd = (unitCents * qty) / 100;
    const totalEtb = totalUsd * etbRate;
    priceDisplay.textContent = `${currSym}${totalUsd.toFixed(2)}`;
    if (etbDisplay) etbDisplay.textContent = `~${Math.round(totalEtb).toLocaleString()} ETB`;
  }

  pkgBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      pkgBtns.forEach((b) => b.classList.remove("selected"));
      btn.classList.add("selected");
      pkgInput.value = btn.dataset.pkgName || "";
      activeBaseCents = parseInt(btn.dataset.priceCents || "0", 10);
      refreshPrice();
    });
  });
  if (qtyInput) qtyInput.addEventListener("input", refreshPrice);
  refreshPrice();
}

function initAssistantChat() {
  const form = document.getElementById("ai-chat-form");
  const input = document.getElementById("ai-chat-input");
  const list = document.getElementById("ai-chat-messages");
  if (!form || !input || !list) return;

  const csrf = form.dataset.csrf || "";
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const msg = input.value.trim();
    if (!msg) return;
    input.value = "";

    const userEl = document.createElement("div");
    userEl.className = "ai-msg user";
    userEl.textContent = msg;
    list.appendChild(userEl);

    const botEl = document.createElement("div");
    botEl.className = "ai-msg bot";
    botEl.textContent = "Thinking...";
    list.appendChild(botEl);
    list.scrollTop = list.scrollHeight;

    try {
      const resp = await fetch("/assistant/ask", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": csrf,
        },
        body: JSON.stringify({ message: msg }),
      });
      const data = await resp.json();
      botEl.textContent = data.reply || "Could not answer right now.";
    } catch {
      botEl.textContent = "Network error. Please try again.";
    }
    list.scrollTop = list.scrollHeight;
  });
}

function initApiSandboxTester() {
  const form = document.getElementById("api-test-form");
  const outEl = document.getElementById("api-test-output");
  if (!form || !outEl) return;

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const key = document.getElementById("test-api-key").value.trim();
    const endpoint = document.getElementById("test-api-endpoint").value;
    if (!key) {
      outEl.textContent = "Paste one of your API keys above first.";
      return;
    }
    outEl.textContent = "Calling " + endpoint + "...";
    try {
      const resp = await fetch(endpoint, {
        headers: { Authorization: "Bearer " + key },
      });
      const json = await resp.json();
      outEl.textContent = JSON.stringify({ status: resp.status, body: json }, null, 2);
    } catch (err) {
      outEl.textContent = "Request failed: " + err;
    }
  });
}

document.addEventListener("DOMContentLoaded", () => {
  initTheme();
  initAutoSubmitSelects();
  initTopupCalculator();
  initProductPackages();
  initAssistantChat();
  initApiSandboxTester();
});
