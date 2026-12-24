# Tasks

- [x] 1. Give a model withdrawn from every pooled account its own local selection code.
- [x] 2. Answer that code with 404 `model_not_found` on WebSocket, HTTP, compaction and opportunistic-admission requests, also when the turn is bound to an account.
- [x] 3. Keep the local code and an empty upstream status in request logs.
- [x] 4. Cover withdrawn models, plan mismatches and each surface with tests.
