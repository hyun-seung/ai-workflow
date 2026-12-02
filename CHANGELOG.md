# Changelog

## Unreleased

## 0.0.1 — initial release label; no tagged release

- One checkout release authority in [VERSION](VERSION), independent of JSON schema and provider versions.
- Explicit-root local release helper, opt-in release-bound refresh and compact CLI output.
- Applied/current footer guidance; legacy task observations and approvals remain unchanged.
- Documented qualified shared-read timing/token observations and the coordinator result-translation failure; code correction remains a follow-up.

## Release rules

Use normal X.Y.Z (no leading zeros, suffixes or build metadata; each component at most nine digits). During pre-1 development, patch fixes compatible behavior/docs, minor introduces features or intentional breaking changes (describe migration), and major marks a deliberately reviewed stable contract. Never bump per response or task.

Collect pending changes under Unreleased. When preparing a release, choose the next version, move its practical notes into a matching heading and update VERSION together; run affected checks and independent review before requesting publication. A local VERSION is a release label, not proof of a published tag or remote latest. A source commit/push is separate from publishing a tag or release; record each only after confirmed evidence. Commit, push, tag and release publication require their existing explicit authorization. Published tags/releases are immutable: corrections receive a new version. Do not relabel historical tasks or rewrite schema versions.
