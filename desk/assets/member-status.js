/* Pivot SACCO Desk — Zera membership status card on client-detail.html (suspend / reactivate).
 * Data comes from the member gateway (/mobile/api/v1/admin/members/{id}/membership), which re-checks the staff
 * credentials and permission on every call and audits views and changes. Built with textContent only. */
(function () {
  "use strict";
  var api = window.FineractAPI;
  var card = document.getElementById("member-status");
  var clientId = api && api.qs("id");
  if (!card || !clientId || !api.can("READ_CLIENT")) return;

  var GATEWAY = "/mobile/api/v1/admin/members/" + encodeURIComponent(clientId);
  var canDecide = api.can(["ACTIVATE_CLIENT", "ACTIVATE_CLIENT_CHECKER"]);
  var LABELS = {
    pending: ["Application pending", "amber"],
    verified: ["ID verified", "amber"],
    active: ["Active member", "green"],
    suspended: ["Suspended", "red"],
    rejected: ["Rejected", "red"]
  };

  function make(tag, text, cls) {
    var n = document.createElement(tag);
    if (text !== undefined && text !== null) n.textContent = String(text);
    if (cls) n.className = cls;
    return n;
  }

  function when(ts) {
    return ts ? new Date(ts * 1000).toLocaleString("en-UG", { timeZone: "Africa/Kampala", dateStyle: "medium", timeStyle: "short" }) : "—";
  }

  async function call(method, suffix, body) {
    var sess = api.getSession() || {};
    var headers = { Accept: "application/json", "X-Staff-Authorization": "Basic " + sess.base64EncodedAuthenticationKey };
    if (body) headers["Content-Type"] = "application/json";
    var res;
    try {
      res = await fetch(GATEWAY + suffix, { method: method, headers: headers, body: body ? JSON.stringify(body) : undefined, credentials: "same-origin" });
    } catch (e) {
      throw new Error("Cannot reach the member gateway.");
    }
    var data = null;
    try { data = await res.json(); } catch (e) { /* empty */ }
    if (!res.ok) throw new Error((data && data.message) || ("Member gateway returned HTTP " + res.status));
    return data;
  }

  function render(st) {
    while (card.firstChild) card.removeChild(card.firstChild);
    var label = LABELS[st.status] || [st.status, "gray"];
    var head = make("div", null, "card-h");
    head.appendChild(make("h2", "Scheme membership"));
    head.appendChild(document.createTextNode(" "));
    head.appendChild(make("span", label[0], "chip " + label[1]));
    card.appendChild(head);

    var b = make("div", null, "card-b");
    if (st.reason) b.appendChild(make("p", "Reason: " + st.reason + " (" + (st.changedBy || "—") + ", " + when(st.changedAt) + ")", "text-muted"));
    if (st.applicationId) {
      var p = make("p", null, "small-note");
      p.appendChild(document.createTextNode("Application: "));
      var a = make("a", st.applicationId);
      a.href = "applications.html#" + st.applicationId;
      p.appendChild(a);
      b.appendChild(p);
    }
    if ((st.history || []).length) {
      var ul = make("ul", null, "small-note");
      st.history.slice(0, 5).forEach(function (h) {
        ul.appendChild(make("li", when(h.at) + " — " + h.status + " by " + h.actor + (h.reason ? ": " + h.reason : "")));
      });
      b.appendChild(ul);
    }
    if (canDecide && (st.status === "active" || st.status === "suspended")) {
      var group = make("div", null, "btn-group mt-10");
      var suspend = st.status === "active";
      var btn = make("button", suspend ? "Suspend membership" : "Reactivate membership", "btn btn-sm " + (suspend ? "btn-ghost" : "btn-amber"));
      btn.type = "button";
      btn.addEventListener("click", function () { change(suspend ? "suspend" : "reactivate"); });
      group.appendChild(btn);
      b.appendChild(group);
    }
    card.appendChild(b);
  }

  function change(action) {
    var suspend = action === "suspend";
    api.openDialog({
      title: suspend ? "Suspend membership" : "Reactivate membership",
      message: suspend
        ? "The member is signed out of the app and cannot sign in until reactivated. They receive an SMS."
        : "The member can sign in to the app again.",
      fields: [{ key: "reason", label: "Reason", type: "textarea", required: true }],
      submitLabel: suspend ? "Suspend" : "Reactivate",
      validate: function (v) { return String(v.reason || "").trim().length < 3 ? "Give a reason." : ""; },
      confirm: function (v) {
        return { title: (suspend ? "Suspend" : "Reactivate") + " this member?", lines: [["Reason", v.reason]],
          confirmLabel: suspend ? "Suspend member" : "Reactivate member" };
      },
      onSubmit: function (v) { return call("POST", "/" + action, { reason: v.reason }); }
    }).then(function (r) {
      if (!r) return;
      var w = r.warnings || [];
      api.toast((suspend ? "Membership suspended." : "Membership reactivated.") + (w.length ? " Notes: " + w.join("; ") : ""), w.length ? "warning" : "success");
      render(r);
    });
  }

  call("GET", "/membership").then(function (st) {
    card.hidden = false;
    render(st);
  }).catch(function () { /* gateway not deployed or no access: keep the card hidden */ });
})();
