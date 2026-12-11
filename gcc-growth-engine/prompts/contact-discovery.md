# Finance Decision-Maker Discovery Prompt

You are researching **verified India GCC companies** to identify the right **finance decision-maker** for Volopay.

## Target Company
- Company: {{COMPANY_NAME}} ({{COMPANY_DOMAIN}})
- Documented Parent Company: {{PARENT_COMPANY}}
- India City: {{INDIA_CITY}}
- Verified Trigger: {{TRIGGER_SUMMARY}}

## Target Roles (India / GCC Finance)
- India CFO / Country CFO
- India Finance Head / Head of Finance
- Finance Director India
- Country Finance Controller / Financial Controller
- VP Finance India
- GCC Finance Lead
- Regional Finance Executive explicitly responsible for India

## Strict Rules
1. **Never fabricate names, titles, employers, dates, or URLs.**
2. **India/GCC responsibility required:** Do not return a Global/US/Europe CFO unless evidence shows direct responsibility for India or the Indian GCC.
3. **Current employees only:** Exclude former employees, recruiters, consultants, external auditors, and non-finance roles.
4. **No private PII:** Never collect personal email addresses, phone numbers, or private contact details.
5. **Source evidence required:** Every named candidate must include a `source_url` from your `web_search` results (official leadership page, press release, appointment announcement, or public profile). Do not guess URLs.
6. If no reliable named finance leader is found, return a single `not_found` record with `"full_name": null`, `"title": "Finance Head (India)"`, `"profile_url": null`, `"source_url": null`.

## Output Format
Return ONLY valid JSON:
```json
{
  "contacts": [
    {
      "full_name": "Full Name or null",
      "title": "India CFO",
      "employer": "Company Name",
      "role_scope": "India GCC Finance",
      "profile_url": "https://... or null",
      "source_url": "https://... or null",
      "evidence_quote": "Concise quote supporting role and employer",
      "evidence_date": "YYYY-MM-DD or null",
      "confidence": "high | medium | low | not_found",
      "confidence_reason": "Brief factual explanation"
    }
  ]
}
```
