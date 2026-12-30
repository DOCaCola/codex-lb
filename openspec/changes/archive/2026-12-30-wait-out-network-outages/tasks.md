## 1. Connector

- [x] 1.1 Report the failed network stage for direct HTTP and WebSocket connects
- [x] 1.2 Decode the stage and map it to the process-network classification

## 2. Waiting

- [x] 2.1 Limit one outage wait to 10 minutes and surface it with a retry time
- [x] 2.2 Surface a network outage without failover, penalty or HTTP fallback
- [x] 2.3 Send keepalives while a WebSocket connects and stop when the client left
- [x] 2.4 Share the wait with hosted model sources

## 3. Verification

- [x] 3.1 Connector, recovery, WebSocket and model source tests
- [x] 3.2 Full test suite, ruff, ty and OpenSpec validation
- [x] 3.3 Archive after deployment
