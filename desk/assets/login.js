/* Desk sign-in page: password, forced password renewal, and Fineract two-factor (one-time code).
 * Replaces the login branch of pages.js for login.html. Talks to Fineract only through FineractAPI. */
(function (global) {
  "use strict";
  var api = global.FineractAPI;
  var doc = global.document;
  var RESEND_COOLDOWN_S = 30;

  function $(id) { return doc.getElementById(id); }
  function showErr(id, text) {
    var el = $(id);
    if (!el) return;
    el.textContent = text || "";
    el.hidden = !text;
  }
  function friendly(err) {
    if (err && err.status === 401) return "Username or password is incorrect.";
    if (err && err.status === 404) return "Tenant not found. Check the tenant name.";
    return (err && err.message) || String(err);
  }
  function noticeFor(qs) {
    if (qs("expired")) return "Your session has expired. Please sign in again.";
    if (qs("idle")) return "You were signed out after 30 minutes of inactivity.";
    if (qs("tfa")) return "Your verification expired. Sign in again and enter a new code.";
    return "";
  }
  function methodLabel(m) {
    var kind = String(m.name).toLowerCase() === "sms" ? "Text message (SMS)" : (String(m.name).toLowerCase() === "email" ? "E-mail" : String(m.name));
    return m.target ? kind + " to " + m.target : kind;
  }

  global.DeskLogin = { friendly: friendly, noticeFor: noticeFor, methodLabel: methodLabel };
  if (!api || !doc || doc.body.getAttribute("data-page") !== "login") return;

  if (api.isLoggedIn()) {
    global.location.replace("dashboard.html");
    return;
  }

  var loginForm = $("login-form");
  var renewForm = $("renew-form");
  var tfaStep = $("tfa-step");
  var methodForm = $("tfa-method-form");
  var codeForm = $("tfa-code-form");
  var tenantInput = $("login-tenant");
  var pending = null;     /* password renewal: {userId, authKey, tenantId, username} */
  var tfa = null;         /* two-factor: {pending, methods, method} — memory only */
  var cooldownTimer = null;

  if (tenantInput && !tenantInput.value) tenantInput.value = api.DEFAULT_TENANT;
  var notice = $("login-notice");
  var msg = noticeFor(api.qs);
  if (notice && msg) { notice.textContent = msg; notice.hidden = false; }

  function done() { global.location.replace("dashboard.html"); }

  function resetAll() {
    tfa = null;
    pending = null;
    if (cooldownTimer) { global.clearInterval(cooldownTimer); cooldownTimer = null; }
    tfaStep.hidden = true;
    renewForm.hidden = true;
    loginForm.hidden = false;
    $("tfa-code").value = "";
    showErr("tfa-code-error", "");
    showErr("tfa-method-error", "");
    $("login-password").focus();
  }

  function startCooldown() {
    var btn = $("tfa-resend");
    var left = RESEND_COOLDOWN_S;
    btn.disabled = true;
    btn.textContent = "Resend code (" + left + " s)";
    if (cooldownTimer) global.clearInterval(cooldownTimer);
    cooldownTimer = global.setInterval(function () {
      left -= 1;
      if (left <= 0) {
        global.clearInterval(cooldownTimer);
        cooldownTimer = null;
        btn.disabled = false;
        btn.textContent = "Resend code";
      } else {
        btn.textContent = "Resend code (" + left + " s)";
      }
    }, 1000);
  }

  async function sendCode(method) {
    await api.requestOtp(tfa.pending, method.name);
    tfa.method = method;
    methodForm.hidden = true;
    codeForm.hidden = false;
    $("tfa-sent-to").textContent = "We sent a code by " + methodLabel(method).replace(/^Text message \(SMS\)/, "SMS").replace(/^E-mail/, "e-mail") + ". It expires in a few minutes.";
    $("tfa-other").hidden = tfa.methods.length < 2;
    $("tfa-code").value = "";
    showErr("tfa-code-error", "");
    $("tfa-code").focus();
    startCooldown();
  }

  function paintMethods() {
    var box = $("tfa-methods");
    box.querySelectorAll("label").forEach(function (l) { l.remove(); });
    tfa.methods.forEach(function (m, i) {
      var label = doc.createElement("label");
      label.className = "check";
      var input = doc.createElement("input");
      input.type = "radio";
      input.name = "tfa-method";
      input.value = String(i);
      if (i === 0) input.checked = true;
      label.appendChild(input);
      label.appendChild(doc.createTextNode(" " + methodLabel(m)));
      box.appendChild(label);
    });
  }

  async function beginTwoFactor(p) {
    tfa = { pending: p, methods: [], method: null };
    loginForm.hidden = true;
    renewForm.hidden = true;
    tfaStep.hidden = false;
    codeForm.hidden = true;
    methodForm.hidden = false;
    showErr("tfa-method-error", "");
    var methods = await api.twoFactorMethods(p);
    if (!methods.length) {
      tfa.methods = [];
      paintMethods();
      $("tfa-send").disabled = true;
      showErr("tfa-method-error", "Your account has no e-mail address or mobile number for sign-in codes. Ask an administrator to add one on the Users page.");
      return;
    }
    $("tfa-send").disabled = false;
    tfa.methods = methods;
    if (methods.length === 1) {
      await sendCode(methods[0]);
      return;
    }
    paintMethods();
  }

  async function afterPassword(res, username) {
    if (res.renewPassword) {
      pending = res;
      pending.username = username;
      $("login-password").value = "";
      loginForm.hidden = true;
      renewForm.hidden = false;
      $("renew-password").focus();
      return;
    }
    if (res.twoFactor) {
      $("login-password").value = "";
      await beginTwoFactor(res.pending);
      return;
    }
    done();
  }

  loginForm.addEventListener("submit", async function (e) {
    e.preventDefault();
    var tenant = tenantInput.value.trim();
    var username = $("login-username").value.trim();
    var password = $("login-password").value;
    if (!tenant || !username || !password) { showErr("login-error", "Enter tenant, username and password."); return; }
    var btn = loginForm.querySelector("button[type=submit]");
    btn.disabled = true;
    btn.textContent = "Signing in…";
    showErr("login-error", "");
    try {
      await afterPassword(await api.login(username, password, tenant), username);
    } catch (err) {
      if (!loginForm.hidden) {
        showErr("login-error", friendly(err));
      } else {
        showErr("tfa-method-error", friendly(err));
      }
      $("login-password").value = "";
    } finally {
      btn.disabled = false;
      btn.textContent = "Sign in";
    }
  });

  renewForm.addEventListener("submit", async function (e) {
    e.preventDefault();
    var p1 = $("renew-password").value;
    var p2 = $("renew-repeat").value;
    if (!p1 || p1 !== p2) { showErr("renew-error", "The two passwords must match."); return; }
    var btn = renewForm.querySelector("button[type=submit]");
    btn.disabled = true;
    showErr("renew-error", "");
    try {
      try {
        await api.changePassword(pending, p1, p2);
      } catch (err) {
        if (pending.twoFactorRequired && (err.status === 401 || err.status === 403)) {
          throw new Error("Your password has expired and this system requires a sign-in code, so Desk cannot renew it. Ask an administrator to renew your password (see the operations guide).");
        }
        throw err;
      }
      var res = await api.login(pending.username, p1, pending.tenantId);
      if (res.renewPassword) throw new Error("Fineract still requires a password change. Contact your administrator.");
      await afterPassword(res, pending.username);
    } catch (err) {
      showErr("renew-error", err.message || String(err));
      btn.disabled = false;
    } finally {
      $("renew-password").value = "";
      $("renew-repeat").value = "";
    }
  });

  methodForm.addEventListener("submit", async function (e) {
    e.preventDefault();
    if (!tfa || !tfa.methods.length) return;
    var picked = methodForm.querySelector("input[name=tfa-method]:checked");
    var method = tfa.methods[picked ? Number(picked.value) : 0];
    var btn = $("tfa-send");
    btn.disabled = true;
    showErr("tfa-method-error", "");
    try {
      await sendCode(method);
    } catch (err) {
      showErr("tfa-method-error", "The code could not be sent: " + friendly(err));
    } finally {
      btn.disabled = false;
    }
  });

  codeForm.addEventListener("submit", async function (e) {
    e.preventDefault();
    if (!tfa) return;
    var btn = $("tfa-verify");
    btn.disabled = true;
    showErr("tfa-code-error", "");
    try {
      await api.verifyOtp(tfa.pending, $("tfa-code").value);
      tfa = null;
      done();
    } catch (err) {
      showErr("tfa-code-error", err.message || String(err));
      $("tfa-code").select();
    } finally {
      btn.disabled = false;
    }
  });

  $("tfa-code").addEventListener("input", function () {
    var el = $("tfa-code");
    var clean = el.value.replace(/[^0-9A-Za-z]/g, "");
    if (clean !== el.value) el.value = clean;
  });

  $("tfa-resend").addEventListener("click", async function () {
    if (!tfa || !tfa.method) return;
    showErr("tfa-code-error", "");
    try {
      await sendCode(tfa.method);
      api.toast("A new code is on its way.", "success");
    } catch (err) {
      showErr("tfa-code-error", "The code could not be sent: " + friendly(err));
    }
  });

  $("tfa-other").addEventListener("click", function () {
    if (!tfa) return;
    codeForm.hidden = true;
    methodForm.hidden = false;
    paintMethods();
  });

  $("tfa-cancel").addEventListener("click", resetAll);
})(window);
