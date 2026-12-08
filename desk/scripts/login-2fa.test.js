"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { load, response } = require("./lib/sandbox");

function setup(routes) {
  const calls = [];
  let handler = routes;
  const sb = load(["api.js"], {
    fetch: (url, opts) => {
      opts = opts || {};
      calls.push({ url: String(url), opts });
      return Promise.resolve(handler(String(url), opts));
    }
  });
  return { sb, api: sb.FineractAPI, calls, set: (h) => { handler = h; } };
}

const AUTH = { authenticated: true, username: "anna", userId: 7, officeId: 1, officeName: "HQ",
  base64EncodedAuthenticationKey: "YW5uYTpwdw==", permissions: ["READ_CLIENT"] };

test("login without 2FA stores the session", async () => {
  const { api, sb } = setup(() => response(200, AUTH));
  const res = await api.login("anna", "pw", "default");
  assert.equal(res.session.username, "anna");
  assert.ok(sb.sessionStorage.getItem("pivot_fineract_session"));
});

test("login with 2FA returns a pending sign-in and stores nothing", async () => {
  const { api, sb } = setup(() => response(200, Object.assign({}, AUTH, { isTwoFactorAuthenticationRequired: true })));
  const res = await api.login("anna", "pw", "default");
  assert.equal(res.twoFactor, true);
  assert.equal(res.pending.authKey, "YW5uYTpwdw==");
  assert.equal(res.pending.userId, 7);
  assert.equal(sb.sessionStorage.getItem("pivot_fineract_session"), null);
});

test("2FA methods, request and verify store the token; later calls send it", async () => {
  const validTo = new Date(Date.now() + 3600e3).toISOString();
  const t = setup((url) => {
    if (url.endsWith("/authentication")) return response(200, Object.assign({}, AUTH, { isTwoFactorAuthenticationRequired: true }));
    if (url.endsWith("/twofactor")) return response(200, [{ name: "email", target: "a***@zera.ug" }]);
    if (url.indexOf("/twofactor?deliveryMethod=email") >= 0) return response(200, { deliveryMethod: { name: "email" } });
    if (url.indexOf("/twofactor/validate?token=123456") >= 0) return response(200, { token: "TFA-1", validFrom: new Date().toISOString(), validTo });
    if (url.indexOf("/twofactor/validate") >= 0) return response(400, { errors: [{ defaultUserMessage: "invalid" }] });
    return response(200, []);
  });
  const { api, calls, sb } = t;
  const { pending } = await api.login("anna", "pw", "default");
  const methods = await api.twoFactorMethods(pending);
  assert.equal(methods[0].name, "email");
  const getCall = calls[calls.length - 1];
  assert.equal(getCall.opts.headers.Authorization, "Basic YW5uYTpwdw==");
  assert.equal(getCall.opts.headers["Fineract-Platform-TFA-Token"], undefined);
  await api.requestOtp(pending, "email");
  assert.equal(calls[calls.length - 1].opts.method, "POST");
  await assert.rejects(api.verifyOtp(pending, "999999"), /wrong or has expired/);
  assert.equal(sb.sessionStorage.getItem("pivot_fineract_session"), null);
  const { session } = await api.verifyOtp(pending, " 123 456 ");
  assert.equal(session.tfaToken, "TFA-1");
  assert.equal(session.tfaValidToMs, Date.parse(validTo));
  assert.ok(api.isLoggedIn());
  const remaining = api.tfaRemainingMs();
  assert.ok(remaining > 49 * 60e3 && remaining <= 50 * 60e3, String(remaining));
  await api.get("/clients");
  const last = calls[calls.length - 1];
  assert.equal(last.opts.headers["Fineract-Platform-TFA-Token"], "TFA-1");
  assert.equal(last.opts.headers.Authorization, "Basic YW5uYTpwdw==");
});

test("a token inside the 10-minute margin ends the session", async () => {
  const { api, sb } = setup(() => response(200, {}));
  sb.sessionStorage.setItem("pivot_fineract_session", JSON.stringify({
    base64EncodedAuthenticationKey: "k", loggedInAtMs: Date.now(), tfaToken: "T", tfaValidToMs: Date.now() + 9 * 60e3 }));
  assert.equal(api.isLoggedIn(), false);
  sb.sessionStorage.setItem("pivot_fineract_session", JSON.stringify({
    base64EncodedAuthenticationKey: "k", loggedInAtMs: Date.now(), tfaToken: "T", tfaValidToMs: Date.now() + 30 * 60e3 }));
  assert.equal(api.isLoggedIn(), true);
});

test("fetch wrapper adds TFA headers only to same-origin Fineract / staff calls", async () => {
  const { sb, calls } = setup(() => response(200, {}));
  sb.sessionStorage.setItem("pivot_fineract_session", JSON.stringify({
    base64EncodedAuthenticationKey: "k", loggedInAtMs: Date.now(), tfaToken: "T", tfaValidToMs: Date.now() + 3600e3 }));
  await sb.fetch("/fineract-provider/api/v1/clients/1/images", { headers: { Authorization: "Basic k" } });
  assert.equal(calls.at(-1).opts.headers["Fineract-Platform-TFA-Token"], "T");
  await sb.fetch("/mobile/api/v1/admin/members/1", { headers: { "X-Staff-Authorization": "Basic k" } });
  assert.equal(calls.at(-1).opts.headers["X-Staff-TFA-Token"], "T");
  assert.equal(calls.at(-1).opts.headers["Fineract-Platform-TFA-Token"], undefined);
  await sb.fetch("https://evil.example/fineract-provider/api/v1/x", { headers: { Authorization: "Basic k", "X-Staff-Authorization": "Basic k" } });
  assert.equal(calls.at(-1).opts.headers["Fineract-Platform-TFA-Token"], undefined);
  assert.equal(calls.at(-1).opts.headers["X-Staff-TFA-Token"], undefined);
  await sb.fetch("/assets/brand.json", {});
  assert.equal(calls.at(-1).opts.headers, undefined);
  await sb.fetch("/fineract-provider/api/v1/x", { headers: { Authorization: "Basic k", "fineract-platform-tfa-token": "mine" } });
  assert.equal(calls.at(-1).opts.headers["Fineract-Platform-TFA-Token"], undefined);
});

test("logout invalidates the token with the TFA header, then clears the session", async () => {
  const { api, sb, calls } = setup(() => response(200, {}));
  sb.sessionStorage.setItem("pivot_fineract_session", JSON.stringify({
    tenantId: "default", base64EncodedAuthenticationKey: "k", loggedInAtMs: Date.now(), tfaToken: "T", tfaValidToMs: Date.now() + 3600e3 }));
  api.logout();
  const call = calls.find((c) => c.url.endsWith("/twofactor/invalidate"));
  assert.ok(call);
  assert.equal(call.opts.method, "POST");
  assert.deepEqual(JSON.parse(call.opts.body), { token: "T" });
  assert.equal(call.opts.headers["Fineract-Platform-TFA-Token"], "T");
  assert.equal(sb.sessionStorage.getItem("pivot_fineract_session"), null);
});

test("password renewal is reported before 2FA", async () => {
  const { api } = setup(() => response(403, Object.assign({}, AUTH, { shouldRenewPassword: true, isTwoFactorAuthenticationRequired: true })));
  const res = await api.login("anna", "pw", "default");
  assert.equal(res.renewPassword, true);
  assert.equal(res.twoFactorRequired, true);
});

test("gateway helper sends staff headers, parses errors, csv guards formulas", async () => {
  const { api, sb, calls, set } = setup(() => response(200, { items: [] }));
  sb.sessionStorage.setItem("pivot_fineract_session", JSON.stringify({
    base64EncodedAuthenticationKey: "k", loggedInAtMs: Date.now(), tfaToken: "T", tfaValidToMs: Date.now() + 3600e3 }));
  const data = await api.gateway("POST", "/v1/admin/content", { title: "x" });
  assert.deepEqual(JSON.parse(JSON.stringify(data)), { items: [] });
  const c = calls.at(-1);
  assert.equal(c.url, "/mobile/api/v1/admin/content");
  assert.equal(c.opts.headers["X-Staff-Authorization"], "Basic k");
  assert.equal(c.opts.headers["X-Staff-TFA-Token"], "T");
  assert.equal(c.opts.headers["Content-Type"], "application/json");
  set(() => response(422, { code: "bad", message: "Title is required." }));
  await assert.rejects(api.gateway("POST", "/v1/admin/content", {}), (e) => e.message === "Title is required." && e.status === 422 && e.code === "bad");
  assert.equal(api.csvCell("=SUM(A1)"), "'=SUM(A1)");
  assert.equal(api.csvCell("-5"), "'-5");
  assert.equal(api.csvCell(-5), "-5");
  assert.equal(api.csvCell('a "b", c'), '"a ""b"", c"');
  assert.equal(api.toCsv(["A", "B"], [[1, null], ["@x", "y\nz"]]), "A,B\r\n1,\r\n'@x,\"y\nz\"\r\n");
});
