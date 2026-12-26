# IT Policy: Information Security, Passwords, and Incident Response

**Document ID:** IT-POL-002  
**Effective Date:** January 1, 2026  
**Owner:** IT Security (InfoSec)

## 1. Password & Authentication Standards
- Minimum password length: **14 characters** (passphrases strongly recommended).
- Passwords must be unique and stored in the company **1Password Enterprise** vault.
- **Multi-Factor Authentication (MFA)** is mandatory for SSO (Okta), email, VPN, GitHub, and cloud consoles. Hardware security keys (**YubiKey 5C NFC**) are mandatory for Engineering, DevOps, and IT Security staff.
- Passwords do not expire on a fixed 90-day timer unless compromise is suspected; instead, leaked-credential monitoring triggers immediate forced resets.

## 2. Password Reset Procedure
- Self-service SSO reset: visit the Okta recovery portal and verify with your backup MFA method or hardware key.
- Lost MFA device or locked account: open a **High** priority IT ticket and complete live video identity verification with IT Security using photo ID. IT will never ask for your password over Slack, email, or phone.

## 3. Data Classification & PII Handling
- **Confidential / PII** includes Social Security Numbers (SSNs), government IDs, bank account details, personal phone numbers, home addresses, and exact compensation/salary figures.
- Never paste unredacted PII, API keys, or production secrets into public AI tools, external chats, or helpdesk ticket descriptions.
- The HR/IT helpdesk agent must automatically **redact PII** before displaying or logging responses and must refuse to disclose employee salaries or full SSNs.

## 4. Lost or Stolen Devices
Report a lost or stolen laptop, phone, or YubiKey to IT Security **within 1 hour** of discovery (create a **Critical** priority ticket or call the 24/7 security hotline). IT will immediately initiate remote lock, session revocation, and MDM wipe.

## 5. Phishing & Suspicious Activity
Forward suspicious emails using the **"Report Phish"** button in Gmail/Outlook. Do not click links, download attachments, or reply to suspected phishing senders.
