## ADDED Requirements

### Requirement: Large upstream WebSocket messages are sent as bounded frames

The native helper MUST write a text or binary WebSocket message larger than 1 MiB as continuation frames of at most 1 MiB each, sharing one compression context when permessage-deflate is negotiated. It MUST advertise this as the `websocket_fragmented_send_v1` capability, which the Python adapter MUST require. The Python `websockets` transport MUST send a text message longer than 1 MiB characters as fragments of at most that length.

#### Scenario: Large message is fragmented

- **WHEN** the adapter sends a 3 MiB text message through the native helper
- **THEN** the peer receives the complete message
- **AND** no frame on the wire carries more than 1 MiB of payload

#### Scenario: Small message is one frame

- **WHEN** the adapter sends a message of at most 1 MiB
- **THEN** the helper writes it as a single frame

#### Scenario: Stale helper is rejected

- **WHEN** an installed helper does not report `websocket_fragmented_send_v1`
- **THEN** the adapter fails negotiation as an incompatible protocol before dispatch

### Requirement: Native WebSocket uploads keep reading the connection

While a message is being written, the native helper MUST keep reading the connection: it MUST relay inbound data frames in arrival order, answer pings, and count any inbound frame as liveness evidence. It MUST acknowledge a send only after the last frame is flushed. A peer close during the upload MUST be reported as the connection's close event without acknowledging the interrupted send.

#### Scenario: Inbound frames are relayed during a blocked upload

- **GIVEN** a large send whose upload is blocked because the peer is not reading it yet
- **WHEN** the peer sends a text frame
- **THEN** the adapter receives that frame before the send is acknowledged

#### Scenario: Peer closes during the upload

- **WHEN** the peer closes the connection before the message is flushed
- **THEN** the adapter receives the close event and no acknowledgement for that send

### Requirement: Native WebSocket send acknowledgement wait scales with the payload

The Python adapter MUST wait for a native WebSocket send acknowledgement for 30 seconds plus one second per MiB of payload, and MUST fail the send as a transport error when that wait elapses. Commands without a payload MUST keep the 30 second wait.

#### Scenario: Acknowledgement wait grows with the payload

- **WHEN** the adapter sends a 64 MiB message
- **THEN** it waits up to 94 seconds for the acknowledgement

#### Scenario: Command without a payload

- **WHEN** the adapter sends a close command
- **THEN** it waits up to 30 seconds for the acknowledgement
