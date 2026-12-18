# Account model controls

## Purpose

Provide consistent account model availability controls while enforcing operator restrictions independently of upstream capabilities and continuity ownership.

## Requirements

### Requirement: Account model mode
All account providers SHALL expose an All models toggle and a selection dialog. Codex SHALL default to all models; Claude and OpenRouter SHALL default to explicit selection. Switching modes MUST preserve selected models and overrides. All mode MUST include newly synchronized eligible conversation models without granting unavailable upstream capabilities. OpenRouter image models MUST remain explicitly selected. Native image account selection MUST remain unchanged.

#### Scenario: Defaults and retained choices
- **WHEN** existing accounts are upgraded and an operator switches modes twice
- **THEN** Codex retains all mode, providers retain selected mode, and saved choices survive the switch

### Requirement: Native per-account model restriction
Codex account restrictions MUST apply to fresh, sticky, pinned and reused-transport selection independently of plan, quota and catalog gates. Restricted models MUST NOT be served by that account, including unknown catalog IDs. Ownership MUST NOT be silently transferred. Model controls MUST require account write permission and invalidate selection caches on successful update.

#### Scenario: Warm bridge after restriction
- **WHEN** an operator excludes a model from an account already serving a bridge session
- **THEN** subsequent requests do not bypass the restriction through that session

### Requirement: Shared provider detail layout
Codex, Claude and OpenRouter account details SHALL share usage, monitoring and action styling. Claude model selection SHALL use a dialog rather than an embedded model list, while preserving quota/reset, credential, capacity, version and reconnect controls. Read-only and pending states MUST prevent mutation.

#### Scenario: Claude detail
- **WHEN** an operator opens a Claude account
- **THEN** usage and monitoring are compact and the Models action opens its selection dialog

### Requirement: Per-model reasoning eligibility
Each account SHALL default to all supported reasoning efforts. Operators SHALL be able to restrict individual conversation models to a nonempty set of efforts. Requests without an explicit effort SHALL use the model's advertised default for eligibility. Restrictions MUST apply before routing priority and affinity and during reused HTTP/WebSocket transports, without rewriting requests or transferring strict ownership. Ineligible requests MUST fail explicitly when no eligible account exists.

#### Scenario: Restricted high-priority account
- **WHEN** a burn-first account permits medium only and a high request arrives
- **THEN** it is excluded and an eligible normal account can serve the request

#### Scenario: Omitted effort
- **WHEN** a request omits effort and the advertised default is not permitted
- **THEN** that account is ineligible without changing the request

#### Scenario: Explicit none
- **WHEN** a request explicitly sets effort to none and an account permits only high
- **THEN** that account is ineligible even when the model default is high

#### Scenario: Unknown default
- **WHEN** a request omits effort, the model has no known advertised default, and an account has an explicit reasoning restriction
- **THEN** that account is ineligible rather than guessing an effort

#### Scenario: Unrestricted future effort
- **WHEN** an account has no reasoning restriction and an upstream model gains a new supported effort
- **THEN** the operator policy does not reject the new effort

### Requirement: Durable unavailable model configuration
Saved model IDs and reasoning selections MUST survive missing catalog entries and temporary plan changes. Configuration SHALL show unavailable saved entries and retain their editable selections. Client discovery and routing MUST exclude unavailable entries. Returning availability MUST restore the saved policy automatically.

#### Scenario: Temporary free plan
- **WHEN** a configured subscription model becomes unavailable during a downgrade
- **THEN** it remains in configuration but not the client model list, and the same settings apply after access returns

### Requirement: Dialog-local model mode
The All models toggle SHALL appear inside conversation model dialogs, not on the account detail page. Mode, model selections and reasoning restrictions SHALL be saved together, and cancellation MUST leave persisted configuration unchanged. All mode SHALL allow per-model reasoning editing without replacing curated selections. Image model dialogs MUST NOT expose the conversation-mode toggle.

#### Scenario: Cancel mode change
- **WHEN** an operator changes All models and reasoning then cancels
- **THEN** no configuration changes are saved

### Requirement: Persistent reasoning eligibility

Account reasoning restrictions SHALL accept `persistent` for models whose catalog lists
it. A request whose wire effort is `disabled` for such a model SHALL be evaluated as
`persistent`; on any other model `disabled` is evaluated unchanged. The request itself
MUST NOT be rewritten.

#### Scenario: Persistent-only account
- **GIVEN** an account restricts `gpt-6.3-astra` to `persistent`
- **WHEN** a request for `gpt-6.3-astra` arrives with wire effort `disabled`
- **THEN** the account is eligible and upstream receives `disabled`

#### Scenario: Persistent excluded
- **GIVEN** an account restricts `gpt-6.3-astra` to `low` and `high`
- **WHEN** a request for `gpt-6.3-astra` arrives with wire effort `disabled`
- **THEN** that account is ineligible
