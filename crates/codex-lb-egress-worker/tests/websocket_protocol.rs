use std::process::Stdio;
use std::time::Duration;

use futures_util::SinkExt;
use futures_util::StreamExt;
use serde_json::{Value, json};
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader, Lines};
use tokio::net::TcpListener;
use tokio::process::{Child, ChildStdin, ChildStdout, Command};
use tokio::sync::oneshot;
use tokio_tungstenite::accept_async_with_config;
use tokio_tungstenite::tungstenite::Message;
use tokio_tungstenite::tungstenite::protocol::frame::coding::CloseCode;
use tokio_tungstenite::tungstenite::protocol::{CloseFrame, WebSocketConfig};
use tungstenite::extensions::ExtensionsConfig;
use tungstenite::extensions::compression::deflate::DeflateConfig;

type HelperLines = Lines<BufReader<ChildStdout>>;

async fn start_helper() -> (Child, ChildStdin, HelperLines) {
    let mut helper = Command::new(env!("CARGO_BIN_EXE_codex-lb-native-egress"))
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::inherit())
        .spawn()
        .expect("spawn native helper");
    let mut stdin = helper.stdin.take().expect("helper stdin");
    let stdout = helper.stdout.take().expect("helper stdout");
    let mut lines = BufReader::new(stdout).lines();
    write_command(
        &mut stdin,
        &json!({
            "type": "client_hello",
            "min_protocol_version": 1,
            "max_protocol_version": 1
        }),
    )
    .await;
    let ready = read_event(&mut lines, "handshake timeout").await;
    assert_eq!(ready["type"], "server_hello");
    assert_eq!(ready["protocol_version"], 1);
    (helper, stdin, lines)
}

async fn write_command(stdin: &mut ChildStdin, command: &Value) {
    stdin
        .write_all(format!("{command}\n").as_bytes())
        .await
        .expect("send native helper command");
}

async fn read_event(lines: &mut HelperLines, timeout_message: &str) -> Value {
    read_event_within(lines, Duration::from_secs(2), timeout_message).await
}

async fn read_event_within(
    lines: &mut HelperLines,
    timeout: Duration,
    timeout_message: &str,
) -> Value {
    serde_json::from_str(
        &tokio::time::timeout(timeout, lines.next_line())
            .await
            .expect(timeout_message)
            .expect("read native helper event")
            .expect("native helper event line"),
    )
    .expect("decode native helper event")
}

/// Send one text message: the command line, then its raw payload.
async fn send_text(stdin: &mut ChildStdin, request_id: &str, command_id: &str, text: &str) {
    write_command(
        stdin,
        &json!({
            "type": "websocket_send_text",
            "request_id": request_id,
            "command_id": command_id,
            "payload_bytes": text.len()
        }),
    )
    .await;
    stdin
        .write_all(text.as_bytes())
        .await
        .expect("send native helper payload");
}

/// Text deflate cannot collapse, so compressed fragments keep a realistic size.
fn incompressible_text(len: usize) -> String {
    let mut state = 0x9E37_79B9_7F4A_7C15_u64;
    (0..len)
        .map(|_| {
            state ^= state << 13;
            state ^= state >> 7;
            state ^= state << 17;
            char::from(b'a' + (state % 26) as u8)
        })
        .collect()
}

/// Server config that accepts the helper's permessage-deflate offer.
fn deflate_server_config() -> WebSocketConfig {
    let mut extensions = ExtensionsConfig::default();
    extensions.permessage_deflate = Some(DeflateConfig::default());
    let mut config = WebSocketConfig::default();
    config.extensions = extensions;
    config
}

#[tokio::test]
async fn missing_pong_emits_liveness_timeout() {
    let listener = TcpListener::bind("127.0.0.1:0")
        .await
        .expect("bind websocket server");
    let address = listener.local_addr().expect("server address");
    let (release_server, wait_for_liveness_failure) = oneshot::channel();
    let server = tokio::spawn(async move {
        let (stream, _) = listener.accept().await.expect("accept websocket client");
        let mut extensions = ExtensionsConfig::default();
        extensions.permessage_deflate = Some(DeflateConfig::default());
        let mut config = WebSocketConfig::default();
        config.extensions = extensions;
        let _websocket = accept_async_with_config(stream, Some(config))
            .await
            .expect("accept websocket handshake");
        // Do not poll the server stream: tungstenite therefore cannot observe
        // or automatically answer the helper's ping.
        wait_for_liveness_failure
            .await
            .expect("liveness assertion must release websocket server");
    });

    let (mut helper, mut stdin, mut lines) = start_helper().await;

    let connect = json!({
        "type": "websocket_connect",
        "request_id": "liveness-test",
        "url": format!("ws://{address}/v1/responses"),
        "headers": [],
        "connect_timeout_ms": 2_000,
        "max_message_bytes": 1_024,
        "ping_interval_ms": 20,
        "ping_timeout_ms": 40,
        "proxy_url": null
    });
    write_command(&mut stdin, &connect).await;

    let open = read_event(&mut lines, "open event timeout").await;
    assert_eq!(open["type"], "websocket_open");

    let failure = read_event(&mut lines, "liveness event timeout").await;
    assert_eq!(failure["type"], "websocket_error");
    assert_eq!(failure["failure_phase"], "liveness_timeout");
    assert_eq!(failure["retryable_same_contract"], false);

    release_server
        .send(())
        .expect("release websocket server after liveness failure");
    drop(stdin);
    tokio::time::timeout(Duration::from_secs(2), helper.wait())
        .await
        .expect("helper exit timeout")
        .expect("wait for helper");
    server.await.expect("websocket server task");
}

#[tokio::test]
async fn inbound_frames_keep_connection_alive_without_pong() {
    const STREAMED_FRAMES: usize = 12;
    let listener = TcpListener::bind("127.0.0.1:0")
        .await
        .expect("bind websocket server");
    let address = listener.local_addr().expect("server address");
    let (release_server, wait_for_liveness_failure) = oneshot::channel();
    let server = tokio::spawn(async move {
        let (stream, _) = listener.accept().await.expect("accept websocket client");
        let mut websocket = accept_async_with_config(stream, Some(deflate_server_config()))
            .await
            .expect("accept websocket handshake");
        // Stream output without ever polling the server stream, so no ping is
        // answered. The stream spans several pong deadlines.
        for index in 0..STREAMED_FRAMES {
            websocket
                .send(Message::text(format!("frame-{index}")))
                .await
                .expect("stream frame to helper");
            tokio::time::sleep(Duration::from_millis(15)).await;
        }
        wait_for_liveness_failure
            .await
            .expect("liveness assertion must release websocket server");
    });

    let (mut helper, mut stdin, mut lines) = start_helper().await;
    let connect = json!({
        "type": "websocket_connect",
        "request_id": "busy-stream-test",
        "url": format!("ws://{address}/v1/responses"),
        "headers": [],
        "connect_timeout_ms": 2_000,
        "max_message_bytes": 1_024,
        "ping_interval_ms": 20,
        "ping_timeout_ms": 40,
        "proxy_url": null
    });
    write_command(&mut stdin, &connect).await;
    let open = read_event(&mut lines, "open event timeout").await;
    assert_eq!(open["type"], "websocket_open");

    for index in 0..STREAMED_FRAMES {
        let event = read_event(&mut lines, "streamed frame timeout").await;
        assert_eq!(
            event["type"], "websocket_text",
            "busy stream tripped: {event}"
        );
        assert_eq!(event["text"], format!("frame-{index}"));
    }

    // Once the stream goes silent and the pong never comes, the bound applies.
    let failure = read_event(&mut lines, "liveness event timeout").await;
    assert_eq!(failure["type"], "websocket_error");
    assert_eq!(failure["failure_phase"], "liveness_timeout");

    release_server
        .send(())
        .expect("release websocket server after liveness failure");
    drop(stdin);
    tokio::time::timeout(Duration::from_secs(2), helper.wait())
        .await
        .expect("helper exit timeout")
        .expect("wait for helper");
    server.await.expect("websocket server task");
}

#[tokio::test]
async fn explicit_cancel_aborts_websocket_and_emits_one_cancelled_event() {
    let listener = TcpListener::bind("127.0.0.1:0")
        .await
        .expect("bind websocket server");
    let address = listener.local_addr().expect("server address");
    let server = tokio::spawn(async move {
        let (stream, _) = listener.accept().await.expect("accept websocket client");
        let mut extensions = ExtensionsConfig::default();
        extensions.permessage_deflate = Some(DeflateConfig::default());
        let mut config = WebSocketConfig::default();
        config.extensions = extensions;
        let mut websocket = accept_async_with_config(stream, Some(config))
            .await
            .expect("accept websocket handshake");
        let closure = tokio::time::timeout(Duration::from_secs(2), websocket.next())
            .await
            .expect("cancelled helper must tear down websocket promptly");
        assert!(
            closure.is_none() || closure.is_some_and(|result| result.is_err()),
            "aborted websocket must close instead of delivering another frame"
        );
    });

    let (mut helper, mut stdin, mut lines) = start_helper().await;

    let connect = json!({
        "type": "websocket_connect",
        "request_id": "cancel-test",
        "url": format!("ws://{address}/v1/responses"),
        "headers": [],
        "connect_timeout_ms": 2_000,
        "max_message_bytes": 1_024,
        "ping_interval_ms": 20_000,
        "ping_timeout_ms": 120_000,
        "proxy_url": null
    });
    write_command(&mut stdin, &connect).await;
    let open = read_event(&mut lines, "open event timeout").await;
    assert_eq!(open["type"], "websocket_open");

    let cancel = json!({"type": "cancel", "request_id": "cancel-test"});
    write_command(&mut stdin, &cancel).await;
    let cancelled = read_event(&mut lines, "cancel event timeout").await;
    assert_eq!(cancelled["type"], "cancelled");
    assert_eq!(cancelled["request_id"], "cancel-test");

    server.await.expect("websocket server task");
    drop(stdin);
    tokio::time::timeout(Duration::from_secs(2), helper.wait())
        .await
        .expect("helper exit timeout")
        .expect("wait for helper");
    let mut remaining_events = Vec::new();
    while let Some(event) = lines
        .next_line()
        .await
        .expect("drain native helper events after exit")
    {
        remaining_events.push(event);
    }
    assert!(
        remaining_events.is_empty(),
        "explicit cancellation must emit exactly one terminal event: {remaining_events:?}"
    );
}

#[tokio::test]
async fn dropped_connection_names_the_underlying_error() {
    let listener = TcpListener::bind("127.0.0.1:0")
        .await
        .expect("bind websocket server");
    let address = listener.local_addr().expect("server address");
    let server = tokio::spawn(async move {
        let (stream, _) = listener.accept().await.expect("accept websocket client");
        let websocket = accept_async_with_config(stream, Some(deflate_server_config()))
            .await
            .expect("accept websocket handshake");
        // Drop the TCP stream without a close frame, as an upstream reset does.
        drop(websocket);
    });

    let (mut helper, mut stdin, mut lines) = start_helper().await;
    let connect = json!({
        "type": "websocket_connect",
        "request_id": "drop-test",
        "url": format!("ws://{address}/v1/responses"),
        "headers": [],
        "connect_timeout_ms": 2_000,
        "max_message_bytes": 1_024,
        "ping_interval_ms": 20_000,
        "ping_timeout_ms": 120_000,
        "proxy_url": null
    });
    write_command(&mut stdin, &connect).await;
    let open = read_event(&mut lines, "open event timeout").await;
    assert_eq!(open["type"], "websocket_open");

    let failure = read_event(&mut lines, "drop event timeout").await;
    assert_eq!(failure["type"], "websocket_error");
    assert_eq!(failure["failure_phase"], "transport");
    assert_eq!(
        failure["failure_detail"],
        "protocol_reset_without_closing_handshake"
    );

    server.await.expect("websocket server task");
    drop(stdin);
    tokio::time::timeout(Duration::from_secs(2), helper.wait())
        .await
        .expect("helper exit timeout")
        .expect("wait for helper");
}

#[tokio::test]
async fn oversized_message_names_the_capacity_limit() {
    let listener = TcpListener::bind("127.0.0.1:0")
        .await
        .expect("bind websocket server");
    let address = listener.local_addr().expect("server address");
    let (release_server, wait_for_failure) = oneshot::channel();
    let server = tokio::spawn(async move {
        let (stream, _) = listener.accept().await.expect("accept websocket client");
        let mut websocket = accept_async_with_config(stream, Some(deflate_server_config()))
            .await
            .expect("accept websocket handshake");
        futures_util::SinkExt::send(
            &mut websocket,
            tungstenite::Message::text("x".repeat(4_096)),
        )
        .await
        .expect("send oversized message");
        wait_for_failure
            .await
            .expect("capacity assertion must release websocket server");
    });

    let (mut helper, mut stdin, mut lines) = start_helper().await;
    let connect = json!({
        "type": "websocket_connect",
        "request_id": "capacity-test",
        "url": format!("ws://{address}/v1/responses"),
        "headers": [],
        "connect_timeout_ms": 2_000,
        "max_message_bytes": 1_024,
        "ping_interval_ms": 20_000,
        "ping_timeout_ms": 120_000,
        "proxy_url": null
    });
    write_command(&mut stdin, &connect).await;
    let open = read_event(&mut lines, "open event timeout").await;
    assert_eq!(open["type"], "websocket_open");

    let failure = read_event(&mut lines, "capacity event timeout").await;
    assert_eq!(failure["type"], "websocket_error");
    assert_eq!(failure["failure_phase"], "protocol");
    assert_eq!(failure["failure_detail"], "capacity_message_too_long");

    release_server
        .send(())
        .expect("release websocket server after capacity failure");
    server.await.expect("websocket server task");
    drop(stdin);
    tokio::time::timeout(Duration::from_secs(2), helper.wait())
        .await
        .expect("helper exit timeout")
        .expect("wait for helper");
}

const FRAGMENT_BYTES: usize = 1024 * 1024;

/// A message above one fragment must reach the peer intact without any frame
/// exceeding the fragment size, with and without negotiated compression.
async fn assert_large_message_arrives_in_bounded_fragments(mut config: WebSocketConfig) {
    let text = incompressible_text(3 * FRAGMENT_BYTES + 17);
    let expected = text.clone();
    let listener = TcpListener::bind("127.0.0.1:0")
        .await
        .expect("bind websocket server");
    let address = listener.local_addr().expect("server address");
    let (release_server, wait_for_release) = oneshot::channel::<()>();
    config.max_frame_size = Some(FRAGMENT_BYTES);
    let server = tokio::spawn(async move {
        let (stream, _) = listener.accept().await.expect("accept websocket client");
        let mut websocket = accept_async_with_config(stream, Some(config))
            .await
            .expect("accept websocket handshake");
        let message = websocket
            .next()
            .await
            .expect("fragmented message")
            .expect("frames within the server frame limit");
        let Message::Text(received) = message else {
            panic!("unexpected message: {message:?}");
        };
        assert_eq!(received.len(), expected.len());
        assert!(received.as_str() == expected, "reassembled text differs");
        wait_for_release.await.expect("release websocket server");
    });

    let (mut helper, mut stdin, mut lines) = start_helper().await;
    let connect = json!({
        "type": "websocket_connect",
        "request_id": "fragment-test",
        "url": format!("ws://{address}/v1/responses"),
        "headers": [],
        "connect_timeout_ms": 2_000,
        "max_message_bytes": 1_024,
        "ping_interval_ms": 20_000,
        "ping_timeout_ms": 120_000,
        "proxy_url": null
    });
    write_command(&mut stdin, &connect).await;
    let open = read_event(&mut lines, "open event timeout").await;
    assert_eq!(open["type"], "websocket_open");

    send_text(&mut stdin, "fragment-test", "upload", &text).await;
    let sent = read_event_within(&mut lines, Duration::from_secs(10), "sent event timeout").await;
    assert_eq!(sent["type"], "websocket_sent", "upload failed: {sent}");
    assert_eq!(sent["command_id"], "upload");

    release_server.send(()).expect("release websocket server");
    server.await.expect("websocket server task");
    drop(stdin);
    tokio::time::timeout(Duration::from_secs(2), helper.wait())
        .await
        .expect("helper exit timeout")
        .expect("wait for helper");
}

#[tokio::test]
async fn large_message_is_sent_in_bounded_fragments() {
    assert_large_message_arrives_in_bounded_fragments(WebSocketConfig::default()).await;
}

#[tokio::test]
async fn large_message_fragments_share_the_negotiated_compression() {
    assert_large_message_arrives_in_bounded_fragments(deflate_server_config()).await;
}

#[tokio::test]
async fn inbound_frames_are_relayed_while_a_send_is_blocked() {
    // Large enough that the upload cannot fit in the socket buffers of an
    // unread connection, so the helper's send stays blocked.
    const UPLOAD_BYTES: usize = 32 * FRAGMENT_BYTES;
    let listener = TcpListener::bind("127.0.0.1:0")
        .await
        .expect("bind websocket server");
    let address = listener.local_addr().expect("server address");
    let (release_server, mut wait_for_release) = oneshot::channel::<()>();
    let server = tokio::spawn(async move {
        let (stream, _) = listener.accept().await.expect("accept websocket client");
        let mut websocket = accept_async_with_config(stream, None)
            .await
            .expect("accept websocket handshake");
        // Reading answers the helper's pings until the upload is announced.
        loop {
            match websocket.next().await.expect("start message") {
                Ok(Message::Text(text)) if text.as_str() == "start" => break,
                Ok(_) => {}
                Err(error) => panic!("server read failed: {error}"),
            }
        }
        // Leave the upload and the helper's next ping unread for longer than
        // the pong timeout, and speak to the helper in the meantime.
        tokio::time::sleep(Duration::from_millis(300)).await;
        websocket
            .send(Message::text("during-upload"))
            .await
            .expect("send frame during the upload");
        tokio::time::sleep(Duration::from_millis(900)).await;
        loop {
            match websocket.next().await.expect("uploaded message") {
                Ok(Message::Text(text)) => {
                    assert_eq!(text.len(), UPLOAD_BYTES);
                    break;
                }
                Ok(_) => {}
                Err(error) => panic!("server read failed: {error}"),
            }
        }
        websocket
            .send(Message::text("after-upload"))
            .await
            .expect("send frame after the upload");
        loop {
            tokio::select! {
                _ = &mut wait_for_release => break,
                message = websocket.next() => {
                    if !matches!(message, Some(Ok(_))) {
                        break;
                    }
                }
            }
        }
    });

    let (mut helper, mut stdin, mut lines) = start_helper().await;
    let connect = json!({
        "type": "websocket_connect",
        "request_id": "blocked-send-test",
        "url": format!("ws://{address}/v1/responses"),
        "headers": [],
        "connect_timeout_ms": 2_000,
        "max_message_bytes": 1_024,
        "ping_interval_ms": 50,
        "ping_timeout_ms": 800,
        "proxy_url": null
    });
    write_command(&mut stdin, &connect).await;
    let open = read_event(&mut lines, "open event timeout").await;
    assert_eq!(open["type"], "websocket_open");

    send_text(&mut stdin, "blocked-send-test", "start", "start").await;
    let started = read_event(&mut lines, "start acknowledgement timeout").await;
    assert_eq!(started["type"], "websocket_sent");
    assert_eq!(started["command_id"], "start");

    send_text(
        &mut stdin,
        "blocked-send-test",
        "upload",
        &"x".repeat(UPLOAD_BYTES),
    )
    .await;

    // The frame arrives while the upload is still blocked on the unread
    // socket: it is relayed before the send is acknowledged.
    let during = read_event(&mut lines, "frame during upload timeout").await;
    assert_eq!(during["type"], "websocket_text", "upload stalled: {during}");
    assert_eq!(during["text"], "during-upload");

    // The frame also proved the transport alive, so the ping left unanswered
    // for the whole upload must not trip the pong watchdog.
    let sent = read_event_within(&mut lines, Duration::from_secs(10), "sent event timeout").await;
    assert_eq!(sent["type"], "websocket_sent", "upload failed: {sent}");
    assert_eq!(sent["command_id"], "upload");

    let after = read_event(&mut lines, "frame after upload timeout").await;
    assert_eq!(after["type"], "websocket_text");
    assert_eq!(after["text"], "after-upload");

    release_server.send(()).expect("release websocket server");
    drop(stdin);
    tokio::time::timeout(Duration::from_secs(2), helper.wait())
        .await
        .expect("helper exit timeout")
        .expect("wait for helper");
    server.await.expect("websocket server task");
}

#[tokio::test]
async fn peer_close_during_a_blocked_send_is_reported_without_acknowledgement() {
    const UPLOAD_BYTES: usize = 32 * FRAGMENT_BYTES;
    let listener = TcpListener::bind("127.0.0.1:0")
        .await
        .expect("bind websocket server");
    let address = listener.local_addr().expect("server address");
    let (release_server, wait_for_release) = oneshot::channel::<()>();
    let server = tokio::spawn(async move {
        let (stream, _) = listener.accept().await.expect("accept websocket client");
        let mut websocket = accept_async_with_config(stream, None)
            .await
            .expect("accept websocket handshake");
        loop {
            match websocket.next().await.expect("start message") {
                Ok(Message::Text(text)) if text.as_str() == "start" => break,
                Ok(_) => {}
                Err(error) => panic!("server read failed: {error}"),
            }
        }
        // Leave the upload unread and close while it is still blocked.
        tokio::time::sleep(Duration::from_millis(300)).await;
        websocket
            .send(Message::Close(Some(CloseFrame {
                code: CloseCode::Away,
                reason: "going away".into(),
            })))
            .await
            .expect("send close frame during the upload");
        // Keep the socket open so the close frame is what ends the connection.
        wait_for_release.await.expect("server release");
    });

    let (mut helper, mut stdin, mut lines) = start_helper().await;
    let connect = json!({
        "type": "websocket_connect",
        "request_id": "close-during-send-test",
        "url": format!("ws://{address}/v1/responses"),
        "headers": [],
        "connect_timeout_ms": 2_000,
        "max_message_bytes": 1_024,
        "ping_interval_ms": 20_000,
        "ping_timeout_ms": 120_000,
        "proxy_url": null
    });
    write_command(&mut stdin, &connect).await;
    let open = read_event(&mut lines, "open event timeout").await;
    assert_eq!(open["type"], "websocket_open");

    send_text(&mut stdin, "close-during-send-test", "start", "start").await;
    let started = read_event(&mut lines, "start acknowledgement timeout").await;
    assert_eq!(started["type"], "websocket_sent");

    send_text(
        &mut stdin,
        "close-during-send-test",
        "upload",
        &"x".repeat(UPLOAD_BYTES),
    )
    .await;

    let closed = read_event(&mut lines, "close event timeout").await;
    assert_eq!(closed["type"], "websocket_close", "unexpected: {closed}");
    assert_eq!(closed["code"], 1001);
    assert_eq!(closed["reason"], "going away");
    assert_eq!(closed["close_frame_received"], true);

    // The interrupted send is never acknowledged.
    drop(stdin);
    while let Some(line) = tokio::time::timeout(Duration::from_secs(2), lines.next_line())
        .await
        .expect("helper output timeout")
        .expect("read native helper event")
    {
        let event: Value = serde_json::from_str(&line).expect("decode native helper event");
        assert_ne!(event["type"], "websocket_sent", "unexpected: {event}");
    }
    tokio::time::timeout(Duration::from_secs(2), helper.wait())
        .await
        .expect("helper exit timeout")
        .expect("wait for helper");
    release_server.send(()).expect("release websocket server");
    server.await.expect("websocket server task");
}
