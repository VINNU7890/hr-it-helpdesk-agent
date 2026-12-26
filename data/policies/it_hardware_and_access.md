# IT Policy: Hardware Lifecycle, Software Access, and Support SLAs

**Document ID:** IT-POL-001  
**Effective Date:** January 1, 2026  
**Owner:** IT Infrastructure & Helpdesk

## 1. Laptop Refresh & Hardware Standards
Company-issued laptops follow a **3-year refresh cycle** from the `assigned_date` recorded in the asset inventory.
- Standard developer laptop: MacBook Pro 14" M3 Pro or ThinkPad P16s.
- Standard business laptop: MacBook Air 15" M3 or Dell Latitude 7450.
- Damaged or defective laptops under warranty are repaired through the IT depot. Loaner laptops are issued automatically for **high** or **critical** priority tickets expected to take longer than 24 hours.

## 2. Software & Access Requests
- Standard approved software (Slack, Zoom, Notion, GitHub Enterprise, Figma Viewer, Microsoft 365) is provisioned within **1 business day**.
- Paid add-ons or elevated role licenses (e.g., Figma Editor, Excel Power Query, AWS Admin, production DB read access) require **manager approval** and an IT ticket.
- Production database write access is never granted to personal laptops; it requires a managed device, MFA, and time-bound JIT approval lasting at most **4 hours**.

## 3. IT Support Ticket Priorities & SLAs
| Priority | Definition | First Response SLA | Resolution Target |
|---|---|---|---|
| Critical | Company-wide outage, suspected security breach, or locked out of prod incident | 15 minutes | 4 hours |
| High | Work blocked for an employee (dead laptop, broken SSO, lost MFA token) | 1 hour | 1 business day |
| Medium | Degraded tool or non-urgent software/VPN issue with workaround | 4 business hours | 3 business days |
| Low | General question, hardware upgrade request, or cosmetic issue | 1 business day | 5 business days |

## 4. VPN & Remote Connectivity
- All internal admin tools, staging environments, and employee portals require **GlobalProtect VPN** with SSO + MFA.
- If GlobalProtect disconnects repeatedly after sleep mode on macOS: update GlobalProtect to v6.2+, clear the cached portal session, disable "Power Nap" during VPN troubleshooting, or open an IT ticket referencing your asset ID.
