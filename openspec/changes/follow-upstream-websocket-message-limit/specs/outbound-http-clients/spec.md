## ADDED Requirements

### Requirement: Large upstream WebSocket messages are sent as bounded frames

The native helper MUST write a text or binary WebSocket message larger than 1 MiB as continuation frames that each carry at most 1 MiB of the message, measured before compression, and that share one compression context when permessage-deflate is negotiated. It MUST advertise this as the `websocket_fragmented_send_v1` capability, which the Python adapter MUST require. The Python `websockets` transport MUST send a text message longer than 1 MiB characters as fragments of at most that length.

#### Scenario: Large message is fragmented

- **WHEN** the adapter sends a 3 MiB text message through the native helper
- **THEN** the peer receives the complete message
- **AND** no frame carries more than 1 MiB of the message

#### Scenario: Incompressible fragment grows only by the deflate framing

- **GIVEN** permessage-deflate is negotiated
- **WHEN** the adapter sends a large message that does not compress
- **THEN** each frame on the wire exceeds 1 MiB only by the overhead deflate adds to stored data

#### Scenario: Small message is one frame

- **WHEN** the adapter sends a message of at most 1 MiB
- **THEN** the helper writes it as a single frame

#### Scenario: Stale helper is rejected

- **WHEN** an installed helper does not report `websocket_fragmented_send_v1`
- **THEN** the adapter fails negotiation as an incompatible protocol before dispatch

### Requirement: Native WebSocket uploads keep reading the connection

While a message is being written, the native helper MUST keep reading the connection, including before each fragment when writes never block. It MUST relay inbound frames in order, answer pings, count any inbound frame as liveness, and keep its ping schedule and pong deadline running. It MUST acknowledge a send only after the last frame is flushed. A peer close during the upload MUST stop it and be reported as the close event without an acknowledgement.

#### Scenario: Inbound frames are relayed during a blocked upload

- **GIVEN** a large send whose upload is blocked because the peer is not reading it yet
- **WHEN** the peer sends a text frame
- **THEN** the adapter receives that frame before the send is acknowledged

#### Scenario: Peer closes during the upload

- **WHEN** the peer closes the connection before the message is flushed
- **THEN** the adapter receives the close event and no acknowledgement for that send

#### Scenario: Peer closes while the upload flows freely

- **GIVEN** a large send whose writes never block
- **WHEN** the peer closes the connection after the first fragments
- **THEN** the helper stops writing the remaining fragments
- **AND** the adapter receives the close event and no acknowledgement for that send

#### Scenario: Silent peer during a blocked upload

- **GIVEN** a large send whose upload is blocked and a peer that sends nothing
- **WHEN** a ping comes due and the pong timeout elapses
- **THEN** the helper reports a liveness timeout for the connection
- **AND** the send is not acknowledged

### Requirement: Closing a native WebSocket with an unacknowledged command cancels it in the helper

When the adapter closes a native WebSocket while a command the helper accepted has not been acknowledged, it MUST cancel the socket's request in the helper and MUST NOT queue a close command behind the unfinished one.

#### Scenario: Abandoned upload is stopped

- **GIVEN** a large send whose acknowledgement wait elapsed or whose caller was cancelled
- **WHEN** the adapter closes the socket
- **THEN** the helper drops the connection and stops the upload
- **AND** the close returns without waiting for the upload to finish

### Requirement: Native WebSocket send acknowledgement wait scales with the payload

The Python adapter MUST wait for a native WebSocket send acknowledgement for 30 seconds plus one second per MiB of payload, and MUST fail the send as a transport error when that wait elapses. Commands without a payload MUST keep the 30 second wait.

#### Scenario: Acknowledgement wait grows with the payload

- **WHEN** the adapter sends a 64 MiB message
- **THEN** it waits up to 94 seconds for the acknowledgement

#### Scenario: Command without a payload

- **WHEN** the adapter sends a close command
- **THEN** it waits up to 30 seconds for the acknowledgement
