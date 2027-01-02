## Why

OpenAI's model list states each native model's instructions twice, as `base_instructions` and as `model_messages.instructions_template`. In production the repeats are about 270 KB of a 1.3 MB list. Codex 0.147 and later read the template and use `base_instructions` only without one (sub2api #9926).

## What Changes

- Codex clients from 0.147.0 up to, but not including, 1.0.0 receive entries without `base_instructions` when it equals the template.
- Older clients, clients without a version and the desktop app, which asks under its own 26.x version, keep both fields.
- The catalog tag distinguishes the two forms, so each client is announced the tag of the list it downloads.

## Impact

- Specs: `model-catalog-compat`
- Code: `app/modules/model_sources/instructions.py`, `app/modules/proxy/api.py`, `app/modules/proxy/catalog_tag.py`
- Clients that receive the shorter list download it once more after the update because its tag changes.
