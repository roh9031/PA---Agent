# Where policies come from

- **Medicare (Part B):** CMS Medicare Coverage Database has a public Coverage API (https://api.coverage.cms.gov, docs at /docs).
  Check the license agreement endpoint before use. Useful for NCD/LCD text and metadata.
- **Commercial payers / utilization-management vendors:** publish medical or pharmacy policies and imaging guidelines
  as web pages/PDFs. No standard public API. Check each site's terms of use.
- **Pipeline:** download -> parse -> LLM-assisted structuring -> HUMAN review -> versioned JSON in /policies.
  Record source_url, retrieved date, version and reviewer in every policy file.
- The live agent only reads reviewed JSON. It never interprets raw policy PDFs.
