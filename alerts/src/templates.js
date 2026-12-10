"use strict";

/**
 * Seeded event types. WhatsApp template names must be created and
 * approved in the LipeChat portal before whatsappEnabled is turned on.
 * Placeholder order is the LipeChat body {{1}}, {{2}}, ... order.
 *
 * Tokens are whitelisted per type (FIELDS). There is deliberately no
 * token for an activation code or a PIN: the service never receives one.
 * [[ ... ]] is an optional section, dropped when any token in it is empty.
 */
const MONEY_FIELDS = ["amount", "account", "balance", "reference", "date", "memberName", "branch"];
const NOTICE_FIELDS = ["memberName", "date", "branch"];
const REF_NOTICE_FIELDS = ["memberName", "reference", "date", "branch"];
const PAYMENT_FIELDS = ["amount", "account", "reference", "date", "memberName", "branch"];

const FIELDS = {
  deposit: MONEY_FIELDS,
  withdrawal: MONEY_FIELDS,
  loan_disburse: MONEY_FIELDS,
  loan_repay: MONEY_FIELDS,
  transfer: MONEY_FIELDS,
  pin: NOTICE_FIELDS,
  activation: NOTICE_FIELDS,
  mobile_blocked: NOTICE_FIELDS,
  /* Zera Covenant Scheme lifecycle (member gateway, registration module) */
  registration_received: REF_NOTICE_FIELDS,
  registration_approved: REF_NOTICE_FIELDS,
  registration_rejected: NOTICE_FIELDS,
  member_suspended: NOTICE_FIELDS,
  member_reactivated: NOTICE_FIELDS,
  /* payments and fees */
  payment_received: PAYMENT_FIELDS,
  payment_failed: PAYMENT_FIELDS,
  subscription_due: PAYMENT_FIELDS,
  subscription_overdue: PAYMENT_FIELDS,
  /* savings */
  savings_reminder: PAYMENT_FIELDS,
  contribution_missed: PAYMENT_FIELDS,
  goal_reached: PAYMENT_FIELDS,
  /* institutions and children */
  signatory_approval_needed: PAYMENT_FIELDS,
  child_adult_notice: NOTICE_FIELDS,
  /* content */
  announcement: ["memberName", "headline", "date", "branch"],
  support_reply: REF_NOTICE_FIELDS,
  /* operations (monitor service -> on-call phone) */
  ops_alert: ["headline", "date"]
};

const TYPES = Object.keys(FIELDS);

/* Old seeded bodies that a store from an earlier release may still hold. */
const LEGACY_BODIES = {
  activation: "Phaneroo SACCO: savings account {{account}} is now active.",
  pin: "Phaneroo SACCO: the mobile banking PIN lock for member {{memberId}} was cleared at your branch. If this was not you, contact the SACCO."
};

function money(type, label, sms, wa) {
  return {
    type: type,
    label: label,
    smsEnabled: true,
    whatsappEnabled: false,
    smsBody: sms,
    whatsappTemplateName: wa,
    whatsappLanguageCode: "en",
    whatsappPlaceholders: ["amount", "account", "balance", "reference"]
  };
}

function notice(type, label, sms, wa) {
  return {
    type: type,
    label: label,
    smsEnabled: true,
    whatsappEnabled: false,
    smsBody: sms,
    whatsappTemplateName: wa,
    whatsappLanguageCode: "en",
    whatsappPlaceholders: ["branch"]
  };
}

function scheme(type, label, sms, placeholders) {
  return {
    type: type,
    label: label,
    smsEnabled: true,
    whatsappEnabled: false,
    smsBody: sms,
    whatsappTemplateName: "zcs_" + type,
    whatsappLanguageCode: "en",
    whatsappPlaceholders: placeholders
  };
}

function defaultTemplates() {
  return [
    money("deposit", "Savings deposit",
      "Phaneroo SACCO: {{amount}} deposited to account {{account}}[[ on {{date}}]].[[ Available balance {{balance}}.]][[ Ref {{reference}}.]]",
      "sacco_deposit"),
    money("withdrawal", "Savings withdrawal",
      "Phaneroo SACCO: {{amount}} withdrawn from account {{account}}[[ on {{date}}]].[[ Available balance {{balance}}.]][[ Ref {{reference}}.]]",
      "sacco_withdrawal"),
    money("loan_disburse", "Loan disbursement",
      "Phaneroo SACCO: loan {{account}} disbursed {{amount}}[[ on {{date}}]].[[ Loan balance {{balance}}.]][[ Ref {{reference}}.]]",
      "sacco_loan_disburse"),
    money("loan_repay", "Loan repayment",
      "Phaneroo SACCO: {{amount}} received for loan {{account}}[[ on {{date}}]].[[ Loan balance {{balance}}.]][[ Ref {{reference}}.]]",
      "sacco_loan_repay"),
    money("transfer", "Account transfer",
      "Phaneroo SACCO: {{amount}} transferred from account {{account}}[[ on {{date}}]].[[ Available balance {{balance}}.]][[ Ref {{reference}}.]]",
      "sacco_transfer"),
    notice("pin", "Mobile PIN reset or unlock",
      "Phaneroo SACCO: your mobile banking PIN was reset or unlocked. If this wasn't you, call {{branch}} now.",
      "sacco_pin"),
    notice("activation", "Mobile banking activated on a new phone",
      "Phaneroo SACCO: mobile banking was activated on a new phone. If this wasn't you, call {{branch}} now.",
      "sacco_activation"),
    notice("mobile_blocked", "Mobile banking blocked",
      "Phaneroo SACCO: mobile banking on your account has been blocked. If this wasn't you, call {{branch}} now.",
      "sacco_mobile_blocked"),
    scheme("registration_received", "Membership application received",
      "Zera Scheme: [[{{memberName}}, ]]we have received your membership application[[ (ref {{reference}})]]. We will let you know when it has been reviewed.",
      ["reference"]),
    scheme("registration_approved", "Membership approved",
      "Zera Scheme: [[welcome {{memberName}}! ]]Your membership is approved.[[ Your membership number is {{reference}}.]] Sign in to the app to pay your joining fee and buy your shares.",
      ["reference"]),
    scheme("registration_rejected", "Membership application not approved",
      "Zera Scheme: [[{{memberName}}, ]]your membership application was not approved. For details call {{branch}}.",
      ["branch"]),
    scheme("member_suspended", "Membership suspended",
      "Zera Scheme: your membership has been suspended. You cannot sign in or make payments until it is reactivated. Call {{branch}} for help.",
      ["branch"]),
    scheme("member_reactivated", "Membership reactivated",
      "Zera Scheme: [[{{memberName}}, ]]your membership has been reactivated. You can sign in to the member app again.",
      ["branch"]),
    scheme("payment_received", "Payment received",
      "Zera Scheme: payment of {{amount}} received[[ on {{date}}]].[[ Ref {{reference}}.]] Thank you.",
      ["amount", "reference"]),
    scheme("payment_failed", "Payment failed",
      "Zera Scheme: your payment of {{amount}}[[ (ref {{reference}})]] did not go through and has not been credited. Try again in the app or call {{branch}}.",
      ["amount", "reference", "branch"]),
    scheme("subscription_due", "Annual subscription due",
      "Zera Scheme: your annual subscription of {{amount}} is due[[ on {{date}}]]. Pay in the member app[[ using ref {{reference}}]].",
      ["amount", "date"]),
    scheme("subscription_overdue", "Annual subscription overdue",
      "Zera Scheme: your annual subscription of {{amount}} is overdue[[ since {{date}}]]. Please pay in the member app to keep your membership in good standing.",
      ["amount", "date"]),
    scheme("savings_reminder", "Monthly savings reminder",
      "Zera Scheme: [[{{memberName}}, ]]a reminder to make your monthly savings contribution[[ of at least {{amount}}]][[ by {{date}}]].",
      ["amount", "date"]),
    scheme("contribution_missed", "Monthly contribution missed",
      "Zera Scheme: we did not receive your monthly savings contribution[[ of {{amount}}]][[ due {{date}}]]. Please save in the member app.",
      ["amount", "date"]),
    scheme("goal_reached", "Savings goal reached",
      "Zera Scheme: congratulations[[ {{memberName}}]]! Your savings[[ in account {{account}}]] have reached your goal[[ of {{amount}}]].",
      ["amount"]),
    scheme("signatory_approval_needed", "Signatory approval needed",
      "Zera Scheme: a transaction[[ of {{amount}}]][[ for {{memberName}}]] is waiting for your approval as a signatory.[[ Ref {{reference}}.]] Open the member app to approve or decline.",
      ["amount", "reference"]),
    scheme("child_adult_notice", "Child account reaching adult age",
      "Zera Scheme: [[{{memberName}}'s ]]child account reaches adult age[[ on {{date}}]]. Call {{branch}} to convert it to a full membership.",
      ["date", "branch"]),
    scheme("announcement", "Announcement",
      "Zera Scheme: [[{{headline}} ]]Open the member app for the full announcement.",
      ["headline"]),
    scheme("support_reply", "Support enquiry reply",
      "Zera Scheme: there is a new reply to your enquiry[[ {{reference}}]]. Open the member app to read it.",
      ["reference"]),
    scheme("ops_alert", "Operations alert (on-call)",
      "Zera ops: {{headline}}",
      ["headline"])
  ];
}

module.exports = { defaultTemplates, FIELDS, TYPES, LEGACY_BODIES };
