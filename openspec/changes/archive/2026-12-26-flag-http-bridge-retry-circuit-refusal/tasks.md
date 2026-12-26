## 1. Implementation

- [x] 1.1 Mark the submit-entry retry-circuit suppression as a local pre-dispatch refusal

## 2. Verification

- [x] 2.1 Unit regression: the refusal carries the marker and `Retry-After`, and nothing is enqueued or sent
- [x] 2.2 Archive after deployment
