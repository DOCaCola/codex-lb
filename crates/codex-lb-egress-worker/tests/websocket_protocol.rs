use std::process::Stdio;
use std::time::Duration;

use futures_util::SinkExt;
use futures_util::StreamExt;
use serde_json::{Value, json};
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader, Lines};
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
    send_payload(
        stdin,
        "websocket_send_text",
        request_id,
        command_id,
        text.as_bytes(),
    )
    .await;
}

/// Send one data message: the command line, then its raw payload.
async fn send_payload(
    stdin: &mut ChildStdin,
    command_type: &str,
    request_id: &str,
    command_id: &str,
    payload: &[u8],
) {
    write_command(
        stdin,
        &json!({
            "type": command_type,
            "request_id": request_id,
            "command_id": command_id,
            "payload_bytes": payload.len()
        }),
    )
    .await;
    stdin
        .write_all(payload)
        .await
        .expect("send native helper payload");
}

/// Bytes with no structure for deflate to use.
fn pseudo_random_bytes(len: usize) -> impl Iterator<Item = u8> {
    let mut state = 0x9E37_79B9_7F4A_7C15_u64;
    (0..len).map(move |_| {
        state ^= state << 13;
        state ^= state >> 7;
        state ^= state << 17;
        (state >> 32) as u8
    })
}

/// Text deflate cannot collapse, so compressed fragments keep a realistic size.
fn incompressible_text(len: usize) -> String {
    pseudo_random_bytes(len)
        .map(|byte| char::from(b'a' + byte % 26))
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
    const STREAMED_FRAMES: usize = 120;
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
        // Loopback delivery can stall for 200 ms on a busy host.
        "ping_timeout_ms": 600,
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
async fn connect_failures_say_whether_the_network_was_unreachable() {
    // Accepts the connection into its backlog and never answers the upgrade.
    let silent = TcpListener::bind("127.0.0.1:0")
        .await
        .expect("bind silent server");
    let silent_address = silent.local_addr().expect("silent address");
    let refused_address = {
        let closed = TcpListener::bind("127.0.0.1:0").await.expect("bind port");
        closed.local_addr().expect("closed address")
    };
    let cases = [
        (
            "ws://codex-lb.invalid/v1/responses".to_owned(),
            Value::Null,
            10_000,
            json!("dns"),
        ),
        (
            format!("ws://{silent_address}/v1/responses"),
            json!("http://codex-lb.invalid:3128"),
            10_000,
            Value::Null,
        ),
        (
            format!("ws://{refused_address}/v1/responses"),
            Value::Null,
            10_000,
            Value::Null,
        ),
        (
            format!("ws://{silent_address}/v1/responses"),
            Value::Null,
            100,
            Value::Null,
        ),
    ];

    let (mut helper, mut stdin, mut lines) = start_helper().await;
    for (index, (url, proxy_url, connect_timeout_ms, network_failure)) in
        cases.into_iter().enumerate()
    {
        write_command(
            &mut stdin,
            &json!({
                "type": "websocket_connect",
                "request_id": format!("connect-{index}"),
                "url": url,
                "headers": [],
                "connect_timeout_ms": connect_timeout_ms,
                "max_message_bytes": 1_024,
                "ping_interval_ms": 20_000,
                "ping_timeout_ms": 120_000,
                "proxy_url": proxy_url
            }),
        )
        .await;
        let failure = read_event_within(
            &mut lines,
            Duration::from_secs(12),
            "connect failure timeout",
        )
        .await;
        assert_eq!(failure["type"], "websocket_error", "{url}");
        assert_eq!(failure["failure_phase"], "connect", "{url}");
        assert_eq!(failure["retryable_same_contract"], true, "{url}");
        assert_eq!(failure["network_failure"], network_failure, "{url}");
    }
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
/// exceeding `frame_limit` on the wire.
async fn assert_large_message_arrives_in_bounded_fragments(
    mut config: WebSocketConfig,
    upload: Message,
    frame_limit: usize,
) {
    let expected = upload.clone();
    let listener = TcpListener::bind("127.0.0.1:0")
        .await
        .expect("bind websocket server");
    let address = listener.local_addr().expect("server address");
    let (release_server, wait_for_release) = oneshot::channel::<()>();
    config.max_frame_size = Some(frame_limit);
    let server = tokio::spawn(async move {
        let (stream, _) = listener.accept().await.expect("accept websocket client");
        let mut websocket = accept_async_with_config(stream, Some(config))
            .await
            .expect("accept websocket handshake");
        let received = websocket
            .next()
            .await
            .expect("fragmented message")
            .expect("frames within the server frame limit");
        assert_eq!(received.len(), expected.len());
        assert!(received == expected, "reassembled message differs");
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

    let (command_type, payload) = match &upload {
        Message::Text(text) => ("websocket_send_text", text.as_bytes()),
        Message::Binary(data) => ("websocket_send_binary", data.as_ref()),
        other => panic!("unsupported upload: {other:?}"),
    };
    send_payload(&mut stdin, command_type, "fragment-test", "upload", payload).await;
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
    assert_large_message_arrives_in_bounded_fragments(
        WebSocketConfig::default(),
        Message::text(incompressible_text(3 * FRAGMENT_BYTES + 17)),
        FRAGMENT_BYTES,
    )
    .await;
}

#[tokio::test]
async fn large_message_fragments_share_the_negotiated_compression() {
    assert_large_message_arrives_in_bounded_fragments(
        deflate_server_config(),
        Message::text(incompressible_text(3 * FRAGMENT_BYTES + 17)),
        FRAGMENT_BYTES,
    )
    .await;
}

#[tokio::test]
async fn incompressible_fragments_grow_only_by_the_deflate_framing() {
    // The fragment size bounds the message bytes a frame carries. Deflate
    // stores data it cannot compress and adds a few bytes per stored block.
    const DEFLATE_FRAMING_BYTES: usize = 1024;
    let data: Vec<u8> = pseudo_random_bytes(3 * FRAGMENT_BYTES + 17).collect();
    assert_large_message_arrives_in_bounded_fragments(
        deflate_server_config(),
        Message::binary(data),
        FRAGMENT_BYTES + DEFLATE_FRAMING_BYTES,
    )
    .await;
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
        // Leave the upload and the helper's pings unread for longer than the
        // pong timeout in total, and speak to the helper halfway through.
        tokio::time::sleep(Duration::from_millis(600)).await;
        websocket
            .send(Message::text("during-upload"))
            .await
            .expect("send frame during the upload");
        tokio::time::sleep(Duration::from_millis(600)).await;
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
        "ping_timeout_ms": 1_000,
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

    // The pong deadline keeps running during the upload. The frame proved
    // the transport alive and restarted it, so the upload outlives the pings
    // the server left unanswered before that frame.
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
async fn message_arriving_during_a_send_waits_for_the_fragments_before_it() {
    const LARGE_BYTES: usize = 12 * FRAGMENT_BYTES;
    const UPLOAD_BYTES: usize = 4 * FRAGMENT_BYTES;
    let listener = TcpListener::bind("127.0.0.1:0")
        .await
        .expect("bind websocket server");
    let address = listener.local_addr().expect("server address");
    let server = tokio::spawn(async move {
        let (stream, _) = listener.accept().await.expect("accept websocket client");
        let mut websocket = accept_async_with_config(stream, None)
            .await
            .expect("accept websocket handshake");
        // The second message is on the wire before the upload is read, so the
        // helper meets it while the first one is still partly forwarded.
        websocket
            .send(Message::text("x".repeat(LARGE_BYTES)))
            .await
            .expect("send large message");
        websocket
            .send(Message::text("next"))
            .await
            .expect("send following message");
        let upload = websocket
            .next()
            .await
            .expect("uploaded message")
            .expect("read uploaded message");
        assert_eq!(upload.into_text().expect("text").len(), UPLOAD_BYTES);
        while let Some(Ok(_)) = websocket.next().await {}
    });

    let (mut helper, mut stdin, mut lines) = start_helper().await;
    let connect = json!({
        "type": "websocket_connect",
        "request_id": "fragment-order-test",
        "url": format!("ws://{address}/v1/responses"),
        "headers": [],
        "connect_timeout_ms": 2_000,
        "max_message_bytes": LARGE_BYTES,
        "ipc_fragments": true,
        "proxy_url": null
    });
    write_command(&mut stdin, &connect).await;
    let open = read_event(&mut lines, "open event timeout").await;
    assert_eq!(open["type"], "websocket_open");

    let first = read_event_within(&mut lines, Duration::from_secs(10), "fragment timeout").await;
    assert_eq!(first["type"], "websocket_text");
    assert_eq!(first["more"], true);
    send_text(
        &mut stdin,
        "fragment-order-test",
        "upload",
        &"y".repeat(UPLOAD_BYTES),
    )
    .await;

    let mut texts = vec![first["text"].as_str().expect("text").to_owned()];
    let mut more = true;
    let mut acknowledged = false;
    while !(acknowledged && texts.len() == 2) {
        let event = read_event_within(&mut lines, Duration::from_secs(10), "event timeout").await;
        if event["type"] == "websocket_sent" {
            assert_eq!(event["command_id"], "upload");
            acknowledged = true;
            continue;
        }
        assert_eq!(event["type"], "websocket_text");
        let text = event["text"].as_str().expect("text");
        if more {
            texts.last_mut().expect("message").push_str(text);
        } else {
            texts.push(text.to_owned());
        }
        more = event["more"].as_bool().unwrap_or(false);
    }
    assert!(!more);
    assert_eq!(texts[0].len(), LARGE_BYTES);
    assert!(texts[0].bytes().all(|byte| byte == b'x'));
    assert_eq!(texts[1], "next");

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
    assert_no_acknowledgement_follows(&mut lines).await;
    tokio::time::timeout(Duration::from_secs(2), helper.wait())
        .await
        .expect("helper exit timeout")
        .expect("wait for helper");
    release_server.send(()).expect("release websocket server");
    server.await.expect("websocket server task");
}

/// Read helper events until its output ends, asserting the upload was never acknowledged.
async fn assert_no_acknowledgement_follows(lines: &mut HelperLines) {
    while let Some(line) = tokio::time::timeout(Duration::from_secs(2), lines.next_line())
        .await
        .expect("helper output timeout")
        .expect("read native helper event")
    {
        let event: Value = serde_json::from_str(&line).expect("decode native helper event");
        assert_ne!(event["type"], "websocket_sent", "unexpected: {event}");
    }
}

#[tokio::test]
async fn silent_peer_during_a_blocked_send_emits_liveness_timeout() {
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
        // Stop reading: the upload blocks and no ping is answered.
        wait_for_release.await.expect("server release");
    });

    let (mut helper, mut stdin, mut lines) = start_helper().await;
    let connect = json!({
        "type": "websocket_connect",
        "request_id": "silent-peer-test",
        "url": format!("ws://{address}/v1/responses"),
        "headers": [],
        "connect_timeout_ms": 2_000,
        "max_message_bytes": 1_024,
        "ping_interval_ms": 50,
        "ping_timeout_ms": 200,
        "proxy_url": null
    });
    write_command(&mut stdin, &connect).await;
    let open = read_event(&mut lines, "open event timeout").await;
    assert_eq!(open["type"], "websocket_open");

    send_text(&mut stdin, "silent-peer-test", "start", "start").await;
    let started = read_event(&mut lines, "start acknowledgement timeout").await;
    assert_eq!(started["type"], "websocket_sent");

    send_text(
        &mut stdin,
        "silent-peer-test",
        "upload",
        &"x".repeat(UPLOAD_BYTES),
    )
    .await;

    let failure = read_event(&mut lines, "liveness event timeout").await;
    assert_eq!(failure["type"], "websocket_error", "unexpected: {failure}");
    assert_eq!(failure["failure_phase"], "liveness_timeout");

    drop(stdin);
    assert_no_acknowledgement_follows(&mut lines).await;
    tokio::time::timeout(Duration::from_secs(2), helper.wait())
        .await
        .expect("helper exit timeout")
        .expect("wait for helper");
    release_server.send(()).expect("release websocket server");
    server.await.expect("websocket server task");
}

#[tokio::test]
async fn peer_close_during_a_flowing_send_stops_the_upload() {
    const UPLOAD_BYTES: usize = 64 * FRAGMENT_BYTES;
    let listener = TcpListener::bind("127.0.0.1:0")
        .await
        .expect("bind websocket server");
    let address = listener.local_addr().expect("server address");
    let (release_server, mut wait_for_release) = oneshot::channel::<()>();
    let server = tokio::spawn(async move {
        let (stream, _) = listener.accept().await.expect("accept websocket client");
        // The server rejects the message once two fragments have arrived.
        let mut config = WebSocketConfig::default();
        config.max_message_size = Some(2 * FRAGMENT_BYTES);
        let mut websocket = accept_async_with_config(stream, Some(config))
            .await
            .expect("accept websocket handshake");
        loop {
            match websocket.next().await.expect("start message") {
                Ok(Message::Text(text)) if text.as_str() == "start" => break,
                Ok(_) => {}
                Err(error) => panic!("server read failed: {error}"),
            }
        }
        let rejected = websocket.next().await.expect("oversized message");
        assert!(rejected.is_err(), "unexpected: {rejected:?}");
        websocket
            .send(Message::Close(Some(CloseFrame {
                code: CloseCode::Size,
                reason: "message too big".into(),
            })))
            .await
            .expect("send close frame during the upload");
        // Keep draining the socket, so the helper's writes never block and
        // only its read ahead of a fragment can notice the close.
        let stream = websocket.get_mut();
        let mut discarded = vec![0_u8; 64 * 1024];
        loop {
            tokio::select! {
                _ = &mut wait_for_release => return,
                read = stream.read(&mut discarded) => {
                    if !matches!(read, Ok(1..)) {
                        break;
                    }
                }
            }
        }
        wait_for_release.await.expect("server release");
    });

    let (mut helper, mut stdin, mut lines) = start_helper().await;
    let connect = json!({
        "type": "websocket_connect",
        "request_id": "close-during-flow-test",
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

    send_text(&mut stdin, "close-during-flow-test", "start", "start").await;
    let started = read_event(&mut lines, "start acknowledgement timeout").await;
    assert_eq!(started["type"], "websocket_sent");

    send_text(
        &mut stdin,
        "close-during-flow-test",
        "upload",
        &"x".repeat(UPLOAD_BYTES),
    )
    .await;

    let closed = read_event(&mut lines, "close event timeout").await;
    assert_eq!(closed["type"], "websocket_close", "unexpected: {closed}");
    assert_eq!(closed["code"], 1009);
    assert_eq!(closed["close_frame_received"], true);

    drop(stdin);
    assert_no_acknowledgement_follows(&mut lines).await;
    tokio::time::timeout(Duration::from_secs(2), helper.wait())
        .await
        .expect("helper exit timeout")
        .expect("wait for helper");
    release_server.send(()).expect("release websocket server");
    server.await.expect("websocket server task");
}
