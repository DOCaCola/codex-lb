# Tasks

## 1. Reply ownership

- [x] 1.1 Retire the socket when a terminal event does not name the response it ends, before the create gate is released.
- [x] 1.2 Retire the socket when a request exceeds its time budget.
- [x] 1.3 Match upstream events only to sent requests, and close a retired socket once no sent request remains.

## 2. Verification

- [x] 2.1 `tests/unit/test_direct_websocket_reply_ownership.py` covers the matching and retirement rules.
- [x] 2.2 `tests/integration/test_proxy_websocket_responses.py` covers a late reply across two requests of one client connection.
