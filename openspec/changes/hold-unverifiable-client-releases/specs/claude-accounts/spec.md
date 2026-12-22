## MODIFIED Requirements

### Requirement: Advertised version following
The service SHALL asynchronously follow the canonical stable Claude Code release at startup when stale and every 24 hours, sharing state across workers. A newer release SHALL be adopted only after its published native build was downloaded, matched to the registry's integrity hash and scanned: the runtime version is read from its Node.js release URL, and the last verified Stainless SDK version MUST occur in it as a whole constant. Requests SHALL send the CLI, SDK and runtime versions of one verified build. The build MUST NOT be executed. The service MUST preserve the last verified version on discovery or verification failure, distinguish last checked from last changed, support manual pin/rollback to a verified build, and use one immutable identity snapshot per request. A reviewed baseline newer than the last discovered build SHALL take precedence.

A release whose published contents fail verification SHALL be remembered as rejected and MUST NOT be downloaded again; its error SHALL remain visible until another release is published or a reviewed baseline covers it. A download that fails before its contents were checked SHALL be repeated only at the next daily check. Failed release-feed and package-metadata reads MAY be retried after 15 minutes. The service MUST NOT fabricate private billing fingerprints.

#### Scenario: Unchanged version check
- **WHEN** discovery succeeds with the current version
- **THEN** last checked advances while last changed remains unchanged

#### Scenario: New release verification
- **WHEN** discovery returns a newer release
- **THEN** it is advertised only after its build confirmed the SDK version and yielded one runtime version, which are sent with it

#### Scenario: Release that cannot be verified
- **WHEN** a downloaded release has no unambiguous runtime version or lacks the verified SDK version
- **THEN** the last verified build stays active, the dashboard names the release that needs review, and later checks do not download it again

#### Scenario: Interrupted download
- **WHEN** a release download fails before its contents were checked
- **THEN** it is attempted again 24 hours later
