# Zera Covenant Scheme platform — data protection

Applies Uganda's **Data Protection and Privacy Act, 2019** (DPPA) and the **Data Protection and Privacy
Regulations, 2021** to the platform (scope §7 "Data protection", §7.2). The Scheme is the *data controller*;
the platform operator and the providers in §7 are *processors*. Section references below are a working guide
for the Scheme's Data Protection Officer — **items marked ⚖ need confirmation by the Scheme's legal adviser.**

## 1. Obligations and how the platform meets them

| Obligation | Platform measure | Owner |
|---|---|---|
| Register as a data collector/processor/controller with the Personal Data Protection Office (PDPO, NITA-U) and renew ⚖ | — (administrative) | Scheme |
| Designate a Data Protection Officer ⚖ | — | Scheme |
| Lawful basis and consent (DPPA s.7) | Registration records the terms version and accepted-at time (`m_member_profile`); notification channels beyond transaction alerts are opt-in (member notification preferences) | Registration, Engagement |
| Children's data needs parental/guardian consent (DPPA s.8) | Child accounts are opened only through a linked guardian (`m_guardian_link`); guardian receives notices | Institutions & children |
| Purpose limitation and minimisation (DPPA s.3, s.10–11) | Only fields required by the membership rules are collected; content analytics are counts only (read receipts per member are used for "unread" badges) | All |
| Accuracy (DPPA s.16) | Members see and request correction of details in the app; staff edits are audited | Registration |
| Retention (DPPA s.18) | Schedule in §3 | Scheme / ops |
| Security safeguards (DPPA s.20) | TLS everywhere, LUKS disk encryption, age-encrypted backups (key off-server), staff MFA, role-based permissions, PIN hashing (scrypt), device binding, masked logs, audit trails; see `operations.md` | Ops |
| Processors bound by contract (DPPA s.21) | Processor list §6 | Scheme |
| Breach notification "immediately" to the PDPO and to affected people ⚖ (DPPA s.23; Regulations set the form and timing) | Procedure §5 | DPO |
| Data subject rights: access, correction, objection, erasure where lawful (DPPA s.24–28) | Procedure §4; respond **without undue delay** (target 30 days ⚖) | DPO |
| Transfers outside Uganda only with adequate protection or consent (DPPA s.19) ⚖ | §6: push (Google FCM), e-mail and cloud hosting may process data abroad; minimise payloads (no balances or IDs in push text) | Scheme |

## 2. Personal data inventory

| Store | Data | Purpose | Access |
|---|---|---|---|
| Fineract `m_client` | name, DOB, gender, phone, e-mail, address, member/account numbers, office | membership register | staff by role (`READ_CLIENT`) |
| Fineract `m_member_profile` | nationality, residential address, Phaneroo membership no/branch, referral source, terms version + accepted-at | eligibility, consent evidence, referral analytics (counts only) | staff by role; gateway service user (`READ_m_member_profile`) |
| Fineract `m_member_status` | status, reason, who, when | suspension/lifecycle | staff |
| Fineract `m_guardian_link`, `m_institution_profile`, `m_signatory`, `m_beneficial_owner` | guardian–child links, institution details, signatories and beneficial owners (names, IDs) | children's and institutional accounts, KYC | staff |
| Fineract documents/photos (`content` volume) | ID documents, photos, certificates | KYC, member card photo | staff; member's own photo via gateway |
| Fineract accounts, transactions, GL | savings, shares, fees, payments | financial records | staff by role |
| Fineract `m_appuser`, command log | staff usernames, e-mails, actions with before/after JSON | MFA, audit | admins, `READ_AUDIT` |
| Gateway `members`, `sessions`, `activation_codes` | member no, PIN hash, device hash/name, login times | member sign-in | gateway only |
| Gateway `payments_intents` | payer phone/e-mail (`payer_ref`, masked in API), amounts, provider refs | payments, receipts, reconciliation | member (own), staff |
| Gateway `audit` | staff/member actions, client id, IP | security, accountability | `READ_AUDIT` |
| Gateway `content_reads` | which member read which announcement, when | unread badges | gateway |
| Gateway `engagement_push_tokens` | device push token, platform | push notifications | gateway |
| Gateway `engagement_prefs` | notification channel choices | consent for non-essential messages | member, gateway |
| Gateway `engagement_goals` | savings goal names, targets | savings goals | member |
| Gateway `engagement_enquiries`, `engagement_messages`, `engagement_attachments` | support messages and attachments (may include IDs/screenshots) | member support | member (own), staff `READ_CLIENT` |
| Gateway `statements_documents` | reference, client id, hash of each statement/receipt issued | document verification | staff |
| Alerts service delivery log | phone (masked in logs), template type, status | SMS/WhatsApp delivery evidence, send caps | admins |
| Backups | all of the above, encrypted with age | recovery | key custodians only |
| Logs | request metadata; phone numbers/IDs masked | operations | server admins |

## 3. Retention schedule ⚖

| Data | Keep | Then |
|---|---|---|
| Membership and financial records (Fineract) | life of membership + **10 years** (SACCO/tax record-keeping) | anonymise or archive offline |
| KYC documents | membership + 10 years | delete |
| Rejected applications | 2 years | delete |
| Member sessions / activation codes | expire automatically (minutes/hours) | purged |
| Push tokens | until logout/uninstall or 90 days unused | delete |
| Support enquiries and attachments | 3 years after closure | delete attachments, keep summary |
| Announcement read receipts | 1 year | delete |
| Gateway and Fineract audit trails | 10 years | archive |
| Alerts delivery log | 2 years | delete |
| Backups | 30 days local; 30 daily + 12 monthly off-site | expire |
| Logs | 5 × 50 MB rotation per service (days–weeks) | overwritten |

## 4. Data subject requests (access, correction, objection, deletion)
1. Log the request (date, member, channel) — the support inbox can be used; verify identity (in person
   or by the registered phone + member number).
2. **Access / export:** Desk → member → print member statement and client details; plus the gateway data
   (enquiries, goals, preferences, payment intents) exported by an administrator from `gateway.sqlite3`
   filtered by `client_id`, and Fineract datatable rows for the client. Deliver securely (in person or
   encrypted e-mail).
3. **Correction:** staff edit in Desk (audited); the member is informed.
4. **Objection to marketing / non-essential messages:** member switches channels off in the app
   (notification preferences) or staff record it; transaction and security alerts continue (contract/legal basis).
5. **Deletion:** financial records must be kept (§3); remove non-required data (goals, enquiries, push tokens,
   optional profile fields) and record why other data is retained.
6. Respond without undue delay (target 30 days ⚖) and keep the request log for 3 years.

## 5. Breach procedure
1. Anyone who suspects a breach tells the DPO and the platform operator at once.
2. Contain (disable accounts, rotate keys, isolate the server) — `operations.md` §7.
3. Assess within 24 h: what data, how many members, likely harm.
4. Notify the PDPO **immediately** after determination ⚖ (DPPA s.23 — use the Regulations' form), and affected
   members by SMS/e-mail with what happened, what data, what they should do, and contact details.
5. Record the breach (facts, effects, actions) in the breach register even if not notifiable; review within 30 days.

## 6. Processors and transfers ⚖

| Processor | Data | Location |
|---|---|---|
| Hosting provider | everything (encrypted disks) | per contract — prefer Uganda/East Africa |
| Mobile-money/bank/card providers (MTN, Airtel, banks, card PSP) | payer phone/account, amount, reference | Uganda / provider |
| Africa's Talking (SMS), LipeChat (WhatsApp) | phone, message text | Kenya/Uganda and provider clouds |
| Google Firebase Cloud Messaging (push) | push token, notification title/body | outside Uganda — keep texts free of balances and IDs |
| E-mail provider (SMTP) | e-mail address, message | per provider |
| Off-site backup storage | ciphertext only (age) | per provider |

## 7. Access control summary
Staff access is by Fineract role permissions (Desk → Roles). Administrators sign in with MFA. The audit trail
(Desk → Audit trail) needs `READ_AUDIT` and shows both the Fineract command log and the gateway audit table.
Every staff view or change of member data in gateway modules is written to the gateway audit table.
