## ADDED Requirements

### Requirement: Codex usage limits appear on the Providers and dashboard surfaces

The usage-limit editor SHALL be on the Settings tab of Codex accounts and SHALL NOT appear for other providers. The
limit bars of the Providers list, the account detail and the dashboard account cards SHALL hatch the share the limit
keeps back, never more than the share left, and SHALL name it in an accessible label. The dashboard quota ring SHALL
show reserved credits apart from usable ones.

#### Scenario: Reserve on a dashboard card

- **GIVEN** a Codex account with a 20 percent weekly reserve and 46 percent of the week left
- **WHEN** its dashboard card is shown
- **THEN** 20 percent of the weekly bar is hatched and labelled as reserved
- **AND** the 5-hour bar is not hatched

### Requirement: An account blocked by its usage limit says why

An active Codex account in usage-limit state `reached` SHALL carry the notice "Reserve reached" with the time the last
window at or below its reserve resets. State `data_unavailable` SHALL carry "Usage unavailable". A paused, limited or
signed-out account SHALL keep the notice of that status.

#### Scenario: Reserve reached

- **GIVEN** an active account at its weekly reserve whose week resets in 30 hours, with its 5-hour window above the reserve
- **WHEN** its notice is shown
- **THEN** it reads "Reserve reached" and counts down to the weekly reset

### Requirement: Account bundles are offered for Codex accounts only

Bundle import SHALL be an option of the Codex group in the Add account dialog, beside sign-in and the single-file
import. The bundle dialogs SHALL say that only Codex accounts are covered and SHALL name the account settings a bundle
does not carry. Replacing an existing account SHALL keep the destination's settings.

#### Scenario: Import option

- **WHEN** the Add account dialog is open
- **THEN** "Import bundle" is in the Codex group and in no other group
