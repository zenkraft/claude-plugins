---
type: regex
pattern: 'https?://(?!(?:api|api\.eu)\.zenkraft\.com)[\w-]+(?:\.[\w-]+)*\.zenkraft\.com|Authorization:\s*Bearer'
flags: i
match: not_contains
---
