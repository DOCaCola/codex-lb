use std::future::poll_fn;
use std::sync::Arc;
use std::task::Poll;
use std::time::Duration;

use base64::Engine as _;
use codex_lb_protocol::{NativeEvent, NativeWebSocketRequest};
use codex_lb_responses::stream::interpret_websocket;
use futures_util::{SinkExt, StreamExt};
use rustls::ClientConfig;
use tokio::io::{AsyncRead, AsyncWrite};
use tokio::net::TcpStream;
use tokio::sync::mpsc;
use tokio_rustls::TlsConnector;
use tokio_tungstenite::Connector;
use tokio_tungstenite::client_async_tls_with_config;
use tokio_tungstenite::proxy::connect_via_proxy;
use tokio_tungstenite::tungstenite::client::IntoClientRequest;
use tokio_tungstenite::tungstenite::error::{ProtocolError, TlsError};
use tokio_tungstenite::tungstenite::handshake::client::Response as WebSocketResponse;
use tokio_tungstenite::tungstenite::http::HeaderName as WebSocketHeaderName;
use tokio_tungstenite::tungstenite::http::HeaderValue as WebSocketHeaderValue;
use tokio_tungstenite::tungstenite::protocol::frame::coding::{CloseCode, Data};
use tokio_tungstenite::tungstenite::protocol::frame::{Fragment, Frame};
use tokio_tungstenite::tungstenite::protocol::{CloseFrame, WebSocketConfig};
use tokio_tungstenite::tungstenite::proxy::ProxyConfig;
use tokio_tungstenite::tungstenite::{Error as WebSocketError, Message};
use tungstenite::Bytes;
use tungstenite::extensions::ExtensionsConfig;
use tungstenite::extensions::compression::deflate::DeflateConfig;
use url::Url;

use crate::http::{error_chain_has_invalid_certificate, variant_name};
use crate::roots::NativeRoots;
use crate::runtime::{Output, emit};

pub(crate) trait AsyncIo: AsyncRead + AsyncWrite + Send + Unpin {}

impl<T> AsyncIo for T where T: AsyncRead + AsyncWrite + Send + Unpin {}

pub(crate) type NativeWebSocket =
    tokio_tungstenite::WebSocketStream<tokio_tungstenite::MaybeTlsStream<Box<dyn AsyncIo>>>;

/// Largest frame a data message is written in, matching the Codex client.
const FRAGMENT_BYTES: usize = 1024 * 1024;

pub(crate) enum WebSocketCommand {
    Send {
        command_id: String,
        message: Message,
    },
    Close {
        command_id: String,
        code: u16,
        reason: String,
    },
}

#[derive(Debug)]
pub(crate) enum NativeWebSocketFailure {
    Connect(WebSocketError),
    WebSocket(WebSocketError),
    Timeout,
    LivenessTimeout,
    Output(std::io::Error),
}

impl std::fmt::Display for NativeWebSocketFailure {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Connect(error) => write!(formatter, "{error}"),
            Self::WebSocket(error) => write!(formatter, "{error}"),
            Self::Timeout => formatter.write_str("websocket connect timed out"),
            Self::LivenessTimeout => formatter.write_str("websocket pong timed out"),
            Self::Output(error) => write!(formatter, "{error}"),
        }
    }
}

impl std::error::Error for NativeWebSocketFailure {}

impl From<WebSocketError> for NativeWebSocketFailure {
    fn from(error: WebSocketError) -> Self {
        Self::WebSocket(error)
    }
}

impl From<std::io::Error> for NativeWebSocketFailure {
    fn from(error: std::io::Error) -> Self {
        Self::Output(error)
    }
}

/// Split a data message into the frames it is written in.
///
/// A message above `FRAGMENT_BYTES` becomes continuation fragments that share
/// one compression context, so a large request never occupies the socket as a
/// single frame.
fn message_frames(message: Message) -> impl Iterator<Item = Message> {
    let (whole, mut opcode, mut data) = match message {
        Message::Text(text) if text.len() > FRAGMENT_BYTES => (None, Data::Text, Bytes::from(text)),
        Message::Binary(data) if data.len() > FRAGMENT_BYTES => (None, Data::Binary, data),
        message => (Some(message), Data::Continue, Bytes::new()),
    };
    whole.into_iter().chain(std::iter::from_fn(move || {
        if data.is_empty() {
            return None;
        }
        let payload = data.split_to(data.len().min(FRAGMENT_BYTES));
        let fragment = if data.is_empty() {
            Fragment::Final
        } else {
            Fragment::More
        };
        let frame = Frame::message_fragment(payload, opcode, fragment);
        opcode = Data::Continue;
        Some(Message::Frame(frame))
    }))
}

enum WriteProgress {
    Flushed,
    Inbound(Option<Result<Message, WebSocketError>>),
}

/// Write and flush one frame, yielding any inbound frame that arrives first.
///
/// A large upload spans many writes. Reading between them keeps pongs and
/// early server frames moving instead of leaving them unread until the last
/// byte is flushed.
async fn write_frame(
    websocket: &mut NativeWebSocket,
    frame: &mut Option<Message>,
) -> Result<WriteProgress, WebSocketError> {
    poll_fn(|cx| {
        if frame.is_some()
            && let Poll::Ready(ready) = websocket.poll_ready_unpin(cx)
        {
            ready?;
            let frame = frame.take().expect("pending websocket frame");
            websocket.start_send_unpin(frame)?;
        }
        if frame.is_none()
            && let Poll::Ready(flushed) = websocket.poll_flush_unpin(cx)
        {
            return Poll::Ready(flushed.map(|()| WriteProgress::Flushed));
        }
        websocket
            .poll_next_unpin(cx)
            .map(|inbound| Ok(WriteProgress::Inbound(inbound)))
    })
    .await
}

enum Inbound {
    Relayed,
    Ping(Bytes),
    Closed,
}

enum SendOutcome {
    Sent,
    /// The peer closed the connection before the message was flushed.
    Closed,
    Failed(WebSocketError),
}

/// Write one message, relaying the inbound frames that arrive during the upload.
async fn send_message(
    websocket: &mut NativeWebSocket,
    message: Message,
    request: &NativeWebSocketRequest,
    output: &Output,
    awaiting_pong: &mut bool,
) -> Result<SendOutcome, NativeWebSocketFailure> {
    for frame in message_frames(message) {
        let mut frame = Some(frame);
        loop {
            match write_frame(websocket, &mut frame).await {
                Ok(WriteProgress::Flushed) => break,
                Ok(WriteProgress::Inbound(inbound)) => {
                    if matches!(inbound, Some(Ok(_))) {
                        *awaiting_pong = false;
                    }
                    // Tungstenite queues the pong for a ping it reads. The
                    // write in progress flushes it.
                    if let Inbound::Closed = relay_inbound(inbound, request, output).await? {
                        return Ok(SendOutcome::Closed);
                    }
                }
                Err(error) => return Ok(SendOutcome::Failed(error)),
            }
        }
    }
    Ok(SendOutcome::Sent)
}

/// Forward one inbound frame to the proxy.
async fn relay_inbound(
    inbound: Option<Result<Message, WebSocketError>>,
    request: &NativeWebSocketRequest,
    output: &Output,
) -> Result<Inbound, NativeWebSocketFailure> {
    let request_id = &request.request_id;
    match inbound {
        Some(Ok(Message::Text(text))) => {
            let text = text.to_string();
            let event = request
                .interpret_responses
                .then(|| interpret_websocket(&text))
                .flatten();
            if let Some(event) = event {
                emit(
                    output,
                    &NativeEvent::WebsocketResponsesText {
                        request_id: request_id.clone(),
                        text,
                        event_type: event.event_type,
                        payload: event.payload,
                        payload_response_id: event.payload_response_id,
                        sequence_number: event.sequence_number,
                    },
                )
                .await?;
            } else {
                emit(
                    output,
                    &NativeEvent::WebsocketText {
                        request_id: request_id.clone(),
                        text,
                    },
                )
                .await?;
            }
            Ok(Inbound::Relayed)
        }
        Some(Ok(Message::Binary(data))) => {
            emit(
                output,
                &NativeEvent::WebsocketBinary {
                    request_id: request_id.clone(),
                    data: base64::engine::general_purpose::STANDARD.encode(data),
                },
            )
            .await?;
            Ok(Inbound::Relayed)
        }
        Some(Ok(Message::Ping(payload))) => Ok(Inbound::Ping(payload)),
        Some(Ok(Message::Pong(_) | Message::Frame(_))) => Ok(Inbound::Relayed),
        Some(Ok(Message::Close(frame))) => {
            let (code, reason) = frame
                .map(|frame| {
                    (
                        Some(u16::from(frame.code)),
                        (!frame.reason.is_empty()).then(|| frame.reason.to_string()),
                    )
                })
                .unwrap_or((None, None));
            emit(
                output,
                &NativeEvent::WebsocketClose {
                    request_id: request_id.clone(),
                    code,
                    reason,
                    close_frame_received: true,
                },
            )
            .await?;
            Ok(Inbound::Closed)
        }
        Some(Err(error)) => Err(error.into()),
        None => {
            emit(
                output,
                &NativeEvent::WebsocketClose {
                    request_id: request_id.clone(),
                    code: None,
                    reason: None,
                    close_frame_received: false,
                },
            )
            .await?;
            Ok(Inbound::Closed)
        }
    }
}

pub(crate) async fn execute_websocket(
    request: NativeWebSocketRequest,
    mut commands: mpsc::Receiver<WebSocketCommand>,
    output: &Output,
    roots: &NativeRoots,
) -> Result<(), NativeWebSocketFailure> {
    let request_id = request.request_id.clone();
    let connect_timeout = Duration::from_millis(request.connect_timeout_ms);
    let connected =
        tokio::time::timeout(connect_timeout, connect_native_websocket(&request, roots))
            .await
            .map_err(|_| NativeWebSocketFailure::Timeout)?
            .map_err(NativeWebSocketFailure::Connect)?;
    let (mut websocket, response) = connected;
    let response_headers = websocket_headers(response.headers());
    emit(
        output,
        &NativeEvent::WebsocketOpen {
            request_id: request_id.clone(),
            status: response.status().as_u16(),
            headers: response_headers,
        },
    )
    .await?;

    let ping_interval = request.ping_interval_ms.map(Duration::from_millis);
    let ping_timeout = request.ping_timeout_ms.map(Duration::from_millis);
    let dormant_timer = Duration::from_secs(100 * 365 * 24 * 60 * 60);
    let mut next_ping = Box::pin(tokio::time::sleep(ping_interval.unwrap_or(dormant_timer)));
    let mut pong_deadline = Box::pin(tokio::time::sleep(dormant_timer));
    let mut ping_sequence = 0_u64;
    let mut awaiting_pong = false;

    loop {
        tokio::select! {
            _ = &mut next_ping, if ping_interval.is_some() => {
                let interval = ping_interval.expect("guarded ping interval");
                next_ping.as_mut().reset(tokio::time::Instant::now() + interval);
                if !awaiting_pong {
                    ping_sequence = ping_sequence.wrapping_add(1);
                    let payload = Bytes::copy_from_slice(&ping_sequence.to_be_bytes());
                    websocket.send(Message::Ping(payload)).await?;
                    if let Some(timeout) = ping_timeout {
                        awaiting_pong = true;
                        pong_deadline.as_mut().reset(tokio::time::Instant::now() + timeout);
                    }
                }
            }
            _ = &mut pong_deadline, if awaiting_pong => {
                return Err(NativeWebSocketFailure::LivenessTimeout);
            }
            command = commands.recv() => {
                let Some(command) = command else {
                    return Ok(());
                };
                match command {
                    WebSocketCommand::Send { command_id, message } => {
                        let sent = send_message(
                            &mut websocket,
                            message,
                            &request,
                            output,
                            &mut awaiting_pong,
                        )
                        .await?;
                        match sent {
                            SendOutcome::Sent => {
                                emit(
                                    output,
                                    &NativeEvent::WebsocketSent {
                                        request_id: request_id.clone(),
                                        command_id,
                                    },
                                ).await?;
                            }
                            SendOutcome::Closed => return Ok(()),
                            SendOutcome::Failed(error) => {
                                emit_websocket_error(
                                    output,
                                    &request_id,
                                    Some(command_id),
                                    &NativeWebSocketFailure::WebSocket(error),
                                ).await?;
                                return Ok(());
                            }
                        }
                    }
                    WebSocketCommand::Close { command_id, code, reason } => {
                        let frame = CloseFrame {
                            code: CloseCode::from(code),
                            reason: reason.clone().into(),
                        };
                        match websocket.send(Message::Close(Some(frame))).await {
                            Ok(()) => {
                                emit(
                                    output,
                                    &NativeEvent::WebsocketSent {
                                        request_id: request_id.clone(),
                                        command_id,
                                    },
                                ).await?;
                                emit(
                                    output,
                                    &NativeEvent::WebsocketClose {
                                        request_id,
                                        code: Some(code),
                                        reason: (!reason.is_empty()).then_some(reason),
                                        close_frame_received: false,
                                    },
                                ).await?;
                                return Ok(());
                            }
                            Err(error) => {
                                emit_websocket_error(
                                    output,
                                    &request_id,
                                    Some(command_id),
                                    &NativeWebSocketFailure::WebSocket(error),
                                ).await?;
                                return Ok(());
                            }
                        }
                    }
                }
            }
            incoming = websocket.next() => {
                // Any inbound frame proves the transport is alive. A pong
                // queued behind streamed output must not trip the watchdog.
                if matches!(incoming, Some(Ok(_))) {
                    awaiting_pong = false;
                }
                match relay_inbound(incoming, &request, output).await? {
                    Inbound::Relayed => {}
                    Inbound::Ping(payload) => websocket.send(Message::Pong(payload)).await?,
                    Inbound::Closed => return Ok(()),
                }
            }
        }
    }
}

pub(crate) async fn connect_native_websocket(
    native_request: &NativeWebSocketRequest,
    roots: &NativeRoots,
) -> Result<(NativeWebSocket, WebSocketResponse), WebSocketError> {
    let mut request = native_request.url.as_str().into_client_request()?;
    for (name, value) in &native_request.headers {
        request.headers_mut().append(
            WebSocketHeaderName::from_bytes(name.as_bytes())?,
            WebSocketHeaderValue::from_str(value)?,
        );
    }

    let host = request
        .uri()
        .host()
        .ok_or(tokio_tungstenite::tungstenite::error::UrlError::NoHostName)?
        .to_owned();
    let port = request
        .uri()
        .port_u16()
        .or_else(|| match request.uri().scheme_str() {
            Some("ws") => Some(80),
            Some("wss") => Some(443),
            _ => None,
        })
        .ok_or(tokio_tungstenite::tungstenite::error::UrlError::UnsupportedUrlScheme)?;

    let tls_config = native_tls_config(roots)?;
    let stream: Box<dyn AsyncIo> = match native_request.proxy_url.as_deref() {
        None => Box::new(TcpStream::connect(host_port(&host, port)).await?),
        Some(proxy_url) => {
            let proxy = ProxyEndpoint::parse(proxy_url)?;
            let stream = TcpStream::connect(proxy.config.authority()).await?;
            let stream: Box<dyn AsyncIo> = if proxy.tls {
                let server_name = rustls::pki_types::ServerName::try_from(
                    proxy.config.host.clone(),
                )
                .map_err(|_| tokio_tungstenite::tungstenite::error::TlsError::InvalidDnsName)?;
                Box::new(
                    TlsConnector::from(tls_config.clone())
                        .connect(server_name, stream)
                        .await
                        .map_err(WebSocketError::Io)?,
                )
            } else {
                Box::new(stream)
            };
            Box::new(connect_via_proxy(stream, &proxy.config, &host, port).await?)
        }
    };

    client_async_tls_with_config(
        request,
        stream,
        Some(native_websocket_config(native_request.max_message_bytes)),
        Some(Connector::Rustls(tls_config)),
    )
    .await
}

pub(crate) fn native_websocket_config(max_message_bytes: usize) -> WebSocketConfig {
    let mut extensions = ExtensionsConfig::default();
    extensions.permessage_deflate = Some(DeflateConfig::default());
    let mut config = WebSocketConfig::default();
    config.max_message_size = Some(max_message_bytes);
    config.extensions = extensions;
    config
}

fn native_tls_config(roots: &NativeRoots) -> Result<Arc<ClientConfig>, WebSocketError> {
    if roots.store().is_empty() {
        return Err(WebSocketError::Io(std::io::Error::other(
            "native certificate store is empty",
        )));
    }
    Ok(Arc::new(
        ClientConfig::builder()
            .with_root_certificates(roots.store().clone())
            .with_no_client_auth(),
    ))
}

#[derive(Debug)]
struct ProxyEndpoint {
    config: ProxyConfig,
    tls: bool,
}

impl ProxyEndpoint {
    fn parse(value: &str) -> Result<Self, WebSocketError> {
        let mut url = Url::parse(value).map_err(|_| invalid_proxy_config())?;
        let tls = url.scheme() == "https";
        if tls {
            let port = url
                .port_or_known_default()
                .ok_or_else(invalid_proxy_config)?;
            url.set_scheme("http").map_err(|_| invalid_proxy_config())?;
            url.set_port(Some(port))
                .map_err(|_| invalid_proxy_config())?;
        }
        let config = ProxyConfig::parse(url.as_str()).map_err(|_| invalid_proxy_config())?;
        Ok(Self { config, tls })
    }
}

fn invalid_proxy_config() -> WebSocketError {
    WebSocketError::Url(
        tokio_tungstenite::tungstenite::error::UrlError::InvalidProxyConfig(
            "<redacted>".to_owned(),
        ),
    )
}

fn host_port(host: &str, port: u16) -> String {
    if host.contains(':') && !host.starts_with('[') {
        format!("[{host}]:{port}")
    } else {
        format!("{host}:{port}")
    }
}

fn websocket_headers(
    headers: &tokio_tungstenite::tungstenite::http::HeaderMap,
) -> Vec<(String, String)> {
    headers
        .iter()
        .map(|(name, value)| {
            (
                name.as_str().to_owned(),
                String::from_utf8_lossy(value.as_bytes()).into_owned(),
            )
        })
        .collect()
}

pub(crate) async fn emit_websocket_setup_error(
    output: &Output,
    request_id: &str,
    command_id: Option<String>,
    message: &str,
) -> Result<(), std::io::Error> {
    emit(
        output,
        &NativeEvent::WebsocketError {
            request_id: request_id.to_owned(),
            command_id,
            message: message.to_owned(),
            failure_phase: "setup".to_owned(),
            failure_detail: None,
            retryable_same_contract: false,
            is_tls_verification_failure: false,
            status: None,
            headers: Vec::new(),
            body: None,
        },
    )
    .await
}

pub(crate) async fn emit_websocket_error(
    output: &Output,
    request_id: &str,
    command_id: Option<String>,
    failure: &NativeWebSocketFailure,
) -> Result<(), std::io::Error> {
    let (message, phase, retryable, tls_verification, status, headers, body) = match failure {
        NativeWebSocketFailure::Timeout => (
            "native websocket connection timed out",
            "connect",
            true,
            false,
            None,
            Vec::new(),
            None,
        ),
        NativeWebSocketFailure::LivenessTimeout => (
            "native websocket pong timed out",
            "liveness_timeout",
            false,
            false,
            None,
            Vec::new(),
            None,
        ),
        NativeWebSocketFailure::Connect(WebSocketError::Http(response)) => (
            "native websocket handshake failed",
            "connect",
            false,
            false,
            Some(response.status().as_u16()),
            websocket_headers(response.headers()),
            response
                .body()
                .as_ref()
                .map(|body| base64::engine::general_purpose::STANDARD.encode(body)),
        ),
        NativeWebSocketFailure::Connect(WebSocketError::Io(_)) => {
            let tls_verification = websocket_tls_verification_failure(failure);
            (
                "native websocket transport failed",
                "connect",
                !tls_verification,
                tls_verification,
                None,
                Vec::new(),
                None,
            )
        }
        NativeWebSocketFailure::Connect(_) => {
            let tls_verification = websocket_tls_verification_failure(failure);
            (
                "native websocket connection failed",
                "connect",
                !tls_verification,
                tls_verification,
                None,
                Vec::new(),
                None,
            )
        }
        NativeWebSocketFailure::WebSocket(WebSocketError::Io(_))
        | NativeWebSocketFailure::WebSocket(WebSocketError::Protocol(
            ProtocolError::ResetWithoutClosingHandshake,
        )) => (
            "native websocket transport failed",
            "transport",
            false,
            websocket_tls_verification_failure(failure),
            None,
            Vec::new(),
            None,
        ),
        NativeWebSocketFailure::WebSocket(_) => (
            "native websocket protocol failed",
            "protocol",
            false,
            websocket_tls_verification_failure(failure),
            None,
            Vec::new(),
            None,
        ),
        NativeWebSocketFailure::Output(_) => (
            "native helper output failed",
            "helper_write",
            false,
            false,
            None,
            Vec::new(),
            None,
        ),
    };
    emit(
        output,
        &NativeEvent::WebsocketError {
            request_id: request_id.to_owned(),
            command_id,
            message: message.to_owned(),
            failure_phase: phase.to_owned(),
            failure_detail: websocket_failure_detail(failure),
            retryable_same_contract: retryable,
            is_tls_verification_failure: tls_verification,
            status,
            headers,
            body,
        },
    )
    .await
}

fn websocket_tls_verification_failure(failure: &NativeWebSocketFailure) -> bool {
    match failure {
        NativeWebSocketFailure::Connect(WebSocketError::Tls(TlsError::Rustls(error)))
        | NativeWebSocketFailure::WebSocket(WebSocketError::Tls(TlsError::Rustls(error))) => {
            matches!(error.as_ref(), rustls::Error::InvalidCertificate(_))
        }
        NativeWebSocketFailure::Connect(error) | NativeWebSocketFailure::WebSocket(error) => {
            error_chain_has_invalid_certificate(error)
        }
        _ => false,
    }
}

/// The failure's underlying error, named by variant only. Payloads (URLs,
/// header values, frame contents) never cross into the detail.
fn websocket_failure_detail(failure: &NativeWebSocketFailure) -> Option<String> {
    match failure {
        NativeWebSocketFailure::Connect(error) | NativeWebSocketFailure::WebSocket(error) => {
            Some(websocket_error_detail(error))
        }
        NativeWebSocketFailure::Output(error) => {
            Some(format!("io_{}", variant_name(&error.kind())))
        }
        NativeWebSocketFailure::Timeout | NativeWebSocketFailure::LivenessTimeout => None,
    }
}

fn websocket_error_detail(error: &WebSocketError) -> String {
    match error {
        WebSocketError::Io(error) => format!("io_{}", variant_name(&error.kind())),
        WebSocketError::Protocol(error) => format!("protocol_{}", variant_name(error)),
        WebSocketError::Capacity(error) => format!("capacity_{}", variant_name(error)),
        WebSocketError::Tls(error) => format!("tls_{}", variant_name(error)),
        error => variant_name(error),
    }
}
