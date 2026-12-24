# Answer an unchanged catalog with "not modified"

## Why

Some clients send the `ETag` of their last catalog in `If-None-Match`. The proxy ignored it and sent the full 1.3 MB catalog again. This was 23 of 245 catalog downloads in the first 2.5 hours after the tag was introduced.

## What Changes

- A catalog request whose `If-None-Match` names the current catalog gets `304 Not Modified` without a body.

## Impact

- Authentication, key limits and the catalog build still run for every request, so a changed catalog is always sent.
- Affected spec: `model-catalog-compat`.
