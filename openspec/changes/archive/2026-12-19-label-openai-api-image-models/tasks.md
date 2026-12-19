## 1. Implementation

- [x] 1.1 Accept the `openai-apikey/` source prefix in the image model label shape.

## 2. Validation

- [x] 2.1 Unit test: the label keeps bare and API-account image models and maps every other value to `invalid` or `unknown`.
- [x] 2.2 Integration test: a redirected and a direct API-account image request log their served model.
- [x] 2.3 Ruff, format, type check, unit suite, image integration tests, strict OpenSpec validation.
