# Antigravity Accounts

## Purpose

Provide Google Antigravity subscription accounts as a native provider, with faithful CLI identity, per-family quota and a Gemini protocol adapter for the Responses, Chat and Messages front-ends.

## Requirements

### Requirement: Antigravity account enrollment
Operators SHALL enroll Antigravity accounts by Google browser sign-in or by importing a credential file. Browser sign-in MUST use PKCE (S256), offline access with consent, the native CLI's unified client with its login scope, and the remote paste redirect. When the code's token lacks the Cloud Code or email scope, the grant SHALL be refreshed once for its full scope set before use. Import SHALL accept the agy credential export, OmniRoute and CLIProxyAPI shapes. Each account SHALL store the client that issued its grant and refresh only with that client; stored credentials and imported files without a client marker belong to the consumer client. Enrollment MUST verify a refreshable grant, resolve the Google subject and email, and discover or onboard the Cloud Code project before an account is stored. New accounts MUST be created paused. Credentials MUST be encrypted at rest and never returned by dashboard responses.

#### Scenario: Browser enrollment
- **WHEN** an operator starts sign-in, approves in the browser and pastes the returned code
- **THEN** the account is created paused with its email, project, tier and a persisted per-account session ID

#### Scenario: Account enrolled before the unified client
- **WHEN** an account's stored credentials name no client
- **THEN** its grant is refreshed with the consumer client and needs no new sign-in

#### Scenario: Non-refreshable import
- **WHEN** an imported file has no refresh token or the token cannot be refreshed
- **THEN** no account is created and the error names the refresh failure

#### Scenario: Duplicate subject
- **WHEN** an operator enrolls a Google subject that is already enrolled
- **THEN** enrollment is rejected without changing the existing account

### Requirement: Antigravity reconnect by subject
Reconnect SHALL replace credentials only when the new grant authenticates the same Google subject. A tier, project or credit change for that subject MUST update the stored values in place. The per-account session ID, routing policy and selections SHALL survive reconnect. Reconnect with a different subject MUST be rejected without modifying the account.

#### Scenario: Subscription upgrade
- **WHEN** a Pro account reconnects after upgrading to Ultra
- **THEN** the same account updates its tier and keeps its session ID

### Requirement: Native Antigravity client identity
Every Cloud Code request SHALL send exactly the native CLI header set: `User-Agent: antigravity/cli/<version> (aidev_client; os_type=<os>; arch=<arch>; cl=<changelist>; auth_method=consumer)`, bearer authorization, JSON content type and gzip accept-encoding, and no `Accept` header. Requests with a token of the unified client SHALL add `X-Aicode-Account-Track: consumer`; requests with a consumer-client token MUST NOT carry it. Google OAuth token and userinfo requests SHALL omit `Accept` as well, as Go's HTTP client does. The version and changelist MUST come from one verified identity record; a version MUST NOT be sent with another build's changelist or without a changelist. The platform profile SHALL be one persisted deployment setting. Each upstream request SHALL use one identity snapshot.

#### Scenario: Seeded identity
- **WHEN** no version check has succeeded yet
- **THEN** requests use the seeded verified CLI 1.4.10 record with changelist 1009308193

### Requirement: Antigravity version following
The system SHALL check the CLI update manifest for the configured platform at startup and every 24 hours. When the manifest archive URL or SHA-512 changes, it MUST download the archive, verify its SHA-512, extract the `changelist <n> with baseline` stamp from the binary and atomically persist version, changelist, build ID, SHA-512, platform and observation time. Any failure MUST keep the last verified record and surface the error. An archive whose contents fail verification SHALL be remembered by its SHA-512 and MUST NOT be downloaded again; its error SHALL remain visible until another build is published. A download that fails before its contents were checked SHALL be repeated only at the next daily check, or after 30 minutes when the platform has no verified build. A failed manifest read MAY be retried after 30 minutes. Changing the platform SHALL clear the pending retry and error. Operators SHALL be able to pin a verified version.

#### Scenario: Checksum mismatch
- **WHEN** the downloaded archive does not match the manifest SHA-512
- **THEN** the previous identity stays active and the dashboard shows the verification error

#### Scenario: Archive that cannot be verified
- **WHEN** a downloaded archive carries no build changelist stamp
- **THEN** later scheduled and manual checks do not download that archive again, and the dashboard reports that it needs review

#### Scenario: Rebuilt version
- **WHEN** the manifest keeps the version string but changes its archive URL and SHA-512
- **THEN** the changelist is re-extracted before the new record is used

### Requirement: Antigravity catalog and effort families
The system SHALL discover each account's models through `fetchAvailableModels` on enrollment, periodically and on manual refresh, retaining the last successful snapshot on failure. Entries marked `disabled` or `isInternal`, or whose ID ends in `-disabled`, SHALL NOT be offered. Wire models with `-low`, `-medium` or `-high` suffixes SHALL be exposed as one client model per family (`antigravity/<family>`), and Codex reasoning effort SHALL select the matching tier, mapping unsupported efforts to the nearest advertised tier. Context and output limits SHALL be seeded from the catalog. Routing MUST only select accounts whose catalog lists the requested family.

#### Scenario: Effort selection
- **WHEN** a client requests `antigravity/gemini-3.8-flash` with effort `xhigh`
- **THEN** the upstream request uses `gemini-3.8-flash-high`

#### Scenario: Entitlement differs per account
- **WHEN** only one of two enabled accounts lists Gemini 4 Argon
- **THEN** Argon requests route only to that account

### Requirement: Antigravity quota windows
The system SHALL read `retrieveUserQuotaSummary` on refresh and after quota errors, classifying each bucket's family from its own identifier before its group (Argon, Gemini, then Claude/GPT) and its window from the explicit window field before identifiers. Used percent SHALL be `1 − remainingFraction`. A family MUST be ineligible while either of its windows is exhausted or a quota cooldown is active. Unknown quota MUST NOT be treated as exhausted. Per-model `quotaInfo` SHALL be display-only. Plan pace weights SHALL be Pro 1, Ultra 5x 5 and Ultra 20x 20; accounts SHALL display only the windows the summary reports.

#### Scenario: Weekly exhausted
- **WHEN** a Gemini family has 5-hour headroom but its weekly bucket reports 0 remaining
- **THEN** Gemini requests skip the account until the weekly reset while Claude-family requests may still use it

### Requirement: Antigravity routing and stickiness
Antigravity pools SHALL contain only Antigravity accounts. Eligibility MUST require an enabled account in ready credential state without ban, reauth or misconfiguration hold, a catalog entry for the requested family, and no exhausted window or cooldown for its quota family. Selection SHALL use the shared routing strategy with the family's binding window. A conversation SHALL stay on its account unless that account becomes ineligible. A Codex fork without an account of its own SHALL start on the account its declared source thread uses, when that account is eligible, without changing the source thread's account.

#### Scenario: Sticky conversation
- **WHEN** a conversation's previous turn used an eligible account
- **THEN** the next turn uses the same account even if another account ranks higher

#### Scenario: Fork of a running conversation
- **WHEN** a new Codex thread declares `forked_from_thread_id` and that thread's account is eligible
- **THEN** the fork's first turn uses the same account

### Requirement: Antigravity Responses adaptation
Responses requests SHALL be sent to `v1internal:streamGenerateContent?alt=sse` with the native envelope: project, `agent/<cascade>/<unix_ms>/<trajectory>/<step>` request ID, `userAgent: antigravity`, `requestType: agent`, the per-account session ID and labels derived from the conversation. The `used_claude` and `used_claude_conservative` history labels SHALL be omitted, and `used_non_gemini_model` SHALL be `true`, as the native CLI reports it. Instructions SHALL become `systemInstruction`; messages, tool calls, tool outputs and images SHALL map to Gemini contents with exactly one adjacent function response per function call, paired by call ID. Tool schemas SHALL be compiled to the Gemini OpenAPI dialect without changing argument literals; invalid tool names SHALL be encoded reversibly. Declared schema `properties` and replayed function-call arguments SHALL order object keys by byte order at every depth, as the CLI encodes them from Go maps. Freeform tools SHALL round-trip raw input exactly and emit custom tool events. `tool_choice` none, auto, required and specific function SHALL keep their semantics; `none` SHALL keep the tool declarations and send calling mode `NONE`, so the cached prompt prefix stays unchanged.

#### Scenario: Freeform patch
- **WHEN** the model calls the freeform `apply_patch` tool
- **THEN** the client receives a custom tool call whose input equals the generated text byte for byte

#### Scenario: Tool calls forbidden for one turn
- **WHEN** a request with declared tools sets `tool_choice` to `none`
- **THEN** Cloud Code receives the same declarations as with `auto` and calling mode `NONE`

#### Scenario: Parallel calls with reversed outputs
- **WHEN** history contains two calls followed by their outputs in reverse order
- **THEN** Gemini receives each function response matched to its call ID

### Requirement: Antigravity thought signatures
Thought parts SHALL be returned to clients as reasoning summaries plus an encrypted reasoning item binding the signature to account, project, model family and client scope. On replay, a signature SHALL be attached to the first function call of its turn only when its binding matches the dispatching account and family; otherwise Gemini requests SHALL use the skip-validator sentinel and Claude-family requests SHALL omit thought parts. Foreign reasoning (OpenAI encrypted reasoning, Claude signed thinking) MUST NOT be sent as thought parts. An upstream invalid-signature rejection SHALL be retried at most once with sentinel replay before output.

#### Scenario: Account change
- **WHEN** a conversation moves to another Antigravity account
- **THEN** prior signatures are not replayed and the request uses the sentinel

### Requirement: Antigravity response projection
Gemini SSE events SHALL be unwrapped and projected into Responses events: thought text to reasoning summaries, text to output text and function calls to function or custom tool calls with stable IDs. Usage SHALL map prompt, cached, candidate and thought token counts to input, cached input, output and reasoning tokens. `STOP` SHALL complete, `MAX_TOKENS` SHALL be incomplete with `max_output_tokens`, safety finish reasons SHALL be incomplete with `content_filter`, and malformed or unexpected tool calls SHALL fail without exposing an executable call. A completion without visible text or tool call SHALL be retried once on the same account before output, then fail explicitly.

#### Scenario: Empty completion
- **WHEN** Gemini stops with only thought parts twice
- **THEN** the client receives an explicit empty-completion error after one retry

### Requirement: Antigravity web search
A Codex `web_search` tool with live access SHALL be offered to Antigravity models as the native CLI's `search_web` function, declared first under that exact name, when the dispatching account's catalog names a search model: the first `webSearchModelIds` entry when the catalog also lists a Flash Lite tier, otherwise that Flash Lite model; without a Flash Lite tier no search SHALL be offered, as the CLI fails every search there. Cached-only access (`external_web_access: false`) and accounts without a search model SHALL offer no search tool. Options other than `allowed_domains` filters and `max_uses` SHALL be rejected. When the model calls `search_web`, the gateway SHALL send the CLI's `web_search` generateContent request on the same account with the native identity, restricting `includedDomains` to the client's allowed domains, and answer the call with the CLI's grounded summary format, citation markers at the grounding offsets and numbered sources. A failed search, or one beyond the per-response limit (`max_uses`, default 8), SHALL answer the call with the CLI's tool-error text instead of ending the response. The client SHALL see each call as a `web_search_call` item with in-progress, searching and completed or failed events. A round whose only calls are searches SHALL continue the same response with another upstream round; a round that also calls client tools SHALL complete for those calls. Search results SHALL be sealed into an encrypted reasoning item after the round's calls and replayed with them on later turns, joining the client's results of the same step. A forced `web_search` tool choice SHALL force `search_web` and fail when search is not offered.

#### Scenario: Search then answer
- **WHEN** a Gemini round calls only `search_web` and stops
- **THEN** the gateway runs the search on the same account, the client sees a completed `web_search_call`, and the response continues with a round that receives the call and its grounded result

#### Scenario: Account without a search model
- **WHEN** the account's catalog has no Flash Lite tier
- **THEN** the request declares no `search_web` function

#### Scenario: Search failure
- **WHEN** the search request is rejected upstream
- **THEN** the model receives the CLI's tool error for that call and the response continues

### Requirement: Antigravity error handling and failover
Upstream errors SHALL be classified from `google.rpc` ErrorInfo and RetryInfo before message text. Quota exhaustion and retry delays of at least five minutes SHALL cool the account's quota family until the reported reset and fail over. Short rate limits under three seconds SHALL retry once on the same account; longer ones SHALL cool down the account for the model and fail over. Unexplained 429s without details SHALL retry at most once on the same account and MUST NOT mark quota. A reported unexplained 429 SHALL be final to the client: it SHALL carry `x-should-retry: false` and MUST NOT carry `Retry-After`. 503 overloads and pre-output 500, 502 and 504 SHALL be retried at most once. A 401 SHALL refresh once and retry once. Terms-of-service bans SHALL become a durable account state without retry. A verification-required response SHALL cool the account down for 15 minutes, keep its verification notice on the account and fail over; it MUST NOT disable the account. Location, schema and other request errors MUST NOT fail over. No retry SHALL occur after output has been delivered.

#### Scenario: Quota failover
- **WHEN** the selected account returns QUOTA_EXHAUSTED and another eligible account exists
- **THEN** the request is served by the other account and the first account's family is cooled until its reset

#### Scenario: Ban
- **WHEN** an account returns a terms-of-service 403
- **THEN** the account is marked banned, never retried, and the request fails over

#### Scenario: Refused content
- **WHEN** Cloud Code answers a request and its same-account retry with a bare 429 that carries a `Retry-After` header
- **THEN** the retry waits for that delay, and the client receives a 429 with `x-should-retry: false` and without `Retry-After`

### Requirement: Antigravity API-equivalent cost
Antigravity request logs SHALL carry an API-equivalent cost priced at the public list price of the model family, resolved from the shared pricing catalog by the family ID without the effort suffix: Google's Gemini API prices for Gemini families and Anthropic prices for Claude families. Cached input SHALL use the cached rate and published long-context tiers SHALL apply. A family without a catalog price SHALL record an unknown cost, never zero or a guessed price.

#### Scenario: Long Gemini request
- **WHEN** a Gemini family request exceeds the family's published long-context threshold
- **THEN** its logged cost uses the long-context input, cached and output rates

#### Scenario: Unpriced family
- **WHEN** a family has no price in either public catalog
- **THEN** its request logs show an unknown cost

### Requirement: Antigravity dashboard
The add-account chooser SHALL offer Antigravity sign-in and import under an Antigravity group. Account lists and detail pages SHALL show plan, project, credential and hold state, credits, per-family 5-hour and weekly bars for reported windows, catalog selection, routing policy and trends using the shared account layout.

The dashboard quota toggle SHALL offer an Antigravity view when an Antigravity account exists. That view SHALL show one 5-hour and one weekly card, each with one stacked bar per model family (Gemini, Gemini 4 Argon, Claude & GPT) in Pro units weighted by plan (Pro 1, Ultra 5× 5, Ultra 20× 20), segmented by account colour. Families SHALL NOT be summed into one figure. Each family SHALL show its remaining units, its next reset and the accounts that do not report that window. Beneath the bars the card SHALL list, by name and reason, accounts excluded from pooling: unweighted plan, or stale quota. Quota SHALL be stale when the last poll failed or no poll succeeded within three 5-minute poll intervals; the account response SHALL expose this as `quotaFresh`.

The weekly pace card SHALL show the family that runs out soonest, ranked by runway, then exhaustion time, then remaining headroom, with a per-family breakdown when more than one family is pooled. Pace SHALL use the same plan-weighted, smoothed burn as Claude pace, per family. Families without a pooled weekly window SHALL be omitted. The Top consumers card SHALL list Antigravity requests in the Antigravity view.

#### Scenario: Free account
- **WHEN** a free account reports only weekly buckets
- **THEN** only weekly bars are shown for its families

#### Scenario: Families are not summed
- **WHEN** a Pro account has 40% of its Gemini weekly quota and 90% of its Claude & GPT weekly quota left
- **THEN** the weekly card shows 0.4 Pro units on the Gemini bar and 0.9 on the Claude & GPT bar, with no combined total

#### Scenario: Stale quota excluded
- **WHEN** an account's last quota poll failed
- **THEN** its readings are left out of the bars and pace and the account is listed as stale beneath the bars

#### Scenario: Tightest family leads the pace card
- **WHEN** the Gemini family will run out in two days and the Claude & GPT family will not run out before reset
- **THEN** the pace card shows Gemini with a breakdown row for each family

### Requirement: Input recorded during a tool step follows its responses
Antigravity Responses projection SHALL treat assistant items that appear while
tool calls are pending as part of the same model step, in input order. The step's
function responses SHALL directly follow that step together, once the last of them
has appeared, and before any task input or unrelated output. A user message that
appears while tool calls are pending SHALL be held and placed in the user turn
after those responses, keeping held messages in input order. Calls still pending
at the end of the input MUST fail before dispatch with the parameter naming the
first pending call's input item.

#### Scenario: Goal-status notice recorded before a running call's result
- **WHEN** the input holds a call, a user notice, that call's result, then a user message
- **THEN** the function response follows the call and one user turn carries the notice and the message

#### Scenario: Subagent forked during parallel calls
- **WHEN** the input holds call A, call B, B's placeholder result, call C, C's placeholder result, then A's result
- **THEN** Google receives one model step with A, B and C, directly followed by all three function responses

#### Scenario: Task input directly after a result
- **WHEN** external task input directly follows a call's result
- **THEN** the function response follows the call and the task input follows the response

### Requirement: Antigravity metadata retry after failure
A failed account, catalog or quota metadata check SHALL retain the last successful
observation and set the endpoint's next attempt time: the reported retry delay for
a 429, otherwise the endpoint's refresh interval. Scheduled checks SHALL wait for
that time. A manual check SHALL wait only when the time comes from a 429 rate
limit and SHALL otherwise run immediately.

#### Scenario: Manual check after a local failure
- **WHEN** a metadata reply failed to parse and the operator checks limits before the retry time
- **THEN** the check reaches Google immediately

#### Scenario: Manual check while rate limited
- **WHEN** Google answered 429 with a retry delay
- **THEN** manual and scheduled checks send nothing until that time

### Requirement: Antigravity retry delays
For 429 and overload rejections the retry delay SHALL come from `google.rpc.RetryInfo`, falling back to the HTTP `Retry-After` (seconds, an explicit 0, or an HTTP date). A bare `RESOURCE_EXHAUSTED` MUST stay unexplained whatever its header delay. A rate limit or overload delay of at least 3 seconds SHALL cool that model on that account; shorter ones are waited out in place.

#### Scenario: Capacity delay
- **WHEN** Cloud Code answers 503 `MODEL_CAPACITY_EXHAUSTED` with a 17-second delay in RetryInfo or `Retry-After`
- **THEN** the model is cooled on that account for 17 seconds and the request moves once to another account

#### Scenario: Header-only rate limit
- **WHEN** a `RATE_LIMIT_EXCEEDED` 429 carries no RetryInfo and `Retry-After: 600`
- **THEN** it is classified as quota exhaustion resetting in 10 minutes

### Requirement: Rate-limited Antigravity metadata pacing
A rate-limited metadata endpoint SHALL next be due after Google's classified delay, or after its normal refresh interval when Google gives none.

#### Scenario: Metadata 429 without a delay
- **WHEN** the quota endpoint answers 429 without RetryInfo or `Retry-After`
- **THEN** it is not due again before the quota refresh interval

### Requirement: Bounded Antigravity schema reference expansion
Schema material copied out of `$ref` targets while compiling tool schemas SHALL be measured by its UTF-8 size and node count; schemas without references MUST NOT be charged. A tool schema copying more than 256 KiB, or a request whose tool schemas together copy more than 2 MiB or 50,000 nodes, SHALL be rejected as `unsupported_parameter` on the tool that exceeded the limit. Schemas MUST NOT be weakened to fit.

#### Scenario: Shared definition fan-out
- **WHEN** a 30 KB tool schema references a 14 KB enum definition from 400 properties
- **THEN** the request is rejected before it is sent, naming that tool

#### Scenario: Limit spans declarations
- **WHEN** ten tools each copy about 230 KB of referenced definitions
- **THEN** the request is rejected at the tenth tool

#### Scenario: Large schema without references
- **WHEN** a tool declares a 330 KB enum inline without references
- **THEN** it compiles unchanged

### Requirement: Structured Antigravity suspension signature
A `google.rpc.ErrorInfo` reason of `TOS_VIOLATION` SHALL classify as a terms-of-service ban regardless of HTTP status and message wording, including an error frame inside an HTTP 200 stream.

#### Scenario: Structured suspension with other wording
- **WHEN** Cloud Code returns a 403 whose ErrorInfo reason is `TOS_VIOLATION` and whose message is not the known sentence
- **THEN** the account is marked banned and the request ends with `antigravity_account_banned`

### Requirement: Antigravity rejections are recorded where observed
What a classified rejection proves about its account SHALL be recorded when the rejection is observed: on the HTTP response, on the first event, mid-stream after output reached the client, and on a later round of the same response. Recording MUST NOT depend on whether the request is retried. A rejection of the gateway's web search call SHALL record account-level holds and MUST NOT cool the conversation's quota family or model.

#### Scenario: Suspension after output
- **WHEN** a response has delivered visible output and the stream then carries a `TOS_VIOLATION` error frame
- **THEN** the account is marked banned, no other account receives the request, and the client receives the ban error

#### Scenario: Suspension seen by web search
- **WHEN** the gateway's search call on the account is rejected with `TOS_VIOLATION`
- **THEN** the account is marked banned and the model receives the search tool error

### Requirement: Antigravity prompt processing before the first event
An Antigravity request SHALL wait up to 180 seconds for Cloud Code's response headers and up to 80 seconds after the
headers for its first event, independent of the Responses model-source deadlines. When either deadline passes, the
request SHALL fail with `model_source_timeout` and a message naming the deadline that applied. A stream that ends or
goes idle before its first event SHALL fail with `invalid_upstream_response`.

#### Scenario: Large prompt
- **WHEN** Cloud Code sends its headers 60 seconds after the request and its first event 40 seconds later
- **THEN** the request continues and streams the response

#### Scenario: Silent first event
- **WHEN** Cloud Code sends headers but no event within 80 seconds
- **THEN** the request fails with `model_source_timeout` and a message naming 80s

### Requirement: Blank enum values are described instead of declared
When a tool schema's string enum contains an empty or whitespace-only value, the system SHALL omit that enum from the
Cloud Code function declaration and list all of its allowed values, unchanged, in the field's description.

#### Scenario: Enum with an empty value
- **WHEN** a tool parameter declares `enum: ["", "all"]`
- **THEN** the declaration sent to Cloud Code has no enum for that parameter and its description lists `""` and `"all"`

### Requirement: Antigravity connection reuse
After a finish reason the gateway SHALL deliver the response's remaining events, then read the upstream body to its end
for at most two seconds so the connection returns to the pool. A body that does not end in that time SHALL be closed
without affecting the completed response.

#### Scenario: Finished stream
- **WHEN** Cloud Code ends the body right after the finish reason
- **THEN** the next request to Cloud Code can use the same connection

#### Scenario: Body that stays open
- **WHEN** the body is still open two seconds after the finish reason
- **THEN** the connection is closed and the client's response remains completed

### Requirement: Antigravity checks pause after a verification challenge

When an account, catalog or quota check is answered with a verification-required response, the system SHALL wait 24 hours before it repeats that check on its own. A refresh requested by the operator SHALL run the check at once. The account's verification notice SHALL tell the operator about the pause and the manual refresh. The 15-minute request cooldown is unaffected.

#### Scenario: Quota check is challenged

- **WHEN** Google answers the quota check with a verification-required response
- **THEN** the scheduled refresh does not repeat it for 24 hours

#### Scenario: Operator verified the account

- **GIVEN** the quota check is paused after a challenge
- **WHEN** the operator refreshes the account and Google answers normally
- **THEN** the quota is updated and the verification notice disappears

### Requirement: Antigravity not-found answers
A 404 that only says the requested entity was not found, without a reason, SHALL be treated as temporary. It SHALL be retried once on the same account and then on another account, and MUST NOT cool the account down for the model. If it persists, the client SHALL receive a retryable 503. Any other not-found answer SHALL cool the account down for the model for one hour and fail over.

#### Scenario: Temporary not found
- **WHEN** an account answers "Requested entity was not found." twice and another eligible account exists
- **THEN** the request is served by the other account and the first account stays eligible for the model

#### Scenario: Temporary not found on every account
- **WHEN** every eligible account keeps giving that answer
- **THEN** the client receives a 503 instead of `model_not_found`

#### Scenario: Missing model
- **WHEN** an account answers 404 naming the model as not found
- **THEN** the account is cooled down for that model for one hour

### Requirement: Antigravity recovery ends with a spent pool
When a failure has excluded every account that could serve the request, the client SHALL receive that failure. Recovery MUST NOT continue without sending the request to another account.

#### Scenario: Only account needs verification
- **WHEN** the only eligible account answers that it requires verification
- **THEN** the client receives the verification error after one upstream request
