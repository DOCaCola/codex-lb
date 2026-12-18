## Why

A conversation that carries inline images reaches 100 MB and more of serialized
history. Preparing one turn of it fingerprints, serializes and stores that
history, and all of that ran on the event loop. On 17 December production
logged 13 event-loop stalls of 0.5 to 0.93 seconds, each within seconds of such
a turn, and none in the 3.5 hours before those turns began. During a stall no
other client is served.

Moving the work into a worker thread is not enough by itself. A single `json`
call over the whole body keeps the interpreter lock until it returns, about a
tenth of a second per 100 MB, and the event loop waits for that lock.

## What Changes

- Decode and encode large JSON bodies one array element at a time, so the
  interpreter lock is released between input items.
- Prepare a `response.create` body of at least 1 MiB in a worker thread: the
  request state and upstream frame, and each full-history replay body. The
  size comes from the client frame and the stored history it expands to.
  Smaller bodies stay inline.
- Parse and validate a frame that leaves the WebSocket for HTTP in a worker
  thread.
- Encode, hash, write and decode replay-store records per history item. A
  record stays in memory only when it fits the store's memory budget. The file
  format is unchanged.
- Stop encoding a body only to measure it, skip URL parsing for inline
  `data:` images, and reuse the stamped frame when a turn is its own fresh
  body.
- Release the API-key reservation when a turn is cancelled while its body is
  being prepared in a worker thread.

## Capabilities

### Modified Capabilities

- `responses-api-compat`: heavy request bodies are prepared off the event loop
  with unchanged output.

## Impact

Measured on a 120 MB conversation (7,300 items, 60 inline 2 MB images), the
longest single event-loop pause per turn falls from 0.56–0.68 s to about
0.11 s for a rebuilt HTTP turn and from 0.30–0.36 s to 0.04–0.09 s for a
WebSocket delta turn. The CPU work is unchanged and now runs in threads.

No setting, no migration, no change to bytes sent upstream or stored on disk.

Still on the event loop: stamping the fresh body per turn (0.04–0.06 s at
120 MB), parsing the inbound client frame, and the payload and usage-estimate
passes of preparation.
