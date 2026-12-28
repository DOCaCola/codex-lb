use std::future::poll_fn;
use std::pin::Pin;
use std::sync::Arc;
use std::task::Poll;
use std::time::Duration;

use base64::Engine as _;
use codex_lb_protocol::{NativeEvent, NativeWebSocketRequest, NetworkFailure};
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
use tokio_tungstenite::tungstenite::handshake::client::Request as WebSocketRequest;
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

use crate::http::{error_chain_has_invalid_certificate, is_route_failure, variant_name};
use crate::roots::NativeRoots;
use crate::runtime::{Output, emit};

pub(crate) trait AsyncIo: AsyncRead + AsyncWrite + Send + Unpin {}

impl<T> AsyncIo for T where T: AsyncRead + AsyncWrite + Send + Unpin {}

pub(crate) type NativeWebSocket =
    tokio_tungstenite::WebSocketStream<tokio_tungstenite::MaybeTlsStream<Box<dyn AsyncIo>>>;

/// Largest frame a data message is written in, matching the Codex client.
///
/// The bound applies to the message bytes a frame carries. A negotiated
/// compression extension encodes those bytes afterwards, so incompressible
/// data can occupy a few more bytes on the wire.
const FRAGMENT_BYTES: usize = 1024 * 1024;
/// Inbound frames read ahead of each fragment of an upload.
const INBOUND_FRAMES_BEFORE_FRAGMENT: usize = 32;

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
    /// The connection attempt never reached the host; a timeout has no error.
    Network(NetworkFailure, Option<std::io::Error>),
    WebSocket(WebSocketError),
    Timeout,
    LivenessTimeout,
    Output(std::io::Error),
}

impl std::fmt::Display for NativeWebSocketFailure {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Connect(error) => write!(formatter, "{error}"),
            Self::Network(failure, _) => write!(formatter, "websocket connect failed: {failure:?}"),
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
/// A large upload spans many frames. The socket is read before each frame
/// starts, as the Codex client does, so a close or an error the peer sent in
/// reply to earlier frames ends the upload. Once the frame is started the
/// write goes first and the socket is read whenever the write blocks.
/// `control` is a ping that came due and is written ahead of the frame.
async fn write_frame(
    websocket: &mut NativeWebSocket,
    control: &mut Option<Message>,
    frame: &mut Option<Message>,
    read_ahead: &mut usize,
) -> Result<WriteProgress, WebSocketError> {
    poll_fn(|cx| {
        if frame.is_some() && *read_ahead > 0 {
            if let Poll::Ready(inbound) = websocket.poll_next_unpin(cx) {
                *read_ahead -= 1;
                return Poll::Ready(Ok(WriteProgress::Inbound(inbound)));
            }
            *read_ahead = 0;
        }
        while control.is_some() || frame.is_some() {
            let Poll::Ready(ready) = websocket.poll_ready_unpin(cx) else {
                break;
            };
            ready?;
            let next = control
                .take()
                .or_else(|| frame.take())
                .expect("pending websocket frame");
            websocket.start_send_unpin(next)?;
        }
        if control.is_none()
            && frame.is_none()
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

/// Ping schedule and pong deadline of one connection.
///
/// Any inbound frame proves the transport is alive, so a pong queued behind
/// streamed output does not trip the deadline.
struct Liveness {
    ping_interval: Option<Duration>,
    ping_timeout: Option<Duration>,
    next_ping: Pin<Box<tokio::time::Sleep>>,
    pong_deadline: Pin<Box<tokio::time::Sleep>>,
    ping_sequence: u64,
    awaiting_pong: bool,
}

impl Liveness {
    fn new(request: &NativeWebSocketRequest) -> Self {
        let ping_interval = request.ping_interval_ms.map(Duration::from_millis);
        let dormant_timer = Duration::from_secs(100 * 365 * 24 * 60 * 60);
        Self {
            ping_interval,
            ping_timeout: request.ping_timeout_ms.map(Duration::from_millis),
            next_ping: Box::pin(tokio::time::sleep(ping_interval.unwrap_or(dormant_timer))),
            pong_deadline: Box::pin(tokio::time::sleep(dormant_timer)),
            ping_sequence: 0,
            awaiting_pong: false,
        }
    }

    fn inbound_frame(&mut self) {
        self.awaiting_pong = false;
    }

    /// Schedule the following ping and return the one to write now.
    ///
    /// The pong deadline starts here. During an upload the ping is written
    /// ahead of the next fragment, and a peer that lets neither the upload
    /// progress nor any frame arrive within the deadline is not alive.
    fn ping_due(&mut self) -> Option<Message> {
        let interval = self.ping_interval.expect("guarded ping interval");
        let now = tokio::time::Instant::now();
        self.next_ping.as_mut().reset(now + interval);
        if self.awaiting_pong {
            return None;
        }
        self.ping_sequence = self.ping_sequence.wrapping_add(1);
        if let Some(timeout) = self.ping_timeout {
            self.awaiting_pong = true;
            self.pong_deadline.as_mut().reset(now + timeout);
        }
        Some(Message::Ping(Bytes::copy_from_slice(
            &self.ping_sequence.to_be_bytes(),
        )))
    }
}

/// Write one message, relaying the inbound frames that arrive during the upload.
async fn send_message(
    websocket: &mut NativeWebSocket,
    message: Message,
    relay: &mut Relay<'_>,
    liveness: &mut Liveness,
) -> Result<SendOutcome, NativeWebSocketFailure> {
    let mut ping = None;
    for (index, frame) in message_frames(message).enumerate() {
        if index > 0 {
            // An upload whose writes never block would keep this task
            // running without the runtime polling for socket readiness.
            // Yielding lets the read ahead of the fragment see what the
            // peer has sent since the previous one.
            tokio::task::yield_now().await;
        }
        let mut frame = Some(frame);
        let mut read_ahead = INBOUND_FRAMES_BEFORE_FRAGMENT;
        loop {
            let progress = tokio::select! {
                biased;
                _ = &mut liveness.pong_deadline, if liveness.awaiting_pong => {
                    return Err(NativeWebSocketFailure::LivenessTimeout);
                }
                _ = &mut liveness.next_ping, if liveness.ping_interval.is_some() => {
                    if let Some(due) = liveness.ping_due() {
                        ping = Some(due);
                    }
                    continue;
                }
                progress = write_frame(websocket, &mut ping, &mut frame, &mut read_ahead) => progress,
            };
            match progress {
                Ok(WriteProgress::Flushed) => break,
                Ok(WriteProgress::Inbound(inbound)) => {
                    if matches!(inbound, Some(Ok(_))) {
                        liveness.inbound_frame();
                    }
                    // Tungstenite queues the pong for a ping it reads. The
                    // write in progress flushes it.
                    let relayed = relay.inbound(inbound).await?;
                    // The upload may take long; the message must not wait for it.
                    relay.finish().await?;
                    if let Inbound::Closed = relayed {
                        return Ok(SendOutcome::Closed);
                    }
                }
                Err(error) => return Ok(SendOutcome::Failed(error)),
            }
        }
    }
    Ok(SendOutcome::Sent)
}

/// The part of an opaque message that has not been forwarded yet.
enum PartialMessage {
    Text { text: String, forwarded: usize },
    Binary(Bytes),
}

impl PartialMessage {
    /// Split off the next IPC event and the remainder that follows it.
    fn next_fragment(
        self,
        request_id: &str,
        text_bytes: usize,
        binary_bytes: usize,
    ) -> (NativeEvent, Option<Self>) {
        match self {
            Self::Text { text, forwarded } => {
                let end = text.floor_char_boundary(forwarded.saturating_add(text_bytes));
                let more = end < text.len();
                let event = NativeEvent::WebsocketText {
                    request_id: request_id.to_owned(),
                    text: text[forwarded..end].to_owned(),
                    more,
                };
                let rest = more.then_some(Self::Text {
                    text,
                    forwarded: end,
                });
                (event, rest)
            }
            Self::Binary(mut data) => {
                let chunk = data.split_to(data.len().min(binary_bytes));
                let more = !data.is_empty();
                let event = NativeEvent::WebsocketBinary {
                    request_id: request_id.to_owned(),
                    data: base64::engine::general_purpose::STANDARD.encode(chunk),
                    more,
                };
                (event, more.then_some(Self::Binary(data)))
            }
        }
    }
}

/// Forwards inbound frames to the proxy.
///
/// A large opaque message leaves in several IPC events, and acknowledgements
/// may go out between them. The next inbound message may not, so forwarding
/// one first finishes the message before it.
struct Relay<'a> {
    request: &'a NativeWebSocketRequest,
    output: &'a Output,
    partial: Option<PartialMessage>,
}

impl Relay<'_> {
    /// Forward the next fragment of the partly forwarded message, if any.
    async fn next_fragment(&mut self) -> Result<(), std::io::Error> {
        let Some(partial) = self.partial.take() else {
            return Ok(());
        };
        // Older protocol-v1 clients ignore capabilities they do not recognize.
        // Only connections that opted in can receive fragments.
        let (text_bytes, binary_bytes) = if self.request.ipc_fragments {
            (IPC_TEXT_CHUNK_BYTES, IPC_BINARY_CHUNK_BYTES)
        } else {
            (usize::MAX, usize::MAX)
        };
        let (event, rest) =
            partial.next_fragment(&self.request.request_id, text_bytes, binary_bytes);
        self.partial = rest;
        emit(self.output, &event).await
    }

    /// Forward everything left of the partly forwarded message.
    async fn finish(&mut self) -> Result<(), std::io::Error> {
        while self.partial.is_some() {
            self.next_fragment().await?;
        }
        Ok(())
    }

    /// Forward one inbound frame, of an opaque message only the first fragment.
    async fn inbound(
        &mut self,
        inbound: Option<Result<Message, WebSocketError>>,
    ) -> Result<Inbound, NativeWebSocketFailure> {
        self.finish().await?;
        let request_id = &self.request.request_id;
        match inbound {
            Some(Ok(Message::Text(text))) => {
                let text = text.to_string();
                let event = self
                    .request
                    .interpret_responses
                    .then(|| interpret_websocket(&text))
                    .flatten();
                if let Some(event) = event {
                    emit(
                        self.output,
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
                    self.partial = Some(PartialMessage::Text { text, forwarded: 0 });
                    self.next_fragment().await?;
                }
                Ok(Inbound::Relayed)
            }
            Some(Ok(Message::Binary(data))) => {
                self.partial = Some(PartialMessage::Binary(data));
                self.next_fragment().await?;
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
                    self.output,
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
                    self.output,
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
}

/// Carry out one proxy command. Returns whether the connection stays open.
async fn execute_command(
    websocket: &mut NativeWebSocket,
    command: WebSocketCommand,
    relay: &mut Relay<'_>,
    liveness: &mut Liveness,
) -> Result<bool, NativeWebSocketFailure> {
    let output = relay.output;
    let request_id = &relay.request.request_id;
    match command {
        WebSocketCommand::Send {
            command_id,
            message,
        } => {
            let sent = send_message(websocket, message, relay, liveness).await;
            if !matches!(sent, Ok(SendOutcome::Sent)) {
                // The connection ends here. A message that arrived in full
                // before that still belongs to the proxy.
                relay.finish().await?;
            }
            match sent? {
                SendOutcome::Sent => {
                    emit(
                        output,
                        &NativeEvent::WebsocketSent {
                            request_id: request_id.clone(),
                            command_id,
                        },
                    )
                    .await?;
                    Ok(true)
                }
                SendOutcome::Closed => Ok(false),
                SendOutcome::Failed(error) => {
                    emit_websocket_error(
                        output,
                        request_id,
                        Some(command_id),
                        &NativeWebSocketFailure::WebSocket(error),
                    )
                    .await?;
                    Ok(false)
                }
            }
        }
        WebSocketCommand::Close {
            command_id,
            code,
            reason,
        } => {
            let frame = CloseFrame {
                code: CloseCode::from(code),
                reason: reason.clone().into(),
            };
            if let Err(error) = websocket.send(Message::Close(Some(frame))).await {
                emit_websocket_error(
                    output,
                    request_id,
                    Some(command_id),
                    &NativeWebSocketFailure::WebSocket(error),
                )
                .await?;
                return Ok(false);
            }
            emit(
                output,
                &NativeEvent::WebsocketSent {
                    request_id: request_id.clone(),
                    command_id,
                },
            )
            .await?;
            emit(
                output,
                &NativeEvent::WebsocketClose {
                    request_id: request_id.clone(),
                    code: Some(code),
                    reason: (!reason.is_empty()).then_some(reason),
                    close_frame_received: false,
                },
            )
            .await?;
            Ok(false)
        }
    }
}

pub(crate) async fn execute_websocket(
    request: NativeWebSocketRequest,
    mut commands: mpsc::Receiver<WebSocketCommand>,
    output: &Output,
    roots: &NativeRoots,
) -> Result<(), NativeWebSocketFailure> {
    let (mut websocket, response) = connect_native_websocket(&request, roots).await?;
    let response_headers = websocket_headers(response.headers());
    emit(
        output,
        &NativeEvent::WebsocketOpen {
            request_id: request.request_id.clone(),
            status: response.status().as_u16(),
            headers: response_headers,
        },
    )
    .await?;

    let mut liveness = Liveness::new(&request);
    let mut relay = Relay {
        request: &request,
        output,
        partial: None,
    };

    loop {
        // One queued command per fragment lets sends and the delivery of a
        // large message both make progress.
        if relay.partial.is_some() {
            match commands.try_recv() {
                Ok(command) => {
                    if !execute_command(&mut websocket, command, &mut relay, &mut liveness).await? {
                        return Ok(());
                    }
                }
                Err(mpsc::error::TryRecvError::Empty) => {}
                Err(mpsc::error::TryRecvError::Disconnected) => return Ok(()),
            }
            relay.next_fragment().await?;
            continue;
        }
        tokio::select! {
            _ = &mut liveness.next_ping, if liveness.ping_interval.is_some() => {
                if let Some(ping) = liveness.ping_due() {
                    websocket.send(ping).await?;
                }
            }
            _ = &mut liveness.pong_deadline, if liveness.awaiting_pong => {
                return Err(NativeWebSocketFailure::LivenessTimeout);
            }
            command = commands.recv() => {
                let Some(command) = command else {
                    return Ok(());
                };
                if !execute_command(&mut websocket, command, &mut relay, &mut liveness).await? {
                    return Ok(());
                }
            }
            incoming = websocket.next() => {
                // Any inbound frame proves the transport is alive. A pong
                // queued behind streamed output must not trip the watchdog.
                if matches!(incoming, Some(Ok(_))) {
                    liveness.inbound_frame();
                }
                match relay.inbound(incoming).await? {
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
) -> Result<(NativeWebSocket, WebSocketResponse), NativeWebSocketFailure> {
    let deadline =
        tokio::time::Instant::now() + Duration::from_millis(native_request.connect_timeout_ms);
    let (request, host, port) =
        websocket_upgrade_request(native_request).map_err(NativeWebSocketFailure::Connect)?;
    let tls_config = native_tls_config(roots).map_err(NativeWebSocketFailure::Connect)?;
    // A direct dial has its own stage: running out of time there means the
    // host was never reached, while a later timeout is the upstream's.
    let stream: Box<dyn AsyncIo> = match native_request.proxy_url.as_deref() {
        None => Box::new(
            tokio::time::timeout_at(deadline, dial(&host_port(&host, port)))
                .await
                .map_err(|_| {
                    NativeWebSocketFailure::Network(NetworkFailure::ConnectTimeout, None)
                })??,
        ),
        Some(proxy_url) => tokio::time::timeout_at(
            deadline,
            open_proxy_tunnel(proxy_url, &host, port, tls_config.clone()),
        )
        .await
        .map_err(|_| NativeWebSocketFailure::Timeout)?
        .map_err(connect_failure)?,
    };
    tokio::time::timeout_at(
        deadline,
        client_async_tls_with_config(
            request,
            stream,
            Some(native_websocket_config(native_request.max_message_bytes)),
            Some(Connector::Rustls(tls_config)),
        ),
    )
    .await
    .map_err(|_| NativeWebSocketFailure::Timeout)?
    .map_err(NativeWebSocketFailure::Connect)
}

/// Look up and connect to the upstream host itself.
async fn dial(authority: &str) -> Result<TcpStream, NativeWebSocketFailure> {
    let addresses: Vec<_> = tokio::net::lookup_host(authority)
        .await
        .map_err(|error| NativeWebSocketFailure::Network(NetworkFailure::Dns, Some(error)))?
        .collect();
    TcpStream::connect(addresses.as_slice())
        .await
        .map_err(|error| connect_failure(WebSocketError::Io(error)))
}

fn connect_failure(error: WebSocketError) -> NativeWebSocketFailure {
    match error {
        WebSocketError::Io(error) if is_route_failure(&error) => {
            NativeWebSocketFailure::Network(NetworkFailure::Route, Some(error))
        }
        error => NativeWebSocketFailure::Connect(error),
    }
}

async fn open_proxy_tunnel(
    proxy_url: &str,
    host: &str,
    port: u16,
    tls_config: Arc<ClientConfig>,
) -> Result<Box<dyn AsyncIo>, WebSocketError> {
    let proxy = ProxyEndpoint::parse(proxy_url)?;
    let stream = TcpStream::connect(proxy.config.authority()).await?;
    let stream: Box<dyn AsyncIo> = if proxy.tls {
        let server_name = rustls::pki_types::ServerName::try_from(proxy.config.host.clone())
            .map_err(|_| TlsError::InvalidDnsName)?;
        Box::new(
            TlsConnector::from(tls_config)
                .connect(server_name, stream)
                .await
                .map_err(WebSocketError::Io)?,
        )
    } else {
        Box::new(stream)
    };
    Ok(Box::new(
        connect_via_proxy(stream, &proxy.config, host, port).await?,
    ))
}

/// The upgrade request with the host and port it is addressed to.
fn websocket_upgrade_request(
    native_request: &NativeWebSocketRequest,
) -> Result<(WebSocketRequest, String, u16), WebSocketError> {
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
    Ok((request, host, port))
}

// Keep each line below the parent's 24 MiB reader bound, including the
// envelope. JSON escaping can expand text sixfold; base64 expands by 4/3.
const IPC_TEXT_CHUNK_BYTES: usize = 3 * 1024 * 1024;
const IPC_BINARY_CHUNK_BYTES: usize = 16 * 1024 * 1024;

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
            network_failure: None,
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
        NativeWebSocketFailure::Network(..) => (
            "native websocket could not reach the network",
            "connect",
            true,
            false,
            None,
            Vec::new(),
            None,
        ),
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
            network_failure: match failure {
                NativeWebSocketFailure::Network(failure, _) => Some(*failure),
                _ => None,
            },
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
        NativeWebSocketFailure::Network(_, error) => error
            .as_ref()
            .map(|error| format!("io_{}", variant_name(&error.kind()))),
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

#[cfg(test)]
mod tests {
    use super::*;

    fn fragments(
        message: PartialMessage,
        text_bytes: usize,
        binary_bytes: usize,
    ) -> Vec<(String, bool)> {
        let mut partial = Some(message);
        std::iter::from_fn(|| {
            let (event, rest) = partial
                .take()?
                .next_fragment("request", text_bytes, binary_bytes);
            partial = rest;
            match event {
                NativeEvent::WebsocketText { text, more, .. } => Some((text, more)),
                NativeEvent::WebsocketBinary { data, more, .. } => Some((data, more)),
                _ => unreachable!("opaque messages become text or binary events"),
            }
        })
        .collect()
    }

    #[test]
    fn opaque_ipc_fragments_preserve_utf8_and_binary_message_boundaries() {
        let text = |text: &str, limit| {
            let text = text.to_owned();
            fragments(PartialMessage::Text { text, forwarded: 0 }, limit, 1)
        };
        let binary =
            |data: &'static [u8]| fragments(PartialMessage::Binary(Bytes::from_static(data)), 1, 2);
        let expected = |parts: &[(&str, bool)]| {
            parts
                .iter()
                .map(|(part, more)| ((*part).to_owned(), *more))
                .collect::<Vec<_>>()
        };
        assert_eq!(
            text("abc🙂z", 4),
            expected(&[("abc", true), ("🙂", true), ("z", false)])
        );
        assert_eq!(text("abc🙂z", usize::MAX), expected(&[("abc🙂z", false)]));
        assert_eq!(text("", 4), expected(&[("", false)]));
        assert_eq!(
            binary(b"abcde"),
            expected(&[("YWI=", true), ("Y2Q=", true), ("ZQ==", false)])
        );
        assert_eq!(binary(b""), expected(&[("", false)]));
    }
}
