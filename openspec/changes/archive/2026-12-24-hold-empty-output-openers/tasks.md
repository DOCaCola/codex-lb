## 1. Implementation
- [x] 1.1 Hold empty reasoning and compaction openers without counting them as output, and count them once sent.
- [x] 1.2 Log why a request lost with its upstream transport was not replayed.

## 2. Verification
- [x] 2.1 Cover replay after a held opener, refusal after sent output, and the refusal log.
