## Why

Claude Code 2.1.355 stopped labelling its bundled SDK and runtime versions the way the version check read them. The
check failed and downloaded the same 166 MB package again every 15 minutes, about 16 GB a day. The Antigravity check
had the same flaw with its archive of over 100 MB.

## What Changes

- Read the Claude Code runtime from its Node.js release URL and confirm the last verified SDK version in the build.
- Remember a release or archive whose contents cannot be verified and never download it again.
- Repeat an interrupted download only at the next daily check.
- Raise the reviewed Claude Code baseline to 2.1.355; a newer reviewed baseline outranks an older discovered build.

## Impact

- A Claude Code release that moves to another SDK version waits for a review instead of being adopted.
- Small feed and manifest reads keep their short retry.
