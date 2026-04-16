/**
 * PBI Portal — Power BI Embed Engine + Microsoft Graph Email Campaign
 *
 * Email flow (100% client-side, server never sees credentials/tokens):
 *   1. User right-clicks table visual → "Send Email to list"
 *   2. OAuth2 Auth Code Flow with PKCE popup (no MSAL.js dependency)
 *   3. Access token stored in memory only
 *   4. Email sent via Microsoft Graph API POST /me/sendMail  (browser → Microsoft)
 *   5. Django server is NOT involved in email sending at all
 */

"use strict";

/* ═══════════════════════════════════════════════════════════════════════════
   MSALEmail — OAuth2 Auth Code + PKCE, Chrome-extension-compatible
   ─────────────────────────────────────────────────────────────────────────
   Why no MSAL.js: Chrome extensions intercept window.open() and return a
   stub window (closed=true) to the caller while opening the real popup
   themselves.  MSAL.js relies on reading popup.location to detect auth
   completion, which is impossible with a broken stub.

   This implementation owns the whole popup lifecycle:
     • postMessage from msal_callback.html  (normal popup)
     • storage event on 'pbi_popup_href'    (extension popup — storage events
       fire on ALL same-origin windows and cannot be intercepted)
   ═══════════════════════════════════════════════════════════════════════════ */
const MSALEmail = (() => {
  let _clientId = null;
  let _tenantId = null;
  let _account = null; // { username: string }
  let _accessToken = null;
  let _tokenExpiry = 0;

  const GRAPH_SEND = "https://graph.microsoft.com/v1.0/me/sendMail";
  const SCOPES = "Mail.Send User.Read openid profile offline_access";
  const BRIDGE_KEY = "pbi_popup_href"; // shared with msal_callback.html

  // ── PKCE (Web Crypto API) ─────────────────────────────────────────────────

  function _b64url(buf) {
    return btoa(String.fromCharCode(...new Uint8Array(buf)))
      .replace(/\+/g, "-")
      .replace(/\//g, "_")
      .replace(/=+$/, "");
  }
  async function _generatePKCE() {
    const v = _b64url(crypto.getRandomValues(new Uint8Array(32)));
    const ch = _b64url(
      await crypto.subtle.digest("SHA-256", new TextEncoder().encode(v)),
    );
    return { verifier: v, challenge: ch };
  }
  function _nonce() {
    return _b64url(crypto.getRandomValues(new Uint8Array(16)));
  }

  // ── OAuth2 helpers ────────────────────────────────────────────────────────

  function _redirectUri() {
    return location.origin + "/static/msal_callback.html";
  }

  function _authorizeUrl(challenge, state) {
    return (
      "https://login.microsoftonline.com/" +
      _tenantId +
      "/oauth2/v2.0/authorize?" +
      new URLSearchParams({
        client_id: _clientId,
        response_type: "code",
        redirect_uri: _redirectUri(),
        scope: SCOPES,
        code_challenge: challenge,
        code_challenge_method: "S256",
        state,
        prompt: "select_account",
        response_mode: "query",
      })
    );
  }

  async function _exchangeCode(code, verifier) {
    const r = await fetch(
      "https://login.microsoftonline.com/" + _tenantId + "/oauth2/v2.0/token",
      {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body: new URLSearchParams({
          grant_type: "authorization_code",
          client_id: _clientId,
          code,
          redirect_uri: _redirectUri(),
          code_verifier: verifier,
          scope: SCOPES,
        }),
      },
    );
    const d = await r.json();
    if (!r.ok || d.error)
      throw new Error(
        d.error_description || d.error || "Token exchange failed",
      );
    return d;
  }

  function _parseIdToken(jwt) {
    try {
      const p = JSON.parse(
        atob(jwt.split(".")[1].replace(/-/g, "+").replace(/_/g, "/")),
      );
      return p.preferred_username || p.email || p.upn || p.name || "";
    } catch {
      return "";
    }
  }

  // ── Public API ────────────────────────────────────────────────────────────

  function init(clientId, tenantId) {
    if (!clientId) {
      console.warn(
        "[MSALEmail] clientId empty — check AZURE_CLIENT_ID in .env",
      );
      return;
    }
    _clientId = clientId;
    _tenantId = tenantId || "common";
    try {
      localStorage.removeItem(BRIDGE_KEY);
    } catch (_) {}
    console.log("[MSALEmail] ready | clientId:", clientId);
  }

  function getAccount() {
    return _account;
  }

  function isConnected() {
    return !!_account && !!_accessToken && Date.now() < _tokenExpiry - 30_000;
  }

  async function connect() {
    if (!_clientId)
      throw new Error(
        "Azure Client ID not configured — add AZURE_CLIENT_ID to .env and restart the server.",
      );

    const { verifier, challenge } = await _generatePKCE();
    const state = _nonce();
    try {
      localStorage.removeItem(BRIDGE_KEY);
    } catch (_) {}

    console.log("[MSALEmail] Opening popup, state:", state.slice(0, 8) + "…");

    const W = 520,
      H = 640;
    const popup = window.open(
      _authorizeUrl(challenge, state),
      "pbi_email_auth",
      "width=" +
        W +
        ",height=" +
        H +
        ",left=" +
        Math.max(0, (screen.width - W) / 2) +
        ",top=" +
        Math.max(0, (screen.height - H) / 2) +
        ",menubar=no,toolbar=no,location=no,status=no",
    );

    if (!popup)
      throw new Error(
        "Popup blocked. Please allow popups for this site and try again.",
      );

    const isStub = popup.closed;
    console.log("[MSALEmail] Popup opened, isStub:", isStub);

    const callbackHref = await new Promise((resolve, reject) => {
      let done = false;

      const ok = (href) => {
        if (!done) {
          done = true;
          cleanup();
          console.log(
            "[MSALEmail] Callback received:",
            href.slice(0, 80) + "…",
          );
          resolve(href);
        }
      };
      const fail = (msg) => {
        if (!done) {
          done = true;
          cleanup();
          console.warn("[MSALEmail] Flow failed:", msg);
          reject(new Error(msg));
        }
      };

      function cleanup() {
        clearInterval(pollId);
        clearTimeout(timeoutId);
        window.removeEventListener("message", onMsg);
        window.removeEventListener("storage", onSto);
      }

      // Channel A: postMessage from msal_callback.html
      function onMsg(e) {
        if (e.origin !== location.origin || e.data?.type !== "pbi_email_auth")
          return;
        console.log("[MSALEmail] Channel A (postMessage) received");
        ok(e.data.href);
      }

      // Channel B: localStorage storage event
      function onSto(e) {
        if (e.key !== BRIDGE_KEY || !e.newValue) return;
        console.log("[MSALEmail] Channel B (storage event) received");
        ok(e.newValue);
      }

      // Detect popup closed without completing auth
      // COOP note: window.opener is nulled by browser when popup navigates cross-origin
      // back to localhost, and popup.closed may become true before msal_callback.html
      // writes localStorage. Always check localStorage on every tick; only fail after
      // ~2s of popup.closed + no localStorage value.
      let closedTicks = 0;
      const pollId = setInterval(() => {
        // Always check localStorage first — works even when COOP nulls opener
        const stored = localStorage.getItem(BRIDGE_KEY);
        if (stored) {
          console.log("[MSALEmail] Channel C (poll+localStorage) received");
          ok(stored);
          return;
        }
        if (isStub || !popup.closed) {
          closedTicks = 0;
          return;
        }
        // popup.closed but nothing yet — wait ~2s for COOP-stale reference to resolve
        closedTicks++;
        if (closedTicks > 75) {
          fail(
            "popup_closed: Sign-in window closed before authentication completed.",
          );
        }
      }, 400);

      const timeoutId = setTimeout(
        () => fail("Login timed out. Please try again."),
        300_000,
      );

      window.addEventListener("message", onMsg);
      window.addEventListener("storage", onSto);
    });

    // Parse callback URL — support both query string (?code=) and fragment (#code=)
    let url;
    try {
      url = new URL(callbackHref);
    } catch {
      throw new Error("Invalid callback URL received.");
    }

    const qp = url.searchParams;
    const fp = new URLSearchParams(url.hash.replace(/^#/, ""));

    const errCode = qp.get("error") || fp.get("error");
    if (errCode)
      throw new Error(
        errCode +
          ": " +
          (qp.get("error_description") || fp.get("error_description") || ""),
      );

    const code = qp.get("code") || fp.get("code");
    const returnedState = qp.get("state") || fp.get("state");
    console.log(
      "[MSALEmail] code present:",
      !!code,
      "| state match:",
      returnedState === state,
    );

    if (!code)
      throw new Error(
        "No authorization code received. Check that the redirect URI is registered as SPA in Azure AD.",
      );
    if (returnedState !== state)
      throw new Error("State mismatch — possible CSRF. Please try again.");

    console.log("[MSALEmail] Exchanging code for token…");
    const tokens = await _exchangeCode(code, verifier);
    _accessToken = tokens.access_token;
    _tokenExpiry = Date.now() + (tokens.expires_in || 3600) * 1000;
    _account = {
      username: tokens.id_token ? _parseIdToken(tokens.id_token) : "",
    };

    console.log("[MSALEmail] Connected as:", _account.username);
    try {
      localStorage.removeItem(BRIDGE_KEY);
    } catch (_) {}
    return _account;
  }

  function disconnect() {
    _account = null;
    _accessToken = null;
    _tokenExpiry = 0;
    try {
      localStorage.removeItem(BRIDGE_KEY);
    } catch (_) {}
  }

  async function _getToken() {
    if (!_account || !_accessToken)
      throw new Error("Not connected — please sign in first.");
    if (!isConnected())
      throw new Error("Session expired — please sign in again.");
    return _accessToken;
  }

  /**
   * Send one email via Graph API.
   * Browser → Microsoft directly. Django server never involved.
   */
  async function sendMail(toEmail, subject, body) {
    const token = await _getToken();
    const payload = {
      message: {
        subject,
        body: { contentType: "HTML", content: body.replace(/\n/g, "<br>") },
        toRecipients: [{ emailAddress: { address: toEmail } }],
      },
      saveToSentItems: true,
    };
    const resp = await fetch(GRAPH_SEND, {
      method: "POST",
      headers: {
        Authorization: "Bearer " + token,
        "Content-Type": "application/json",
      },
      body: JSON.stringify(payload),
    });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      throw new Error(err?.error?.message || "Graph error " + resp.status);
    }
    // 202 Accepted — no body
  }

  return { init, getAccount, isConnected, connect, disconnect, sendMail };
})();

/* ═══════════════════════════════════════════════════════════════════════════
   MAIN PBIEmbed MODULE
   ═══════════════════════════════════════════════════════════════════════════ */
const PBIEmbed = (() => {
  let _report = null;
  let _tokenUrl = null;
  let _enableEmail = true;
  let _refreshTimer = null;
  let _sessionBookmarks = []; // captured by user this session
  let _reportBookmarks = []; // defined inside the .pbix file

  /* ── Icons (1x1 transparent PNG — safe fallback, PBI shows title as tooltip) ── */
  const MAIL_ICON =
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==";

  /* ── CSV Parser (handles quoted commas) ───────────────────────────────── */
  function parseCSV(csv) {
    const rows = [];
    for (const line of csv.split("\n").filter((l) => l.trim())) {
      const row = [];
      let cell = "",
        inQ = false;
      for (let i = 0; i < line.length; i++) {
        const ch = line[i];
        if (ch === '"') {
          inQ = !inQ;
        } else if (ch === "," && !inQ) {
          row.push(cell.trim());
          cell = "";
        } else {
          cell += ch;
        }
      }
      row.push(cell.trim());
      rows.push(row);
    }
    return rows;
  }

  /* ── Auto-detect email column ─────────────────────────────────────────── */
  function detectEmailCol(headers, rows) {
    const byHeader = headers.findIndex((h) => /e[\s-]?mail/i.test(h));
    if (byHeader >= 0) return byHeader;
    for (let c = 0; c < headers.length; c++) {
      if (rows.slice(1, 6).some((r) => (r[c] || "").includes("@"))) return c;
    }
    return -1;
  }

  /* ── Build Power BI embed config ──────────────────────────────────────── */
  function _buildConfig(data) {
    const models = window["powerbi-client"].models;
    return {
      type: "report",
      id: data.reportId,
      embedUrl: data.embedUrl,
      accessToken: data.token,
      tokenType: models.TokenType.Embed,
      settings: {
        navContentPaneEnabled: false,
        filterPaneEnabled: false,
        extensions: _enableEmail
          ? [
              {
                command: {
                  name: "sendEmailList",
                  title: "Send Email to list",
                  icon: MAIL_ICON,
                  extend: {
                    visualOptionsMenu: {
                      title: "Send Email to list",
                      menuLocation: models.MenuLocation.Top,
                    },
                  },
                },
              },
            ]
          : [],
      },
    };
  }

  /* ── Attach Power BI events ───────────────────────────────────────────── */
  function _attachEvents(report) {
    // Timeout: if loaded event never fires within 25s, show error
    const loadTimeout = setTimeout(() => {
      if (_el("embedLoadingState")?.style.display !== "none") {
        _showError(
          "Report timed out. Check workspace ID, report ID, and service principal permissions.",
        );
      }
    }, 25000);

    report.on("loaded", () => {
      clearTimeout(loadTimeout);
      _el("embedLoadingState").style.display = "none";
      _el("reportContainer").style.display = "block";
      _el("pbiToolbar").style.display = "flex";
      _populatePageNav();
      _loadReportBookmarks();
      _updateFilterBadge();
    });
    report.on("rendered", () => {
      _el("embedLoadingState").style.display = "none";
      _updateFilterBadge();
    });
    report.on("error", (e) => {
      clearTimeout(loadTimeout);
      const msg =
        e.detail?.message || JSON.stringify(e.detail) || "Render error";
      console.error("[PBI] error event:", e.detail);
      _showError(msg);
    });
    report.on("pageChanged", (e) => {
      const el = _el("pbiCurrentPage");
      if (el) el.textContent = e.detail?.newPage?.displayName || "";
      _populatePageNav();
    });

    /* ── "Send Email to list" command ────────────────────────────────── */
    report.on("commandTriggered", async (event) => {
      if (event.detail.command !== "sendEmailList") return;
      const models = window["powerbi-client"].models;
      const visRef = event.detail.visual;
      _showToast("Exporting data…", "info");
      try {
        const pages = await report.getPages();
        const active = pages.find((p) => p.isActive);
        const visuals = await active.getVisuals();
        const target = visuals.find((v) => v.name === visRef.name);
        if (!target) throw new Error("Visual not found");
        // Try Underlying first (full rows), fallback to Summarized
        let result;
        try {
          result = await target.exportData(models.ExportDataType.Underlying);
        } catch {
          result = await target.exportData(models.ExportDataType.Summarized);
        }
        const rows = parseCSV(result.data);
        if (rows.length < 2) {
          _showToast("No data in this visual.", "warning");
          return;
        }
        _openPanel(rows, visRef.title || visRef.name);
      } catch (err) {
        _showToast("Export failed: " + err.message, "danger");
      }
    });
  }

  /* ═══════════════════════════════════════════════════════════════════════
     EMAIL PANEL (Bootstrap Offcanvas)
     ═══════════════════════════════════════════════════════════════════════ */

  let _rows = [],
    _headers = [],
    _emailColIdx = -1,
    _currentVisualTitle = "";

  function _openPanel(rows, visualTitle) {
    _headers = rows[0];
    _rows = rows;
    _emailColIdx = detectEmailCol(_headers, rows);
    _currentVisualTitle = visualTitle || "";
    _renderStep1(visualTitle);
    bootstrap.Offcanvas.getOrCreateInstance(_el("emailPanel")).show();
  }

  /* ── STEP 1: Microsoft account + recipient selection ─────────────────── */
  function _renderStep1(visualTitle) {
    const account = MSALEmail.getAccount();
    const rows = _rows.slice(1);

    const accountBanner = account
      ? `<div class="alert alert-success py-2 d-flex align-items-center gap-2 mb-3">
           <i class="bi bi-microsoft text-success"></i>
           <div class="flex-grow-1 small">Sending as <strong>${_esc(account.username)}</strong></div>
           <button class="btn btn-sm btn-outline-secondary py-0" onclick="PBIEmbed._disconnect()">Change</button>
         </div>`
      : `<div class="alert alert-warning py-2 mb-3">
           <div class="small mb-2"><i class="bi bi-exclamation-triangle me-1"></i>
             Connect your Microsoft account to send emails.<br>
             <span class="text-muted">Credentials stay in your browser — never sent to the server.</span>
           </div>
           <button id="epMsSignInBtn" class="btn btn-sm btn-primary w-100" onclick="PBIEmbed._connect()">
             <svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 21 21" class="me-2">
               <rect x="1" y="1" width="9" height="9" fill="#f25022"/>
               <rect x="11" y="1" width="9" height="9" fill="#7fba00"/>
               <rect x="1" y="11" width="9" height="9" fill="#00a4ef"/>
               <rect x="11" y="11" width="9" height="9" fill="#ffb900"/>
             </svg><span id="epMsSignInLabel">Sign in with Microsoft to send</span>
           </button>
         </div>`;

    const colOpts = _headers
      .map(
        (h, i) =>
          `<option value="${i}" ${i === _emailColIdx ? "selected" : ""}>${_esc(h)}</option>`,
      )
      .join("");

    const thead = `<tr><th style="width:32px"></th>${_headers.map((h) => `<th>${_esc(h)}</th>`).join("")}</tr>`;
    const tbody = rows
      .map(
        (r, ri) =>
          `<tr><td><input type="checkbox" class="form-check-input ep-chk" data-row="${ri}" checked></td>
       ${r.map((c) => `<td>${_esc(c)}</td>`).join("")}</tr>`,
      )
      .join("");

    _el("emailPanelBody").innerHTML = `
      ${accountBanner}
      <div class="mb-3">
        <span class="fw-semibold text-primary"><i class="bi bi-bar-chart me-1"></i>${_esc(visualTitle)}</span>
        <div class="d-flex align-items-center gap-2 mt-2">
          <label class="form-label mb-0 small text-nowrap">Email column:</label>
          <select id="epEmailColSelect" class="form-select form-select-sm">${colOpts}</select>
          <span class="text-muted small text-nowrap" id="epCount"></span>
        </div>
      </div>
      <div class="table-responsive" style="max-height:300px;overflow-y:auto;">
        <table class="table table-sm table-hover table-bordered mb-0" id="epTable">
          <thead class="table-dark sticky-top">${thead}</thead>
          <tbody>${tbody}</tbody>
        </table>
      </div>
      <div class="d-flex gap-2 mt-2">
        <button class="btn btn-sm btn-outline-secondary" onclick="PBIEmbed._selAll(true)">Select all</button>
        <button class="btn btn-sm btn-outline-secondary" onclick="PBIEmbed._selAll(false)">Deselect all</button>
      </div>`;

    _el("emailPanelTitle").textContent = "Step 1 — Select Recipients";
    _el("emailPanelFooter").innerHTML =
      `<button class="btn btn-outline-secondary" data-bs-dismiss="offcanvas">Cancel</button>
       <button class="btn btn-primary" onclick="PBIEmbed._step2()">
         Next: Compose <i class="bi bi-arrow-right ms-1"></i>
       </button>`;

    _updateCount();
    _el("epTable")?.addEventListener("change", _updateCount);
    _el("epEmailColSelect")?.addEventListener("change", (e) => {
      _emailColIdx = parseInt(e.target.value);
      _updateCount();
    });
  }

  function _updateCount() {
    const colIdx = parseInt(_el("epEmailColSelect")?.value ?? _emailColIdx);
    let valid = 0;
    document.querySelectorAll(".ep-chk:checked").forEach((chk) => {
      const v = (_rows[parseInt(chk.dataset.row) + 1] || [])[colIdx] || "";
      if (v.includes("@")) valid++;
    });
    const total = document.querySelectorAll(".ep-chk:checked").length;
    const el = _el("epCount");
    if (el) el.textContent = `${total} selected · ${valid} valid`;
  }

  /* ── STEP 2: Compose ─────────────────────────────────────────────────── */
  function _step2() {
    if (!MSALEmail.isConnected()) {
      _showToast("Please connect your Microsoft account first.", "warning");
      return;
    }
    _emailColIdx = parseInt(_el("epEmailColSelect")?.value ?? _emailColIdx);
    const selected = [];
    document.querySelectorAll(".ep-chk:checked").forEach((chk) => {
      const row = _rows[parseInt(chk.dataset.row) + 1];
      if (row) {
        const o = {};
        _headers.forEach((h, i) => {
          o[h] = row[i] || "";
        });
        selected.push(o);
      }
    });
    if (!selected.length) {
      _showToast("Select at least one recipient.", "warning");
      return;
    }

    const emailHeader = _headers[_emailColIdx] || "";
    const validCount = selected.filter((r) =>
      (r[emailHeader] || "").includes("@"),
    ).length;
    const chips = _headers
      .map(
        (h) =>
          `<span class="badge bg-light text-dark border me-1 mb-1" style="cursor:pointer"
             onclick="PBIEmbed._insertVar('{${_esc(h)}}')" title="Click to insert">{${_esc(h)}}</span>`,
      )
      .join("");

    _el("emailPanelBody").innerHTML = `
      <div class="alert alert-info py-2 small mb-3">
        <i class="bi bi-people me-1"></i>
        Sending from <strong>${_esc(MSALEmail.getAccount()?.username)}</strong> to
        <strong>${validCount}</strong> recipient${validCount !== 1 ? "s" : ""}
        (column: <em>${_esc(emailHeader)}</em>)
      </div>
      <div class="mb-3">
        <label class="form-label fw-semibold">Subject *</label>
        <input id="epSubject" class="form-control" placeholder="Your subject here…">
      </div>
      <div class="mb-2">
        <label class="form-label fw-semibold">Body *</label>
        <div class="mb-1"><small class="text-muted">Insert variables (replaced per recipient):</small><br>${chips}</div>
        <textarea id="epBody" class="form-control font-monospace" rows="9"
                  placeholder="Hi {Name},&#10;&#10;Your message here…"></textarea>
        <div class="form-text">Use <code>{ColumnName}</code> — replaced with each recipient's value.</div>
      </div>
      <div id="epPreviewBox" class="border rounded p-3 bg-light small d-none">
        <div class="fw-semibold mb-1 text-muted">Preview (1st recipient):</div>
        <div id="epPreviewText" style="white-space:pre-wrap;font-family:monospace;"></div>
      </div>`;

    _el("emailPanelTitle").textContent = "Step 2 — Compose Email";
    _el("emailPanelFooter").innerHTML =
      `<button class="btn btn-outline-secondary" onclick="PBIEmbed._step1Back()">
         <i class="bi bi-arrow-left me-1"></i>Back
       </button>
       <button class="btn btn-outline-primary" onclick="PBIEmbed._preview()">
         <i class="bi bi-eye me-1"></i>Preview
       </button>
       <button class="btn btn-primary" id="epSendBtn" onclick="PBIEmbed._send()">
         <i class="bi bi-send me-1"></i>Send
       </button>`;

    PBIEmbed._pendingRecipients = selected;
  }

  /* ── Insert variable into body at cursor ──────────────────────────────── */
  function _insertVar(v) {
    const ta = _el("epBody");
    if (!ta) return;
    const s = ta.selectionStart,
      e = ta.selectionEnd;
    ta.value = ta.value.slice(0, s) + v + ta.value.slice(e);
    ta.selectionStart = ta.selectionEnd = s + v.length;
    ta.focus();
  }

  function _preview() {
    const body = _el("epBody")?.value || "";
    const r = (PBIEmbed._pendingRecipients || [])[0];
    if (!r || !body) return;
    let preview = body;
    for (const [k, v] of Object.entries(r))
      preview = preview.replaceAll(`{${k}}`, v);
    _el("epPreviewText").textContent = preview;
    _el("epPreviewBox").classList.remove("d-none");
  }

  /* ── Send via Graph API (100% client-side) ────────────────────────────── */
  async function _send() {
    const subject = _el("epSubject")?.value?.trim();
    const bodyTpl = _el("epBody")?.value?.trim();
    const recipients = PBIEmbed._pendingRecipients || [];
    const emailHdr = _headers[_emailColIdx] || "";

    if (!subject) {
      _showToast("Subject is required.", "warning");
      return;
    }
    if (!bodyTpl) {
      _showToast("Body is required.", "warning");
      return;
    }

    const btn = _el("epSendBtn");
    if (btn) {
      btn.disabled = true;
      btn.innerHTML =
        '<span class="spinner-border spinner-border-sm me-1"></span>Sending…';
    }

    let sent = 0,
      failed = [];

    for (const row of recipients) {
      const email = (row[emailHdr] || "").trim();
      if (!email.includes("@")) {
        failed.push({ email: email || "(empty)", reason: "Invalid email" });
        continue;
      }

      let body = bodyTpl;
      for (const [k, v] of Object.entries(row))
        body = body.replaceAll(`{${k}}`, v);

      try {
        await MSALEmail.sendMail(email, subject, body);
        sent++;
      } catch (err) {
        failed.push({ email, reason: err.message });
      }
    }

    _showSuccessStep(sent, failed);
  }

  /* ── Step 3: Done ─────────────────────────────────────────────────────── */
  function _showSuccessStep(sent, failed) {
    _el("emailPanelBody").innerHTML = `
      <div class="text-center py-4">
        <i class="bi bi-check-circle-fill text-success" style="font-size:3.5rem;"></i>
        <h5 class="mt-3 fw-bold">Done!</h5>
        <p class="text-muted">
          <strong>${sent}</strong> email${sent !== 1 ? "s" : ""} sent from
          <strong>${_esc(MSALEmail.getAccount()?.username)}</strong>
        </p>
        ${
          failed.length
            ? `
          <div class="alert alert-warning text-start mt-2">
            <div class="fw-semibold mb-1">${failed.length} failed:</div>
            ${failed.map((f) => `<div class="small">• ${_esc(f.email)}: ${_esc(f.reason)}</div>`).join("")}
          </div>`
            : ""
        }
      </div>`;
    _el("emailPanelTitle").textContent = "Done";
    _el("emailPanelFooter").innerHTML =
      `<button class="btn btn-primary w-100" data-bs-dismiss="offcanvas">Close</button>`;
  }

  /* ── Helpers ──────────────────────────────────────────────────────────── */
  function _step1Back() {
    _renderStep1("");
  }
  function _selAll(v) {
    document.querySelectorAll(".ep-chk").forEach((c) => {
      c.checked = v;
    });
    _updateCount();
  }
  function _el(id) {
    return document.getElementById(id);
  }
  function _esc(s) {
    return String(s || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  async function _connect() {
    const btn = _el("epMsSignInBtn");
    const label = _el("epMsSignInLabel");
    if (btn) {
      btn.disabled = true;
      label.textContent = "Waiting for Microsoft…";
    }
    try {
      await MSALEmail.connect();
      _renderStep1(_currentVisualTitle || "");
    } catch (err) {
      if (btn) {
        btn.disabled = false;
        label.textContent = "Sign in with Microsoft to send";
      }
      if (err.message?.startsWith("popup_closed")) {
        _showToast(
          "Sign-in window closed before completing. See browser console (F12) for details.",
          "warning",
        );
      } else if (!err.message?.startsWith("user_cancelled")) {
        console.error("[MSALEmail] login error:", err.message, err);
        _showToast("Login failed: " + err.message, "danger");
      }
    }
  }

  function _disconnect() {
    MSALEmail.disconnect();
    _renderStep1("");
  }

  /* ── Toast ────────────────────────────────────────────────────────────── */
  function _showToast(msg, type = "info") {
    const c = _el("pbiToastContainer");
    if (!c) return;
    const id = "toast_" + Date.now();
    const icons = {
      success: "check-circle-fill",
      danger: "exclamation-triangle-fill",
      warning: "exclamation-circle-fill",
      info: "info-circle-fill",
    };
    c.insertAdjacentHTML(
      "beforeend",
      `<div id="${id}" class="toast align-items-center text-bg-${type} border-0 show">
         <div class="d-flex">
           <div class="toast-body"><i class="bi bi-${icons[type] || "info-circle-fill"} me-2"></i>${msg}</div>
           <button type="button" class="btn-close btn-close-white me-2 m-auto" data-bs-dismiss="toast"></button>
         </div>
       </div>`,
    );
    setTimeout(() => _el(id)?.remove(), 5000);
  }

  function _showError(msg) {
    _el("embedLoadingState").style.display = "none";
    _el("reportContainer").style.display = "none";
    _el("pbiToolbar").style.display = "none";
    _el("embedErrorMsg").textContent = msg;
    _el("embedErrorState").style.display = "flex";
  }

  /* ── Token refresh ────────────────────────────────────────────────────── */
  function _scheduleRefresh(expiry) {
    if (_refreshTimer) clearTimeout(_refreshTimer);
    const ms = new Date(expiry).getTime() - Date.now() - 2 * 60 * 1000;
    if (ms <= 0) return;
    _refreshTimer = setTimeout(async () => {
      try {
        const d = await (await fetch(_tokenUrl)).json();
        if (d.token && _report) {
          await _report.setAccessToken(d.token);
          _scheduleRefresh(d.expiry);
        }
      } catch (e) {
        console.warn("[PBI] Token refresh failed:", e);
      }
    }, ms);
  }

  /* ═══════════════════════════════════════════════════════════════════════
     FILTERS
     ═══════════════════════════════════════════════════════════════════════ */

  async function _updateFilterBadge() {
    if (!_report) return;
    try {
      const filters = await _report.getFilters();
      const count = filters.length;
      const badge = _el("pbiFilterBadge");
      const btn = _el("pbiFilterBtn");
      if (badge) {
        badge.textContent = count;
        badge.classList.toggle("d-none", count === 0);
      }
      if (btn) {
        btn.classList.toggle("btn-outline-secondary", count === 0);
        btn.classList.toggle("btn-outline-danger", count > 0);
      }
    } catch (e) {}
  }

  async function clearAllFilters() {
    if (!_report) return;
    try {
      const filters = await _report.getFilters();
      if (!filters.length) {
        _showToast("No active filters to clear.", "info");
        return;
      }
      await _report.removeFilters();
      _showToast("All filters cleared.", "success");
      _updateFilterBadge();
    } catch (e) {
      _showToast("Could not clear filters: " + e.message, "danger");
    }
  }

  /* ═══════════════════════════════════════════════════════════════════════
     BOOKMARKS
     ═══════════════════════════════════════════════════════════════════════ */

  async function _loadReportBookmarks() {
    if (!_report) return;
    try {
      _reportBookmarks = await _report.bookmarksManager.getBookmarks();
    } catch (e) {
      _reportBookmarks = [];
    }
    _renderBookmarkMenu();
  }

  async function captureBookmark() {
    if (!_report) return;
    try {
      const bm = await _report.bookmarksManager.capture({
        allPages: true,
        personalizeVisuals: true,
      });
      bm._displayName = "View " + new Date().toLocaleTimeString();
      _sessionBookmarks.push(bm);
      _renderBookmarkMenu();
      _showToast("Saved: " + bm._displayName, "success");
    } catch (e) {
      _showToast("Could not save view: " + e.message, "danger");
    }
  }

  async function applyBookmark(type, indexOrName) {
    if (!_report) return;
    try {
      if (type === "report") {
        await _report.bookmarksManager.apply(indexOrName);
      } else {
        await _report.bookmarksManager.applyState(
          _sessionBookmarks[indexOrName].state,
        );
      }
      _showToast("View applied.", "success");
    } catch (e) {
      _showToast("Could not apply view: " + e.message, "danger");
    }
  }

  function deleteBookmark(idx) {
    _sessionBookmarks.splice(idx, 1);
    _renderBookmarkMenu();
  }

  function _renderBookmarkMenu() {
    const menu = _el("pbiBookmarkMenu");
    if (!menu) return;
    menu.querySelectorAll(".bm-dynamic").forEach((el) => el.remove());
    const hasAny = _reportBookmarks.length > 0 || _sessionBookmarks.length > 0;
    const emptyNotice = _el("pbiBookmarkEmpty");
    if (emptyNotice) emptyNotice.classList.toggle("d-none", hasAny);

    if (_reportBookmarks.length) {
      menu.insertAdjacentHTML(
        "beforeend",
        `<li class="bm-dynamic"><hr class="dropdown-divider"></li>
         <li class="bm-dynamic"><span class="dropdown-item-text text-muted"
           style="font-size:0.7rem;text-transform:uppercase;letter-spacing:.05em">Report bookmarks</span></li>
         ${_reportBookmarks
           .map(
             (bm) => `<li class="bm-dynamic">
               <button class="dropdown-item" onclick="PBIEmbed.applyBookmark('report','${_esc(bm.name)}')">
                 <i class="bi bi-bookmark-fill me-2 text-muted" style="font-size:.8rem"></i>${_esc(bm.displayName || bm.name)}
               </button></li>`,
           )
           .join("")}`,
      );
    }

    if (_sessionBookmarks.length) {
      menu.insertAdjacentHTML(
        "beforeend",
        `<li class="bm-dynamic"><hr class="dropdown-divider"></li>
         <li class="bm-dynamic"><span class="dropdown-item-text text-muted"
           style="font-size:0.7rem;text-transform:uppercase;letter-spacing:.05em">Saved this session</span></li>
         ${_sessionBookmarks
           .map(
             (bm, i) => `<li class="bm-dynamic">
               <button class="dropdown-item d-flex align-items-center" onclick="PBIEmbed.applyBookmark('session',${i})">
                 <i class="bi bi-camera me-2 text-primary" style="font-size:.8rem"></i>
                 <span class="flex-grow-1">${_esc(bm._displayName)}</span>
                 <span onclick="event.stopPropagation();PBIEmbed.deleteBookmark(${i})"
                   class="ms-2 text-muted" style="cursor:pointer" title="Delete">&times;</span>
               </button></li>`,
           )
           .join("")}`,
      );
    }
  }

  /* ═══════════════════════════════════════════════════════════════════════
     EXPORT CSV
     ═══════════════════════════════════════════════════════════════════════ */

  async function exportToCsv() {
    if (!_report) return;
    try {
      const models = window["powerbi-client"].models;
      const pages = await _report.getPages();
      const active = pages.find((p) => p.isActive);
      const visuals = await active.getVisuals();
      const tables = visuals.filter((v) =>
        ["tableEx", "pivotTable", "table"].includes(v.type),
      );
      if (!tables.length) {
        _showToast("No table visual found on this page.", "warning");
        return;
      }
      _showToast("Exporting…", "info");
      let exported = 0;
      for (const tbl of tables) {
        let result;
        try {
          result = await tbl.exportData(models.ExportDataType.Underlying);
        } catch {
          result = await tbl.exportData(models.ExportDataType.Summarized);
        }
        // BOM (\uFEFF) ensures Excel opens UTF-8 correctly
        const blob = new Blob(["\uFEFF" + result.data], {
          type: "text/csv;charset=utf-8;",
        });
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = (tbl.title || tbl.name || "export") + ".csv";
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
        URL.revokeObjectURL(url);
        exported++;
      }
      _showToast(
        exported + " file" + (exported !== 1 ? "s" : "") + " exported.",
        "success",
      );
    } catch (e) {
      _showToast("Export failed: " + e.message, "danger");
    }
  }

  /* ═══════════════════════════════════════════════════════════════════════
     PAGE NAVIGATOR
     ═══════════════════════════════════════════════════════════════════════ */

  async function _populatePageNav() {
    if (!_report) return;
    try {
      const pages = await _report.getPages();

      // Dropdown (toolbar)
      const menu = _el("pbiPageMenu");
      if (menu) {
        menu.innerHTML = pages
          .map(
            (p) =>
              `<li><button class="dropdown-item ${p.isActive ? "active" : ""}"
                  onclick="PBIEmbed.navigatePage('${_esc(p.name)}')">
                ${_esc(p.displayName)}
              </button></li>`,
          )
          .join("");
      }

      // Inline page button bar
      const navBar = _el("pbiPageNav");
      if (navBar) {
        if (pages.length > 1) {
          navBar.innerHTML = pages
            .map(
              (p) =>
                `<button class="page-btn ${p.isActive ? "active" : ""}"
                    onclick="PBIEmbed.navigatePage('${_esc(p.name)}')">
                  ${_esc(p.displayName)}
                </button>`,
            )
            .join("");
          navBar.style.display = "flex";
          _el("reportContainer")?.classList.add("with-page-nav");
          // Scroll active button into view
          const activeBtn = navBar.querySelector(".page-btn.active");
          if (activeBtn)
            activeBtn.scrollIntoView({ block: "nearest", inline: "nearest" });
        } else {
          navBar.style.display = "none";
          _el("reportContainer")?.classList.remove("with-page-nav");
        }
      }
    } catch (e) {}
  }

  async function navigatePage(pageName) {
    if (!_report) return;
    try {
      const pages = await _report.getPages();
      const page = pages.find((p) => p.name === pageName);
      if (page) await page.setActive();
    } catch (e) {
      _showToast("Could not navigate: " + e.message, "danger");
    }
  }

  /* ── Public API ───────────────────────────────────────────────────────── */
  async function init(
    tokenUrl,
    containerId,
    azureClientId,
    azureTenantId,
    enableEmail = true,
  ) {
    _tokenUrl = tokenUrl;
    _enableEmail = enableEmail;
    MSALEmail.init(azureClientId, azureTenantId);

    const pbi = window.powerbi,
      container = _el(containerId);
    _el("embedLoadingState").style.display = "flex";
    _el("embedErrorState").style.display = "none";
    _el("pbiToolbar").style.display = "none";
    const navBar = _el("pbiPageNav");
    if (navBar) navBar.style.display = "none";
    container.style.display = "none";

    try {
      const resp = await fetch(tokenUrl);
      const data = await resp.json();
      console.log("[PBI] token response:", resp.status, data.error || "OK");
      if (!resp.ok || data.error)
        throw new Error(data.error || `HTTP ${resp.status}`);
      if (!data.embedUrl)
        throw new Error(
          "embedUrl is empty — re-sync reports from Power BI workspace.",
        );

      pbi.reset(container);
      const config = _buildConfig(data);
      console.log(
        "[PBI] embedding with reportId:",
        data.reportId,
        "embedUrl:",
        data.embedUrl.slice(0, 60),
      );
      _report = pbi.embed(container, config);
      _attachEvents(_report);
      _scheduleRefresh(data.expiry);
    } catch (err) {
      console.error("[PBI] init error:", err);
      _showError(err.message);
    }
  }

  function retry() {
    if (_tokenUrl) init(_tokenUrl, "reportContainer");
  }
  async function toggleFullscreen() {
    if (_report) await _report.fullscreen();
  }
  async function refreshReport() {
    if (_report) {
      _showToast("Refreshing…", "info");
      await _report.refresh();
    }
  }
  async function printReport() {
    if (_report) await _report.print();
  }

  return {
    init,
    retry,
    toggleFullscreen,
    refreshReport,
    printReport,
    // Filters
    clearAllFilters,
    // Bookmarks
    captureBookmark,
    applyBookmark,
    deleteBookmark,
    // Export
    exportToCsv,
    // Page nav
    populatePageNav: _populatePageNav,
    navigatePage,
    // Email panel (internal but called from HTML)
    _step2,
    _step1Back,
    _selAll,
    _insertVar,
    _preview,
    _send,
    _connect,
    _disconnect,
    _pendingRecipients: [],
  };
})();
