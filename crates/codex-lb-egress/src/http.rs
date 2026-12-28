use std::collections::HashMap;
use std::sync::Arc;
use std::time::Duration;

use base64::Engine as _;
use codex_lb_protocol::{NativeEvent, NativeRequest, NativeSseOptions, NetworkFailure};
use codex_lb_responses::compact::{CompactCollector, CompactResult};
use codex_lb_responses::stream::interpret;
use reqwest::dns::{Addrs, Name, Resolve, Resolving};
use reqwest::header::{HeaderMap, HeaderName, HeaderValue};

use crate::output::EventBatch;
use crate::roots::NativeRoots;
use crate::runtime::{Output, RequestError, emit};
use crate::sse::{SseEventTooLarge, SseFramer, text_fragments};

pub(crate) const CODEX_H2_INITIAL_STREAM_WINDOW_SIZE: u32 = 2 * 1024 * 1024;
pub(crate) const CODEX_H2_INITIAL_CONNECTION_WINDOW_SIZE: u32 = 5 * 1024 * 1024;
pub(crate) const CODEX_H2_MAX_FRAME_SIZE: u32 = 16 * 1024;
pub(crate) const CODEX_H2_MAX_HEADER_LIST_SIZE: u32 = 16 * 1024;
pub(crate) const CODEX_TCP_KEEPALIVE: Duration = Duration::from_secs(15);
pub(crate) const CODEX_H2_KEEP_ALIVE_INTERVAL: Duration = Duration::from_secs(20);
pub(crate) const CODEX_H2_KEEP_ALIVE_TIMEOUT: Duration = Duration::from_secs(20);
const SSE_READ_CHUNK_SIZE: usize = 16 * 1024;
const SSE_IPC_TEXT_FRAGMENT_SIZE: usize = 16 * 1024;

#[derive(Debug)]
struct StreamIdleTimeout;

impl std::fmt::Display for StreamIdleTimeout {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter.write_str("native upstream SSE body read timed out")
    }
}

impl std::error::Error for StreamIdleTimeout {}

/// A failed name lookup, typed so it can be told from other connect errors.
#[derive(Debug)]
struct DnsFailure(std::io::Error);

impl std::fmt::Display for DnsFailure {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter.write_str("native upstream name lookup failed")
    }
}

impl std::error::Error for DnsFailure {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        Some(&self.0)
    }
}

/// The system resolver, reporting its failures as `DnsFailure`.
struct SystemResolver;

impl Resolve for SystemResolver {
    fn resolve(&self, name: Name) -> Resolving {
        Box::pin(async move {
            let addresses = tokio::net::lookup_host((name.as_str(), 0))
                .await
                .map_err(DnsFailure)?;
            Ok(Box::new(addresses.collect::<Vec<_>>().into_iter()) as Addrs)
        })
    }
}

#[derive(Clone, Debug, Eq, Hash, PartialEq)]
pub(crate) struct ClientKey {
    /// Each account gets its own clients and therefore its own HTTP/2
    /// connections, so a connection fault only ends that account's streams.
    pub(crate) account_id: Option<String>,
    pub(crate) proxy_url: Option<String>,
    pub(crate) connect_timeout_ms: Option<u64>,
    pub(crate) decode_response: bool,
}

pub(crate) struct ClientPool {
    roots: Arc<NativeRoots>,
    pub(crate) clients: HashMap<ClientKey, reqwest::Client>,
}

impl ClientPool {
    pub(crate) fn new(roots: Arc<NativeRoots>) -> Self {
        Self {
            roots,
            clients: HashMap::new(),
        }
    }

    pub(crate) fn get(&mut self, key: &ClientKey) -> Result<reqwest::Client, reqwest::Error> {
        if let Some(client) = self.clients.get(key) {
            return Ok(client.clone());
        }
        let mut builder = reqwest::Client::builder()
            .use_rustls_tls()
            .tls_built_in_root_certs(false)
            .dns_resolver(Arc::new(SystemResolver))
            .http2_initial_stream_window_size(CODEX_H2_INITIAL_STREAM_WINDOW_SIZE)
            .http2_initial_connection_window_size(CODEX_H2_INITIAL_CONNECTION_WINDOW_SIZE)
            .http2_max_frame_size(CODEX_H2_MAX_FRAME_SIZE)
            .http2_max_header_list_size(CODEX_H2_MAX_HEADER_LIST_SIZE)
            .pool_idle_timeout(Duration::from_secs(120))
            .pool_max_idle_per_host(8)
            .tcp_keepalive(CODEX_TCP_KEEPALIVE)
            .http2_keep_alive_interval(CODEX_H2_KEEP_ALIVE_INTERVAL)
            .http2_keep_alive_timeout(CODEX_H2_KEEP_ALIVE_TIMEOUT)
            .http2_keep_alive_while_idle(false);
        for certificate in self.roots.certificates() {
            builder = builder.add_root_certificate(reqwest::Certificate::from_der(certificate)?);
        }
        if !key.decode_response {
            builder = builder.no_brotli().no_deflate().no_gzip().no_zstd();
        }
        if let Some(connect_timeout_ms) = key.connect_timeout_ms {
            builder = builder.connect_timeout(Duration::from_millis(connect_timeout_ms));
        }
        if let Some(proxy_url) = key.proxy_url.as_deref() {
            builder = builder.proxy(reqwest::Proxy::all(proxy_url)?);
        }
        let client = builder.build()?;
        self.clients.insert(key.clone(), client.clone());
        Ok(client)
    }
}

pub(crate) async fn execute_request(
    request: NativeRequest,
    body: Option<Vec<u8>>,
    client: reqwest::Client,
    output: &Output,
) -> Result<NativeEvent, RequestError> {
    let sse = request.sse;
    let method = reqwest::Method::from_bytes(request.method.as_bytes())?;
    let headers = forwarded_headers(request.headers)?;
    let mut builder = client.request(method, request.url).headers(headers);
    if let Some(timeout_ms) = request.timeout_ms {
        builder = builder.timeout(Duration::from_millis(timeout_ms));
    }
    if let Some(body) = body {
        builder = builder.body(body);
    }

    let mut response = builder.send().await?;
    let status = response.status().as_u16();
    let response_headers = response
        .headers()
        .iter()
        .map(|(name, value)| {
            (
                name.as_str().to_owned(),
                String::from_utf8_lossy(value.as_bytes()).into_owned(),
            )
        })
        .collect();
    emit(
        output,
        &NativeEvent::Head {
            request_id: request.request_id.clone(),
            status,
            http_version: format!("{:?}", response.version()),
            headers: response_headers,
        },
    )
    .await?;

    if let Some(options) = sse.filter(|options| {
        let content_type = response
            .headers()
            .get(reqwest::header::CONTENT_TYPE)
            .map(|value| String::from_utf8_lossy(value.as_bytes()))
            .unwrap_or_default();
        status < 400
            && (!options.content_type_aware
                || content_type.is_empty()
                || content_type.split(';').next().is_some_and(|media_type| {
                    media_type.trim().eq_ignore_ascii_case("text/event-stream")
                }))
    }) {
        if let Some(error) =
            execute_sse_body(&mut response, &request.request_id, options, output).await?
        {
            return Ok(NativeEvent::SseEventTooLarge {
                request_id: request.request_id,
                size_bytes: error.size_bytes,
                limit_bytes: error.limit_bytes,
            });
        }
    } else {
        while let Some(chunk) = response.chunk().await? {
            emit(
                output,
                &NativeEvent::Chunk {
                    request_id: request.request_id.clone(),
                    data: base64::engine::general_purpose::STANDARD.encode(chunk),
                },
            )
            .await?;
        }
    }
    Ok(NativeEvent::End {
        request_id: request.request_id,
    })
}

async fn execute_sse_body(
    response: &mut reqwest::Response,
    request_id: &str,
    options: NativeSseOptions,
    output: &Output,
) -> Result<Option<SseEventTooLarge>, RequestError> {
    let idle_timeout = Duration::from_millis(options.idle_timeout_ms);
    let mut framer = SseFramer::new(options.max_event_bytes);
    let mut collector = options.collect_compact.then(CompactCollector::default);
    let mut batch = EventBatch::default();
    loop {
        let chunk = tokio::time::timeout(idle_timeout, response.chunk())
            .await
            .map_err(|_| StreamIdleTimeout)??;
        let Some(chunk) = chunk else {
            break;
        };
        for read in chunk.chunks(SSE_READ_CHUNK_SIZE) {
            framer.push(read);
            loop {
                match framer.next_event() {
                    Ok(Some(text)) => {
                        if consume_sse(
                            output,
                            request_id,
                            &text,
                            &mut collector,
                            options.interpret_responses,
                            &mut batch,
                        )
                        .await?
                        {
                            batch.flush(output).await?;
                            return Ok(None);
                        }
                    }
                    Ok(None) => break,
                    Err(error) => {
                        batch.flush(output).await?;
                        return Ok(Some(error));
                    }
                }
            }
            batch.flush(output).await?;
        }
    }
    match framer.finish() {
        Ok(Some(text)) => {
            if consume_sse(
                output,
                request_id,
                &text,
                &mut collector,
                options.interpret_responses,
                &mut batch,
            )
            .await?
            {
                batch.flush(output).await?;
                return Ok(None);
            }
        }
        Ok(None) => {}
        Err(error) => return Ok(Some(error)),
    }
    batch.flush(output).await?;
    if let Some(collector) = collector {
        emit_compact(output, request_id, collector.finish()).await?;
    }
    Ok(None)
}

async fn consume_sse(
    output: &Output,
    request_id: &str,
    text: &str,
    collector: &mut Option<CompactCollector>,
    interpret_responses: bool,
    batch: &mut EventBatch,
) -> Result<bool, std::io::Error> {
    if let Some(collector) = collector {
        if let Some(result) = collector.push(text) {
            emit_compact(output, request_id, result).await?;
            return Ok(true);
        }
    } else if interpret_responses {
        let mut event = interpret(text);
        let stream_complete = event.completes_http_stream();
        // Type metadata is not fragmented; keep it within the text budget too.
        if event
            .event_type
            .as_ref()
            .is_some_and(|kind| kind.len() > SSE_IPC_TEXT_FRAGMENT_SIZE)
        {
            event.event_type = None;
            event.python_normalization = true;
        }
        for (fragment, more) in text_fragments(&event.text, SSE_IPC_TEXT_FRAGMENT_SIZE) {
            batch
                .push(
                    output,
                    &NativeEvent::ResponsesEvent {
                        request_id: request_id.to_owned(),
                        text: fragment.to_owned(),
                        more,
                        event_type: if more { None } else { event.event_type.clone() },
                        python_normalization: !more && event.python_normalization,
                        stream_complete: !more && stream_complete,
                    },
                )
                .await?;
        }
        return Ok(stream_complete);
    } else {
        emit_sse(output, request_id, text, batch).await?;
    }
    Ok(false)
}

async fn emit_compact(
    output: &Output,
    request_id: &str,
    result: CompactResult,
) -> Result<(), std::io::Error> {
    let text = serde_json::to_string(&result)?;
    for (fragment, more) in text_fragments(&text, SSE_IPC_TEXT_FRAGMENT_SIZE) {
        emit(
            output,
            &NativeEvent::Compact {
                request_id: request_id.to_owned(),
                text: fragment.to_owned(),
                more,
            },
        )
        .await?;
    }
    Ok(())
}

async fn emit_sse(
    output: &Output,
    request_id: &str,
    text: &str,
    batch: &mut EventBatch,
) -> Result<(), std::io::Error> {
    for (fragment, more) in text_fragments(text, SSE_IPC_TEXT_FRAGMENT_SIZE) {
        batch
            .push(
                output,
                &NativeEvent::Sse {
                    request_id: request_id.to_owned(),
                    text: fragment.to_owned(),
                    more,
                },
            )
            .await?;
    }
    Ok(())
}

fn forwarded_headers(request_headers: Vec<(String, String)>) -> Result<HeaderMap, RequestError> {
    let mut headers = HeaderMap::new();
    for (name, value) in request_headers {
        let name = HeaderName::from_bytes(name.as_bytes())?;
        headers.append(name, HeaderValue::from_str(&value)?);
    }
    Ok(headers)
}

pub(crate) fn classify_error(
    error: &(dyn std::error::Error + 'static),
) -> (&'static str, &'static str, bool, bool) {
    if error.downcast_ref::<StreamIdleTimeout>().is_some() {
        return (
            "native upstream SSE body read timed out",
            "stream_idle_timeout",
            false,
            false,
        );
    }
    let Some(request_error) = error.downcast_ref::<reqwest::Error>() else {
        return ("native helper rejected the request", "setup", false, false);
    };
    let tls_verification = error_chain_has_invalid_certificate(request_error);
    if request_error.is_connect() {
        return (
            "native upstream connection failed",
            "connect",
            !tls_verification,
            tls_verification,
        );
    }
    if request_error.is_timeout() {
        return (
            "native upstream request timed out",
            "timeout",
            false,
            tls_verification,
        );
    }
    if request_error.is_body() || request_error.is_decode() {
        return (
            "native upstream response body failed",
            "body_read",
            false,
            tls_verification,
        );
    }
    (
        "native upstream request failed",
        "request",
        false,
        tls_verification,
    )
}

/// The network failure behind `error`, or `None` when the upstream host or a
/// configured proxy was reached.
pub(crate) fn network_failure(
    error: &(dyn std::error::Error + 'static),
    direct: bool,
) -> Option<NetworkFailure> {
    let request_error = error.downcast_ref::<reqwest::Error>()?;
    if !request_error.is_connect() {
        return None;
    }
    let mut current: Option<&(dyn std::error::Error + 'static)> = Some(request_error);
    while let Some(source) = current {
        if source.is::<DnsFailure>() {
            return direct.then_some(NetworkFailure::Dns);
        }
        if source
            .downcast_ref::<std::io::Error>()
            .is_some_and(is_route_failure)
        {
            return Some(NetworkFailure::Route);
        }
        current = source.source();
    }
    (direct && request_error.is_timeout()).then_some(NetworkFailure::ConnectTimeout)
}

/// Whether this host has no route to the address it tried to connect to.
pub(crate) fn is_route_failure(error: &std::io::Error) -> bool {
    matches!(
        error.kind(),
        std::io::ErrorKind::NetworkDown
            | std::io::ErrorKind::NetworkUnreachable
            | std::io::ErrorKind::HostUnreachable
    )
}

pub(crate) fn error_chain_has_invalid_certificate(
    error: &(dyn std::error::Error + 'static),
) -> bool {
    let mut current = Some(error);
    while let Some(source) = current {
        if source
            .downcast_ref::<rustls::Error>()
            .is_some_and(|error| matches!(error, rustls::Error::InvalidCertificate(_)))
        {
            return true;
        }
        current = source.source();
    }
    false
}

/// Payload-free names of the recognised errors in `error`'s source chain,
/// outermost first and joined by `/` (for example
/// `hyper_body_write_aborted/io_broken_pipe`). Messages, URLs and header
/// values never cross into the detail.
pub(crate) fn error_chain_detail(error: &(dyn std::error::Error + 'static)) -> Option<String> {
    let mut names = Vec::new();
    let mut current = Some(error);
    while let Some(source) = current {
        if let Some(name) = error_name(source) {
            names.push(name);
        }
        current = source.source();
    }
    (!names.is_empty()).then(|| names.join("/"))
}

fn error_name(error: &(dyn std::error::Error + 'static)) -> Option<String> {
    if let Some(error) = error.downcast_ref::<std::io::Error>() {
        return Some(format!("io_{}", variant_name(&error.kind())));
    }
    if let Some(error) = error.downcast_ref::<h2::Error>() {
        return Some(h2_error_name(error));
    }
    if let Some(error) = error.downcast_ref::<hyper::Error>() {
        return Some(hyper_error_name(error).to_owned());
    }
    if let Some(error) = error.downcast_ref::<rustls::Error>() {
        return Some(format!("tls_{}", variant_name(error)));
    }
    None
}

fn hyper_error_name(error: &hyper::Error) -> &'static str {
    if error.is_incomplete_message() {
        "hyper_incomplete_message"
    } else if error.is_body_write_aborted() {
        "hyper_body_write_aborted"
    } else if error.is_canceled() {
        "hyper_canceled"
    } else if error.is_closed() {
        "hyper_closed"
    } else if error.is_timeout() {
        "hyper_timeout"
    } else if error.is_shutdown() {
        "hyper_shutdown"
    } else if error.is_parse() {
        "hyper_parse"
    } else if error.is_user() {
        "hyper_user"
    } else {
        "hyper"
    }
}

/// `h2_<kind>[_remote][_<reason>]`, for example `h2_reset_remote_internal_error`.
fn h2_error_name(error: &h2::Error) -> String {
    let kind = if error.is_go_away() {
        "go_away"
    } else if error.is_reset() {
        "reset"
    } else if error.is_io() {
        "io"
    } else {
        "library"
    };
    let origin = if error.is_remote() { "_remote" } else { "" };
    match error.reason() {
        // Reason debug-prints its RFC 9113 name (`INTERNAL_ERROR`), or the
        // numeric code for an unregistered one.
        Some(reason) => {
            let name: String = format!("{reason:?}")
                .chars()
                .map(|character| {
                    if character.is_ascii_alphanumeric() {
                        character.to_ascii_lowercase()
                    } else {
                        '_'
                    }
                })
                .collect();
            format!("h2_{kind}{origin}_{}", name.trim_matches('_'))
        }
        None => format!("h2_{kind}{origin}"),
    }
}

/// snake_case name of the variant `value` debug-prints as, without its payload.
pub(crate) fn variant_name(value: &impl std::fmt::Debug) -> String {
    let debug = format!("{value:?}");
    let name = debug
        .split(|character: char| !character.is_ascii_alphanumeric())
        .next()
        .unwrap_or_default();
    let mut snake = String::with_capacity(name.len() + 8);
    for (index, character) in name.char_indices() {
        if character.is_ascii_uppercase() {
            if index > 0 {
                snake.push('_');
            }
            snake.push(character.to_ascii_lowercase());
        } else {
            snake.push(character);
        }
    }
    snake
}

#[cfg(test)]
mod tests {
    use reqwest::header::{ACCEPT, ACCEPT_ENCODING};

    use super::{
        CODEX_H2_KEEP_ALIVE_INTERVAL, CODEX_H2_KEEP_ALIVE_TIMEOUT, CODEX_TCP_KEEPALIVE, ClientKey,
        ClientPool, error_chain_detail, forwarded_headers,
    };

    #[derive(Debug)]
    struct Wrapper(std::io::Error);

    impl std::fmt::Display for Wrapper {
        fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
            formatter.write_str("wrapper for https://chatgpt.com/backend-api")
        }
    }

    impl std::error::Error for Wrapper {
        fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
            Some(&self.0)
        }
    }

    #[test]
    fn error_chain_detail_names_recognised_errors_without_payloads() {
        let error = Wrapper(std::io::Error::new(
            std::io::ErrorKind::ConnectionReset,
            "reset by https://chatgpt.com",
        ));
        assert_eq!(
            error_chain_detail(&error).as_deref(),
            Some("io_connection_reset")
        );
    }

    #[test]
    fn error_chain_detail_is_absent_without_recognised_errors() {
        let error = std::fmt::Error;
        assert_eq!(error_chain_detail(&error), None);
    }

    #[test]
    fn keepalive_constants_match_spec_profile() {
        assert_eq!(CODEX_TCP_KEEPALIVE, std::time::Duration::from_secs(15));
        assert_eq!(
            CODEX_H2_KEEP_ALIVE_INTERVAL,
            std::time::Duration::from_secs(20)
        );
        assert_eq!(
            CODEX_H2_KEEP_ALIVE_TIMEOUT,
            std::time::Duration::from_secs(20)
        );
    }
    #[test]
    fn client_pool_builds_client_with_keepalive_settings() {
        crate::runtime::tests::install_provider();
        let mut pool = ClientPool::new(std::sync::Arc::new(crate::roots::NativeRoots::load()));
        let key = ClientKey {
            account_id: None,
            proxy_url: None,
            connect_timeout_ms: Some(5_000),
            decode_response: true,
        };
        let client = pool.get(&key);
        assert!(client.is_ok());
    }
    #[test]
    fn forwarded_headers_preserve_inbound_accept_encoding() {
        let headers = forwarded_headers(vec![
            ("accept".to_owned(), "application/json".to_owned()),
            ("accept-encoding".to_owned(), "br, zstd, gzip".to_owned()),
        ])
        .expect("valid forwarded headers");

        assert_eq!(
            headers.get(ACCEPT).and_then(|value| value.to_str().ok()),
            Some("application/json")
        );
        assert_eq!(
            headers
                .get(ACCEPT_ENCODING)
                .and_then(|value| value.to_str().ok()),
            Some("br, zstd, gzip")
        );
    }
}
