# Quota reset announcements

## Purpose

Let an operator record a reset that OpenAI announced for every Codex account, so
that projections plan around it, the dashboard shows it, and the surprise resets
it causes are attributed to it.

## Requirements

### Requirement: Operator-entered reset announcement

The service SHALL let an operator record an announcement of a reset of the weekly limits of every Codex account. An announcement MUST hold an optional estimated time, an optional comment of at most 120 characters and an optional `http` or `https` link. Saving MUST edit the current announcement, the oldest one still open, and create one when none is open. A new or changed time MUST be in the future.

#### Scenario: Announce a reset

- **WHEN** an operator saves a future time, a comment and a link while no announcement is open
- **THEN** one open announcement with these values exists

#### Scenario: Announce without a time

- **WHEN** an operator saves an announcement without a time
- **THEN** one open announcement without a time exists

#### Scenario: Time in the past

- **WHEN** an operator saves a new or changed time that is not in the future
- **THEN** the request is rejected with `announced_reset_time_passed` and nothing changes

#### Scenario: Annotate a passed announcement

- **WHEN** an operator saves an open announcement with its unchanged, already passed time and a new comment
- **THEN** the comment is saved

### Requirement: Announcement access and side effects

Reading announcements MUST require account read access. Saving and removing MUST require operations write access and MUST be audited. Recording, editing or removing an announcement MUST NOT change routing and MUST NOT send a webhook event.

#### Scenario: Reader cannot announce

- **WHEN** a user without operations write access saves or removes an announcement
- **THEN** the request is rejected

### Requirement: Attribution of observed resets

The service SHALL match each unexpected long-window reset to the oldest eligible open announcement, once per account and window regardless of webhook configuration. With an estimate, match from the announcement, or from 6 hours before the estimate when that is earlier, through 24 hours after the estimate. Without an estimate, match from the announcement post through 7 days later. Saving an announcement or learning its time MUST match previously unclaimed resets in that period.

#### Scenario: Surprise reset inside the tolerance

- **WHEN** an account's weekly usage drops before its scheduled deadline two hours after the announced time
- **THEN** the reset is recorded for that account and window on the announcement

#### Scenario: Reset long before the announced deadline

- **WHEN** a reset is announced for the end of the next day and an account resets 20 hours before that time
- **THEN** the reset is attributed to the announcement

#### Scenario: Reset outside the tolerance

- **WHEN** a surprise reset was observed before the announcement and more than 6 hours before the announced time
- **THEN** nothing is attributed

#### Scenario: Announcement without a time

- **WHEN** a surprise reset is observed one hour after an announcement without a time was posted
- **THEN** the reset is attributed to that announcement

#### Scenario: Reset observed before the entry

- **WHEN** an announcement is saved whose window contains an unattributed surprise reset
- **THEN** that reset is attributed to the announcement

### Requirement: Only surprise resets are attributed

Scheduled resets and resets from a redeemed reset credit MUST NOT be attributed to an announcement, even inside its tolerance. An account whose own reset falls inside the tolerance MUST keep waiting for the announced reset.

#### Scenario: Own scheduled reset inside the tolerance

- **WHEN** an account's weekly window reaches its scheduled reset one hour after the announced time
- **THEN** nothing is attributed and the account still counts as waiting

#### Scenario: Redeemed reset inside the tolerance

- **WHEN** an operator redeems a reset credit on an account one hour after the announced time
- **THEN** nothing is attributed and the account still counts as waiting

### Requirement: Announcement states

The service SHALL report each announcement as `upcoming` while no account has reset and its time is ahead or unknown, `overdue` after its time has passed without a reset or confirmation, `confirmed` once the provider confirmed the rollout and no account has reset, `rolling` once at least one observable Codex account has reset, and `closed` afterwards. An account MUST count as reset once a tracked reset is attributed to it. Accounts whose usage is not refreshed MUST NOT count as waiting.

#### Scenario: Rollout in progress

- **WHEN** one of three observable accounts has an attributed reset
- **THEN** the announcement is `rolling` with one of three accounts reset

#### Scenario: Time passed without a reset

- **WHEN** the announced time has passed and no reset has been attributed
- **THEN** the announcement is `overdue`

#### Scenario: Confirmed before any reset is observed

- **WHEN** a confirmation is reported and no account has reset
- **THEN** the announcement is `confirmed`

### Requirement: Closing an announcement

An announcement MUST close when every observable Codex account has reset, when its matching window ends, or when an operator removes it. A tracker's report that an announcement expired MUST NOT close it: an announcement with a time stays open until its matching window ends, and the window of an unconfirmed announcement without a time MUST end 24 hours after the reported expiry if that is earlier than its regular end. Removing an announcement with attributed resets or tracker reports MUST keep it as closed history. Removing one with neither MUST delete it.

#### Scenario: All accounts reset

- **WHEN** every observable Codex account has an attributed reset
- **THEN** the announcement is `closed`

#### Scenario: Remove after observations

- **WHEN** an operator removes an announcement that has attributed resets
- **THEN** it is `closed` and its resets remain attributed

#### Scenario: Lapsed announcement

- **WHEN** a tracker reports an announcement as expired two hours after its time and no account has reset
- **THEN** the announcement stays `overdue`
- **AND** a surprise reset observed before its matching window ends is attributed to it

#### Scenario: Expired announcement without a time

- **WHEN** 24 hours have passed since a tracker reported an unconfirmed announcement without a time as expired
- **THEN** the announcement is `closed`

### Requirement: Projection with an announced reset

While an announced time is ahead, the weekly pace SHALL treat it as the reset of every Codex account that has not reset for the announcement and whose own reset comes later: the balance expires, the linear plan ends and the next week starts at the announced time. Accounts that have reset for the announcement, every account once the time has passed, and every account while the announcement names no time MUST be projected from their own data.

#### Scenario: Announced reset before an account's own reset

- **WHEN** an account's weekly window resets in three days and a reset is announced in one day
- **THEN** the pace plans that account's balance, plan and next week around the announced time

#### Scenario: Account already reset

- **WHEN** an account has an attributed reset for the open announcement
- **THEN** the pace uses that account's own new weekly window

#### Scenario: Announced time passed

- **WHEN** the announced time has passed and an account has not reset
- **THEN** the pace uses that account's own reset

#### Scenario: No announced time

- **WHEN** the open announcement names no time
- **THEN** the pace uses every account's own reset

### Requirement: Announced reset in the weekly pace response

The weekly pace MUST report the announced reset as one event with its time, the credits it returns and, when a recent burn rate is known, the credits that burn leaves unused before it. The accounts waiting for it MUST NOT also be listed with their own reset events.

#### Scenario: One event for the waiting accounts

- **WHEN** two accounts wait for an announced reset that is ahead
- **THEN** the pace reports one announced reset with their combined returned credits and no reset events of their own

### Requirement: Announced reset in "Coming up"

The dashboard SHALL offer the announcement entry in the "Coming up" header to users with operations write access, with the time entered in browser local time or marked as not known yet. "Coming up" MUST show the current announcement as one row for all Codex accounts with its comment, link and the trackers that reported it. While the time is ahead the row MUST replace the later return and refill rows of the accounts waiting for it. The row MUST stay listed until the announcement closes.

#### Scenario: Upcoming announcement

- **WHEN** a reset is announced within the "Coming up" horizon
- **THEN** one estimated row for all Codex accounts shows its comment, link, returned credits and share of the pool

#### Scenario: Announcement without a time

- **WHEN** the current announcement names no time
- **THEN** its row shows the time as open with the age of the post, and the 7-day view lists it apart from the days

#### Scenario: Rollout in progress

- **WHEN** resets have been attributed to the open announcement
- **THEN** the row shows how many accounts have reset, the first observed time and the credits still to come

#### Scenario: Confirmed rollout

- **WHEN** the provider confirmed the reset
- **THEN** the row is marked confirmed at the confirmation time and shows until when it stays open

#### Scenario: Time passed without a reset

- **WHEN** the announced time has passed and no reset has been attributed
- **THEN** the row stays listed and says the reset has not been observed yet

### Requirement: Announced reset on account cards and charts

While waiting, the weekly card MUST show the estimated deadline when it precedes the regular reset. Rollout or confirmation MUST replace the estimate with “any moment”. Otherwise the regular countdown applies. The weekly pace runway MUST mark the future estimate and name it as the next relief when it comes first. The quota chart MUST mark an attributed reset at its observed time.

#### Scenario: Waiting account card

- **WHEN** an account's weekly limit resets later than an announced reset that is ahead
- **THEN** the card marks the weekly limit and counts down to the announced time as an estimate

#### Scenario: Rollout reached other accounts

- **WHEN** another account has reset for the announcement and this account has not
- **THEN** the card marks the weekly limit and shows "any moment" in place of a countdown

#### Scenario: Observed reset on the quota chart

- **WHEN** an account's quota chart covers the time an announced reset was observed on it
- **THEN** the chart marks that time in the colour of announced resets, and the reset history shows the comment and link

### Requirement: Provider confirmation

A confirmation MUST extend the matching window to span from 6 hours before to 24 hours after the confirmation. For an announcement without a time the window MUST then end 24 hours after the confirmation. A confirmation alone MUST NOT mark any account as reset or close the announcement: only resets observed on the service's own accounts complete it.

#### Scenario: Late account after a confirmation

- **WHEN** a surprise reset is observed 20 hours after the confirmation of an announcement whose time passed 30 hours ago
- **THEN** the reset is attributed to the announcement

### Requirement: Several open announcements

More than one announcement MAY be open at a time. The current announcement, which the dashboard shows and the weekly pace plans around, MUST be the oldest one still open. A window of an account MUST count once per announcement, so a second surprise reset of the same window goes to the next open announcement or stays unattributed.

#### Scenario: Second announcement during a rollout

- **WHEN** a second reset is announced while the first announcement is still open
- **THEN** both are stored and the first stays current until it closes

### Requirement: Reset history

The service SHALL list the resets detected on Codex accounts during the last 90 days, newest first and optionally for one account, each with its window, used percentage before and after, observation time and kind: `scheduled`, `unexpected`, `redeemed`, or `announced` for a surprise reset attributed to an announcement, with that announcement's comment and link. Reading the history MUST require account read access.

#### Scenario: Attributed reset in the history

- **WHEN** a surprise reset was attributed to an announcement
- **THEN** the history lists it as `announced` with the announcement's comment and link

### Requirement: Reset history on the account page

A Codex account page MUST list each tracked reset with time, limit, kind, usage before and after, and the reason. The chart MUST mark each reset at its observed time with a colour and legend per kind. Both views exclude 5h refills without a filter.

#### Scenario: Weekly and 5h limit reset together

- **WHEN** an announced reset cleared an account's weekly and 5h limits in one snapshot
- **THEN** the history shows one weekly row with the announcement's comment and link

#### Scenario: Routine refills

- **WHEN** an account's 5h limit refilled on schedule
- **THEN** the history and the chart omit that reset

### Requirement: Tracker feeds

The leader replica SHALL read public trackers of the provider's reset announcements: TokenUsage and Codex Reset at most once a minute and NextReset at most once every five minutes, with an identifying User-Agent and conditional requests where the tracker supports them. A tracker that fails MUST keep its last successful check and expose the error. Reading a tracker MUST NOT block or change request routing.

#### Scenario: Tracker unavailable

- **WHEN** a tracker answers with an error
- **THEN** its status records the failed check and the announcements stay unchanged

### Requirement: Entries from tracker reports

Reports MUST be keyed by the X post they are about, so reports of several trackers about one post share one entry. A report MUST open an entry only while its reset is pending: a post sighted within 24 hours of its publication, a scheduled reset, or one confirmed within the last 24 hours. Codex Reset reports MUST NOT open an entry for a post no other tracker reported. Grants of banked reset credits MUST NOT open or change an entry.

#### Scenario: Two trackers report one post

- **WHEN** TokenUsage sights a post and NextReset later reports the same post as scheduled with a deadline
- **THEN** one entry exists, with that deadline as its time and both trackers as sources

#### Scenario: Backfilled post

- **WHEN** a tracker lists a reset post published three days ago for the first time
- **THEN** no entry is opened

### Requirement: Entry content from tracker reports

An entry MUST take its time from the newest post for which an announcement or detail report names one, its comment from the post text without links and within the comment length, and its link from the announcing post. Its confirmation time MUST be the earliest reported confirmation. Each tracker's first sighting of each post MUST be stored with its time.

#### Scenario: Deadline arrives later

- **WHEN** an entry was opened without a time and a tracker then reports a deadline
- **THEN** the entry gets that time and unclaimed resets inside its new window are attributed

### Requirement: Operator precedence over trackers

Once an operator saved an entry, trackers MUST NOT change its time, comment or link, and MUST still record confirmations, lapses and sources. An entry entered by hand before any report MUST be joined by the announcement a tracker then reports. An entry an operator removed MUST stay closed and MUST keep collecting its posts, so they never open a new entry.

#### Scenario: Operator corrects the time

- **WHEN** an operator saves a different time and a tracker reports the original deadline again
- **THEN** the entry keeps the operator's time

#### Scenario: Removed entry

- **WHEN** an operator removes an entry and a tracker reports a follow-up to its post
- **THEN** no new entry is opened

### Requirement: Tracker settings

The notification settings SHALL list each tracker with a switch, enabled by default, and its last successful check or failed check. A main switch MUST be on while any tracker is on and MUST switch all of them. Changing a switch MUST require operations write access and MUST be audited. A disabled tracker MUST NOT be read. The settings MUST credit the trackers with links.

#### Scenario: Disable one tracker

- **WHEN** an operator switches NextReset off
- **THEN** NextReset is no longer read and the other trackers keep creating entries

### Requirement: Entry dialog with tracker sources

The entry dialog MUST let the operator mark the time as not known yet. For an entry with tracker reports it MUST list every tracker with the time it first saw the latest post it reported and what it reported, and MUST state that saving keeps the operator's values and that removing stops the trackers from recreating the entry.

#### Scenario: Give an open entry a time

- **WHEN** an operator unchecks "time not known yet" and saves a future time
- **THEN** the entry has that time and plans the waiting accounts around it

### Requirement: Announcement on the weekly pace card

The weekly pace card MUST show the current announcement beside its verdict: the estimated time while it is ahead, that the time is open, that it is overdue, or how many accounts have reset once it is rolling out or confirmed.

#### Scenario: Rollout on the pace card

- **WHEN** one of three accounts has reset for the current announcement
- **THEN** the pace card shows that one of three accounts has reset

### Requirement: Rollout countdown freshness

The dashboard MUST refresh stale announcement data on return to the tab and during active polling. Only long-window resets MUST contribute to matching, progress and chart history. Waiting cards MUST stop estimating the deadline once rollout begins. The 5h limit MUST retain its individual timer.

#### Scenario: Returning to the dashboard
- **WHEN** a weekly reset occurred in the background
- **THEN** the account's card resumes its own countdown on refresh
- **AND** other accounts still waiting show rollout progress even before the estimated time

### Requirement: Next reset inside a tracked event

When a tracker adds a new announcement to the event of an earlier reset, the service MUST treat it as the next reset if the post was published after the first reset attributed to that entry. The next reset MUST get its own entry, or join the entry an operator made for it, and later posts of the event MUST belong to it. A post that only updates the time, or that was published before any attributed reset, MUST update the existing entry. An earlier post MUST keep the time and text it was reported with once a later post gives the event's time.

#### Scenario: Second announcement during the rollout

- **WHEN** one account has reset for an announcement and a tracker adds a later announcement with a new deadline to the same event
- **THEN** the later announcement gets its own upcoming entry with that deadline
- **AND** the first entry keeps its time and its attributed resets

#### Scenario: Reset postponed before the rollout

- **WHEN** no account has reset and a tracker adds a later announcement with a new deadline to the same event
- **THEN** the existing entry gets the new deadline and no entry is opened

#### Scenario: Entry made by hand

- **WHEN** an operator already entered the next reset
- **THEN** the announcement joins the operator's entry and keeps its values

### Requirement: Next reset after a finished one

A Codex Reset deadline for a post that joined a finished entry MUST open the next reset's entry, or join the one an operator made for it, when the post was made after the last account reset and the deadline is later than the post. A post a tracker reported as a confirmation MUST stay with the finished entry.

#### Scenario: Next reset announced after a finished one

- **WHEN** every account has reset, TokenUsage sights a post made an hour later and Codex Reset reports a deadline the next day for it
- **THEN** the post gets its own upcoming entry with that deadline
- **AND** the finished entry keeps its time and its attributed resets

#### Scenario: Late confirmation with a deadline

- **WHEN** NextReset reported that later post as a confirmation of the finished reset
- **THEN** no entry is opened

### Requirement: Passed time of a tracked event

A NextReset time that had passed when the event's latest announcing post was published belongs to an earlier reset and MUST be ignored.

#### Scenario: Event keeps the time of the last reset

- **WHEN** NextReset adds a post to an event whose time passed an hour before that post, and Codex Reset reports a deadline the next day for the post
- **THEN** the entry of the post takes the deadline from Codex Reset

### Requirement: Time update filed as its own event

When a NextReset event holds a time update and no announcement, the service MUST apply the update to the reset announced by the post the event's announcement group names, which MAY be any post linked to an entry. An update whose event names no announcing post MUST be ignored. The group of an event that holds an announcement MUST NOT replace that announcement.

#### Scenario: Time given in a later post

- **WHEN** an entry follows a post and a second post of the same announcement, and NextReset reports a new time as its own event whose group names the second post
- **THEN** the entry gets the new time
- **AND** no other entry is opened

#### Scenario: Operator saved the entry

- **WHEN** an operator saved the entry before the update arrives
- **THEN** the entry keeps the operator's time and lists the update as a source

### Requirement: Time update before its announcement

When no entry has the post a separate time update names and the event's reset is pending, the update MUST open an entry for the named post, dated with that post's publication time.

#### Scenario: Update seen before the announcement

- **WHEN** the named post is unknown and the update's reset is scheduled
- **THEN** an entry with the new time is opened, and later reports about the named post join it
