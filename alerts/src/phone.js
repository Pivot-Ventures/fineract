"use strict";

const UG_MOBILE = /^256[37]\d{8}$/;

function reject(message) {
  const err = new Error(message || "phone must be a Ugandan mobile number");
  err.status = 400;
  return err;
}

/**
 * Ugandan mobiles only: returns +256 followed by [37] and 8 digits.
 * Accepts 07XXXXXXXX, 7XXXXXXXX, 2567XXXXXXXX, +2567XXXXXXXX,
 * 25607XXXXXXXX (the trunk 0 after 256 is dropped), with spaces or dashes.
 * extraPrefixes (E.164, e.g. "+2547") admits other numbers only when they
 * are written in full international form. Everything else throws 400.
 */
function normalizePhone(raw, extraPrefixes) {
  const text = String(raw == null ? "" : raw).trim();
  let compact = text.replace(/[\s().-]/g, "");
  let international = false;
  if (compact.startsWith("+")) { international = true; compact = compact.slice(1); }
  else if (compact.startsWith("00")) { international = true; compact = compact.slice(2); }
  if (!/^\d{9,15}$/.test(compact)) throw reject();
  let digits = compact;
  if (!international && digits.length === 10 && digits.startsWith("0")) digits = "256" + digits.slice(1);
  else if (!international && digits.length === 9) digits = "256" + digits;
  else if (digits.length === 13 && digits.startsWith("2560")) digits = "256" + digits.slice(4);
  if (UG_MOBILE.test(digits)) return "+" + digits;
  const extra = (extraPrefixes || []).filter(function (prefix) {
    return international && ("+" + compact).startsWith(prefix);
  });
  if (extra.length && compact.length >= 10 && compact.length <= 15) return "+" + compact;
  throw reject();
}

/* ISO 3166 alpha-2 -> E.164 calling code, for ALERTS_OTP_COUNTRIES. "US" (+1) also admits Canada and the Caribbean. */
const CALLING_CODES = {
  UG: "256", KE: "254", TZ: "255", RW: "250", BI: "257", SS: "211", CD: "243", ET: "251", SO: "252",
  NG: "234", GH: "233", ZA: "27", ZM: "260", ZW: "263", MW: "265", GB: "44", IE: "353", US: "1", CA: "1",
  AE: "971", SA: "966", QA: "974", IN: "91", CN: "86", DE: "49", FR: "33", NL: "31", SE: "46", NO: "47",
  DK: "45", AU: "61", NZ: "64", BE: "32", CH: "41", IT: "39", ES: "34"
};

/**
 * OTP destinations only (foreign nationals register too): a Ugandan mobile in any accepted form,
 * or a number in full international form (+ or 00) whose calling code belongs to an allowed country.
 * Returns E.164 (+...) or throws 400.
 */
function normalizeOtpPhone(raw, countries) {
  const allowed = (countries || []).filter(function (iso) { return CALLING_CODES[iso]; });
  if (allowed.indexOf("UG") >= 0) {
    try { return normalizePhone(raw, []); } catch (err) { /* not Ugandan: try the others */ }
  }
  let compact = String(raw == null ? "" : raw).trim().replace(/[\s().-]/g, "");
  if (compact.startsWith("+")) compact = compact.slice(1);
  else if (compact.startsWith("00")) compact = compact.slice(2);
  else throw reject("phone must be a Ugandan mobile or a number in international (+) form from an allowed country");
  if (!/^\d{8,15}$/.test(compact)) throw reject("phone must be a valid E.164 number");
  const ok = allowed.some(function (iso) {
    const code = CALLING_CODES[iso];
    return iso !== "UG" && compact.startsWith(code) && compact.length - code.length >= 6;
  });
  if (!ok) throw reject("phone country is not allowed for verification codes");
  return "+" + compact;
}

/* +256772123456 -> +2567****456 */
function maskPhone(phone) {
  const text = String(phone || "");
  if (!text) return "";
  const digits = text.replace(/\D/g, "");
  if (digits.length < 7) return "****";
  return (text.startsWith("+") ? "+" : "") + digits.slice(0, 4) + "****" + digits.slice(-3);
}

/* Masks anything that looks like a phone number inside free text. */
function maskDigits(text) {
  return String(text || "").replace(/\+?\d[\d\s-]{7,16}\d/g, function (found) {
    return maskPhone(found);
  });
}

module.exports = { normalizePhone, normalizeOtpPhone, maskPhone, maskDigits, CALLING_CODES };
