# Five-Minute Demonstration Script — GCC Growth Engine

**Target Length:** ≤ 5:00 minutes (strict limit per assignment brief) | **Note:** No video has been recorded or uploaded yet; user records following this exact script.

---

## Segment 1 (00:00 – 00:30): Introduction & Market Choice
- **Screen:** Slide / [growth-plan.md](growth-plan.md) Section 1 or Dashboard Overview (`http://127.0.0.1:8000/dashboard`).
- **Action:** Briefly introduce yourself and state why **newly established or expanding India Global Capability Centres (GCCs)** (within a rolling 60-day window) were chosen.
- **Spoken Script:**
  > "Hi, I'm [Your Name]. For this Volopay growth assignment, I chose **newly established and expanding Global Capability Centres (GCCs) in India** within a rolling 60-day announcement window. Unlike mature Indian subsidiaries with entrenched spend stacks, new GCCs in hubs like Bengaluru, Hyderabad, Pune, and Chennai stand up local hiring, vendor onboarding, and employee expenses within weeks—creating a narrow window before card limits and pre-spend approvals solidify."

## Segment 2 (00:30 – 01:00): Best Work with Visible Evidence
- **Screen:** Dashboard Overview KPIs + Verification Summary (`24 verified / 4 needs_review`).
- **Action:** Point to concrete build metrics and verified research evidence.
- **Spoken Script:**
  > "Using Claude Code without adding engineers, I built **GCC Growth Engine**—a local-first Python, FastAPI, and SQLite intelligence engine with SSRF-protected source verification, deterministic 0–8 lead scoring, fact-checked outreach drafting, and **130 passing automated tests**. In our live 60-day run ending December 11, 2026, it verified **24 real India GCC launches** (plus 4 flagged for manual review) and produced a **11-company submission shortlist with 100% verified named finance decision-makers**, led by HSBC, Siemens, AXA, Bank of America, Citi, Zurich Insurance Group, Mars, and DSV."

## Segment 3 (01:00 – 02:30): Growth Strategy & Prioritization
- **Screen:** [growth-plan.md](growth-plan.md) Six-Channel Engine & Week 1–3 Priorities table.
- **Action:** Walk through how Outbound, Inbound, Gifting, Events, Valuable People, and the New Channel connect, and what gets skipped.
- **Spoken Script:**
  > "Instead of isolated cold emails, the six channels operate as one loop. **Week 1** pairs trigger-verified outbound to high-priority India CFOs and Finance Heads with a **Day-1 India GCC Finance Setup Kit** inbound asset and **CA/GCC-advisor** warm referrals. **Week 2** adds a curated desk-kit **gift** for top 6–8/8 accounts plus our **new channel**—tracking pre-announcement finance controller job postings and entity incorporations. **Week 3** convenes a small, peer-led **Controllers Roundtable** in Bengaluru or Hyderabad once at least six warm RSVPs confirm. We explicitly skip broad paid ads, expo booths, and untargeted cold calling because the monthly wave is concentrated and precision beats volume."

## Segment 4 (02:30 – 04:30): Live App Demo, 3 Outreach Examples & Actual Error Correction
- **Screen:** `http://127.0.0.1:8000/dashboard` -> **Companies**, **Verification**, **Contacts**, **Outreach**, and [AI_ERROR_LOG.md](../docs/AI_ERROR_LOG.md).
- **Action:**
  1. Show ranked **Companies** table (`HSBC 7/8`, `Siemens 7/8`, `AXA 7/8`, `Bank of America 7/8`, `Citi 6/8`, `Zurich 6/8`, `Mars 6/8`, `DSV 4/8`) and inspect **HSBC** or **Siemens** evidence link + score breakdown.
  2. Switch to **Verification** and show `AssetMark` / `Blackstone` (`needs_review`) and why unverified triggers cannot generate outreach.
  3. Open **Outreach** and walk through **3 of the 5 target companies**:
     - **HSBC Email** (`Amitabh Nevatia`, CFO India, Ecospace B8 Bengaluru Dec 6 trigger).
     - **Siemens LinkedIn DM** (`Wolfgang Wrumnig`, Executive Director & CFO India, Gold Hill Excelsior Bengaluru Dec 1 trigger; promoted after rejecting MUFG's unverified placeholder).
     - **Zurich Insurance Group Email + Day-5 Follow-up** (`Sandeep Dargar`, Head of Corporate Finance, Hyderabad ZCC trigger; note v1 -> v2 fix when our fact-checker caught `missing_target_company_name`).
  4. Mention **actual error caught & fixed**:
     - During contact verification on **CMA CGM**, initial web results surfaced **Hassan Rafique (CFO)**, which source checking revealed was **Pakistan**, not India—so we rejected him. Similarly, we excluded **Atul Shah** (client/RTA CFO match) on **MUFG**, replaced **MUFG** with **Siemens**, and rejected **Vikram Sankarlingam** (former role) on **Lowe's India**.
     - Automated verification also caught real edge cases (`D. E. Shaw` punctuated initials, `VP, Finance` comma formatting, `Sandeep Dargar` title, and `Mars Wrigley India` subsidiary naming), hardening our deterministic code.
  5. Show **Outreach** still requires human click on **Approve Draft** and has zero Send/Publish buttons.

## Segment 5 (04:30 – 05:00): Next 30 Days & Primary Success Metric
- **Screen:** Overview -> Deliverable Readiness & 30-Day Execution summary.
- **Action:** State Week 1–4 execution cadence and single primary metric.
- **Spoken Script:**
  > "Over the next 30 days, I would approve the review-ready outreach queue, launch Wave 1 outbound and advisor outreach in Week 1, deploy gifting and the pre-press finance-hiring channel in Week 2, host a focused Bengaluru or Hyderabad roundtable in Week 3, and refresh the rolling 60-day research script next month. My primary 30-day success metric is **10–15 qualified discovery calls booked** and **5+ active Volopay evaluations** with verified India GCC finance leaders. Thank you."
