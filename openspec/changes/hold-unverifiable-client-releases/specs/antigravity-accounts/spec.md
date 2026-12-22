## MODIFIED Requirements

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
