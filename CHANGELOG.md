# Changelog

## Unreleased

- Resolve role instructions and skill tags from declared work artifacts, including HTML interfaces inside documentation tasks. Clarify that direct execution still applies the relevant writing and verification guidance.
- Mark repeated role feedback and distinguish accepted artifacts from revisions returned for correction. Backend work acceptance can now check the reviewed submission hash under the journal lock.
- Fix missed Java style violations when a diff changes only a multiline conditional operator, a null comparison or a `var` declaration after modifiers. Selected violations block submission recording.
- Add a pinned [Java logging reference](skills/backend-logging-review.md) for backend developers and verifiers who select `prepare --tag logging`. Cover argument evaluation, observed state and request context restoration.
- Add a [request example for existing backends](projects/README.md#기존-백엔드-코드를-개선할-때) covering behavior preservation and independent review. Clarify project style exceptions and keep documentation-only updates scoped to documents.
- Apply backend correction examples during the first implementation. Clarify direct processing order, logging boundaries, application-owned connections and original query limits. Flag calls inside Optional-style fallbacks for review without assuming I/O or enforcing a blanket lambda ban.
- Run the four Python CI shards one at a time after repeated hosted runner allocation failures. Preserve every shard and the independent frontend job. The first sequential hosted run passed.

## 0.16.0 — quality checks and role feedback source label, no tagged release

- Verify explicit before/after artifact hashes for private role feedback. Document scoped example reuse across the eight supported work roles while keeping format validation and user acceptance separate.
- Detect Java ternaries, direct null comparisons and repeated identifier-like strings in backend reviews. Explicitly selected syntax rules fail review and withhold submission recording; repeated strings remain review candidates.
- [Check saved office workbooks](runtime/office-authoring.md#전달-전-확인) for matching identifiers across comparison sheets and duplicate row or cell addresses after inserting data into formatted blank rows.
- [Discover checks per Maven and Gradle module](runtime/backend-analysis.md) and run a selected module explicitly. Show source evidence for Java dynamic Map review candidates.
- [Group reviewed feedback](scripts/feedback_patterns.py) by role and topic. Flag repeated requests and differing guidance for review without broadening project scope.
- [Track backend rework](runtime/backend-rework.md) during preparation and final submission with a private work key. Explicitly review whole files when Git history is unavailable. Keep user acceptance separate.
- [Discover existing backend checks](runtime/backend-analysis.md) and explicitly run one Gradle, Maven or Ruff check. Report skipped Java tasks separately from successful runs.
- Include the baseline file hash in backend reviews so private correction examples can be checked against both source versions.
- [Check backend preparation and changed lines](runtime/backend-quality.md#개발-전-준비와-제출-전-변경분-검사) with the existing skill catalog, optional private feedback and advisory Java/Python syntax checks.
- [Keep Stop diagnostics in 128-call segments](runtime/completion-hook.md#128건-단위로-기록-보존) for up to 4,096 calls. Inspect the latest segment by default or use `inspect --segment 1` for the original history.
- Reduce Python-level scanning of long text during native JSON depth checks. Keep the existing nesting limit, escape handling and full JSON validation.
- [Opt a coordinator session into local SQLite storage](runtime/request-measurement.md#승인-검토-귀속과-턴-자동-저장) for closed turns and their measured approval reviews. Use `status` to check the first save path without retrying collection. Replays preserve prior measurements and worker traces stay separate.
- [Preview up to four native turns](runtime/request-measurement.md#조율자와-추가-대화-턴의-사용량-빠른-확인) from one coordinator session in a single scan. Show missing measurements separately and leave approval-review usage unverified.
- Turn [previous corrections](principles/change-quality.md#기준-사례와-수정-피드백) into checks for the first design, screen or document. Review both the original failure and any valid behavior a broad fix could block.
- Startup diagnostics report whether a local feedback guide exists without reading it. Verify project and role preferences separately from the checkout version.
- Combine [skill tags](skills/README.md) in one lookup per role. The catalog now validates each entrypoint from the bytes used for its checksum.
- Use `python3 scripts/workflow.py check --project . --summary` for a short configuration report. Full output remains the default and both modes run the same checks.
- Use [previous corrections](runtime/backend-quality.md#실제-수정-사례로-읽기-기준-정하기) to check the first backend implementation and the final diff. Clarify state changes, mapping, logging and guard clauses with a [Java example](examples/backend-quality-trial/README.md#java-읽기-예시) that keeps a useful `else`.
- Clarify [project setup](projects/README.md) for linked source trees and optional private role preferences. A checkout includes neither personal records nor a scheduled collector.

## 0.15.2 — explicit Intel CI runner; no tagged release

- Pin Python/document fixture jobs to `macos-15-intel` after repeated ARM runner allocation failures. Keep the four test shards and existing validation commands; distinguish infrastructure cancellations from test failures and validate workflow changes on a new commit. Runner selection does not guarantee immediate capacity.

## 0.15.1 — pinned response closeout and diagnostic compatibility; no tagged release

- Reuse pinned v5 original and v6 followup Stop evidence in [worker closeout](runtime/completion.md#명시적-단일-stage-closeout), including explicit release and historical replay. Bind standalone settlement to the verified assignment and default requested settings. Independent recheck and an actual two-Stop closeout passed; replay made no extra native calls and preserved DB rows. Keep v1/v4 selections separate and reject inconsistent evidence.
- Classify early registration failures during automatic source selection without changing collection decisions or the diagnostic record schema. Cover malformed and foreign ledger inputs, private fixed errors and refusal without collection.

## 0.15.0 — automatic worker response collection; no tagged release

- Connect explicit new local/current/native-default Codex operations to the installed Stop path for response-record v5/v6 accounting. Freeze operation/config/root selection, acquire bounded official raw worker snapshots and retain received Stops through partial source flush and restart. Independent code review and a scoped real original/followup collection, exact DB replay and prior-row preservation passed; native exit, slot release and original config/policy preservation were checked separately. Keep legacy/manual APIs and failures. See the [automatic operation recipe](runtime/completion-hook.md#새-operation의-자동-응답-수집-v5v6); this does not establish app-wide coverage or token savings.

## 0.14.0 — explicit worker response accounting and backend guidance; no tagged release

- Add explicit Orca/Codex worker response-record accounting (v5 original/v6 followup), nested snapshot custody and pinned receipt-v2 recovery. Independent recheck and two real closed-worker captures, database import/restore and idempotent replay were verified with prior rows preserved. Legacy defaults and failures remain; installed automatic hooks do not select this family. See [the selection recipe](runtime/native-record.md#명시적-worker-응답-레코드-선택-v5v6).

- Refine backend logging around actual request/data flow, typed fixed structures, trace ownership, secret-safe output and real transaction facts. Preserve project-specific format/type choices, required audit events and transaction guarantees; add no runtime gates or automatic project refactoring.
- Clarify DTO/record preference, bounded dynamic JSON ownership and avoidance of convenience Map replacements or unnecessary logging DTOs. Default Java/Spring `var` usage to the application entry class while preserving explicit project rules.

- Connect weekly maintenance jobs to explicitly provisioned external refresh state, with a fresh acknowledgement per run. Shorten common startup guidance and move the existing managed-development entry contracts to a conditional document; preserve authorization, native admission, result and usage gates.

- Add bounded text excerpts with pinned continuation to the existing work-brief CLI, preserving file and JSON checks. Distinguish host sleep overlap from model/tool time in request measurements; these controls do not change power settings or establish token savings.

- Use linked shared instruction files for guidance refresh; send update messages to other conversations only on explicit request. Add a deterministic recovery sequence property test covering replay, restored usage rows and ownership changes without changing collection behavior.

- Record six existing developer conversations' guidance acknowledgements and one scoped Java/Spring Batch contract trial: 19 integration tests with mocked HTTP, an isolated PostgreSQL schema and consumer API fixtures. Reading acknowledgements and local trial results do not establish production adoption, independent review or reduced rework and cost.

- Split backend guidance into a shared entry point and task-specific details, retaining existing heading links. Add scoped historical-risk review and optional property-based checks, plus six public Python regression tasks with separate manual quality criteria and a bounded inode-oracle property test. Baseline tests are not agent-quality or savings measurements; no new skill dependency, model judge or runtime gate is added.
- Extend existing backend guidance with migration coverage, portable tests, bounded batch/pagination behavior, observation ownership and trace provenance, and concise reusable-module setup. Keep project-specific style choices local; guidance only, with no new runtime gates or measured quality/performance claims.

## 0.13.4 — verification-only recovery and scoped closeout guidance; no tagged release

- Allow the explicit verification-only route to retain an unreserved implementation retry when the preceding review has only passed/unverified criteria and valid prior gates. Preserve failed criteria, source drift, reservations, original custody/budget checks and historical results; report reused frontend gates consistently.
- Consolidate change-scoped verification and evidence reuse, validate the first required capture before bulk collection, and link frontend/designer guidance without reducing required independent review or claiming measured savings.
- Extend temporary preview/QA process guidance to ordinary work and stage transitions: record ownership and stop conditions, verify child/listener and command-session closure, and preserve explicitly retained or unowned services. No automatic process discovery or termination is added.

## 0.13.3 — workflow lint and measurement adoption notes; no tagged release

- Add a separate actionlint 1.7.12 workflow and local authoring check for Actions structure and expression contexts. Show main-branch workflow badges and distinguish the selected commit's outcome from historical failures.
- Record bounded adoption of one real closed turn through clone and case-local trace DB import/replay. Keep original evidence, broader workflow coverage and savings claims separate.

## 0.13.2 — response model compatibility and work measurement; no tagged release

- Accept and retain the optional model label in explicit response-record accounting while keeping legacy payloads and strict counter/identity checks. Document partial open-turn observations separately from closed-turn collection and whole-request savings.

## 0.13.1 — isolate CI native discovery; no tagged release

- Make fixture CLI discovery independent of a locally installed Orca. The CI-only executable fails on invocation, preserving mock boundaries without installing an app or skipping tests.

## 0.13.0 — startup diagnostics and repository checks; no tagged release

- Add optional startup diagnostics that distinguish the tool checkout's version and managed adapter support from unverified conversation adoption, role reading, consent and usage. Default startup output and its single connection probe remain unchanged.
- Consolidate current support limits and correct outdated architecture descriptions. Add parallel Python/document and Node fixture CI jobs; local checks and remote CI outcomes remain separate evidence.
- Restore the explicit saved-source validator's native turn argument. Retain source-turn mismatch refusals and align stale fixtures with explicit modes, early refusal, descriptor reads and the existing fourteen-dispatch policy cap.

## 0.12.1 — shared artifact-quality feedback across roles; no tagged release

- Consolidate reference selection, acceptance and recurring-feedback handling in the shared change-quality guide; retain backend-specific reading checks and remove duplicated general guidance.
- Connect role-specific comparisons for design, frontend, office and technical documents, coordination and verification without new agents, reports or runtime gates. Actual office-file validation and reduced rework remain future observations.

## 0.12.0 — observation consistency checks and smaller artifact output; no tagged release

- Add an opt-in `work_brief behavior` check for missing criteria/evidence and conflicting verdict, independence or usage declarations. It does not authenticate references or certify actual agent behavior, and never changes historical observations.
- Add a 512–8192 byte output budget to existing brief commands while retaining default output and explicit omission metadata. Clarify reuse of unchanged guidance when a new task awaits acknowledgement but its read-required list is empty. Output reduction is not a token or time savings claim.

## 0.11.8 — backend reference cases and pre-submission reading; no tagged release

- Ground readability checks in scoped before/after correction cases, distinguishing candidate code, user acceptance and later source changes. Keep private code and project-specific choices outside the shared guide.
- Connect developer cleanup and existing reviewer comparison to visible workflow steps, meaningful names and responsibility placement. No new agent, runtime gate or automatic quality score is added; reduced rework remains unverified.
- Proceed with project rules when no reference case is available, link cleanup claims to changed locations and checks, and distinguish recurring feedback from new requirements before updating project criteria.

## 0.11.7 — backend recovery, race and integration review guidance; no tagged release

- Extend existing checks to alternate execution paths, validation-to-delete races, cache failure scope, severity-aware logging and library activation side effects. Preserve project-owned recovery, locking, cache and deployment contracts.
- Clarify commit/publication order, end-to-end observation data checks and representative performance comparisons, including rejected alternatives. Guidance only; no new runtime behavior or automatic gates.

## 0.11.6 — backend naming, query and runtime-setting guidance; no tagged release

- Clarify action-oriented method names, setting units and downstream binding, injected time and safe immutable metadata reuse within the existing backend quality guide.
- Require evidence for query optimization and distinguish illustrative SQL, generated-code/build checks and IDE observations. Preserve project-specific structure, names and output contracts; no automatic gates are added.

## 0.11.5 — selected-source mutation diagnostic; no tagged release

- Report a session mutation during selected coordinator-source reading as `selected_source_changed`, preserving malformed-source and limit diagnostics. Existing refusal and collection safety checks remain unchanged.

## 0.11.4 — multi-database transaction review guidance; no tagged release

- Check database-specific persistence and transaction bindings when moving composition into services. Distinguish local transaction behavior from cross-database atomicity or snapshot guarantees; no new transaction mechanism or automatic gate is added.

## 0.11.3 — project reference checks and isolated verification guidance; no tagged release

- Compare user-selected reference code explicitly, clarify DTO/internal-model placement and follow project-owned error catalog boundaries. Check configuration prerequisites, execution modes and error-specific side effects while preserving contracts.
- Account for shared build outputs and test resources during parallel verification; distinguish skipped integration checks, source comparisons and actual baseline execution. Guidance only; no new automatic gates.

## 0.11.2 — backend type flow and scoped cleanup guidance; no tagged release

- Clarify visible workflow dispatch, justified type-specific classes, shared parsing and boundary-only conversions. Preserve trusted input provenance, failure behavior, ordered metadata, transactions and cleanup when simplifying parameters or repeated checks.
- Require explicit coverage accounting for user-requested whole-codebase cleanup. These are instructions for existing implementation and review, without new automatic gates or universal branch-style rules.

## 0.11.1 — backend boundary and verification guidance; no tagged release

- Clarify authentication, request validation, policy-dependent business checks, typed response conversion and feature-owned error catalogs within the existing backend role. Preserve public serialization contracts, approved defaults and project-specific choices.
- Bind verification claims to the tested source when concurrent edits occur, and check retired-feature remnants in packaged outputs. These are authoring/review instructions, without new runtime or CI gates; no product-specific policy is promoted to a universal rule.

## 0.11.0 — scoped code-quality skills; no tagged release

- Connect pinned Clean Code writing/review/refactoring and reference-only architecture guidance to backend, architect and verifier roles. Preserve concrete classes unless a current substitution or external dependency boundary warrants an interface; do not generate interfaces at every layer.
- Keep project security, error ordering, transaction and file-layout contracts above upstream heuristics. Select relevant references and impact-based checks within existing work; installation and reads are separate from actual-code validation, without new agents or automatic gates.

## 0.10.0 — pinned Spring backend skill; no tagged release

- Add a pinned Spring Boot skill seed and task-specific selection/read/use/evidence guidance for backend development and existing verifier review. Preserve project naming, layers, transaction and API contracts over upstream defaults; no new worker/model, global installation or runtime gate is introduced.
- A local pilot reproduced manual dependency/configuration bypass and passed five real-container checks on Java 21 / Spring Boot 4.2. JPA/database/HTTP coverage, complete product adoption and time/token savings remain separate.

## 0.9.3 — backend quality guidance; no tagged release

- Add a shared backend implementation and code-quality review guide, referenced by the backend and verifier roles. Preserve project-specific style and transaction contracts, use stack guidance selectively, and assess requirement compliance and maintainability in the existing review. This is guidance, without new agents, external skill installation or automatic CI gates.

## 0.9.2 — closeout timing provenance; no tagged release

- Add response-only timing provenance and current-call elapsed seconds to explicit stage closeout. Historical replay retains original helper/phase durations; report-only recovery remains a current measurement. Existing journals, lifecycle gates and no-option settle output are preserved. This clarifies measurements and does not establish time or token savings.
- The implementation's closed coordinator turn was explicitly measured and imported with duplicate-free replay and prior DB rows preserved. Regression checks cover fresh/pending calls, saved replay and report-only recovery. Phase timings and selected-turn tokens remain separate; no matched before/after savings are claimed.

- Clarified the evidence required before collecting separate approval-review usage; approval IDs and execution settings are not token measurements. Keep unsupported historical gaps unmeasured and distinguish them from actionable follow-up work.

- Connected office-author guidance to explicitly selected private feedback profiles, separating observations, candidate categories and confirmed preferences. Distinguish shared writing standards, document-specific choices and file defects; compare feedback within its document/version scope and preserve essential explanations while removing duplication. This is guidance, without automatic export, background collection or new model invocation.

## 0.9.1 — shared-read closeout compatibility; no tagged release

- Allow explicit ordinary-required `shared-read-v1` stage closeout through the existing helper, revalidating canonical bounded access declarations before mutations and historical replay. Technical shared-read remains unsupported; native defaults and checked result/Stop/ownership gates remain.
- After independent code review, one genuine shared-read reviewer stage completed through the helper. Exact replay made no further native calls and preserved DB rows and saved usage evidence; exact native closure and original policy restoration were verified. Synthetic API and CLI checks cover refusal and checkpoint recovery. Whole-workflow time and token savings remain unmeasured.

## 0.9.0 — explicit response-record accounting; no tagged release

- Added explicit schema2 coordinator-only `token_usage_record` accounting with separate provenance, strict response and cumulative reconciliation, immutable review and append replay. Legacy malformed token_count remains a refusal; coverage is partial.
- Separated the full-stream active boundary from retained selection witnesses so valid later turns do not cause a false rejection. After independent review, one genuine closed coordinator turn passed fresh DB clone import, append replay and restore/reimport with prior rows and immutable evidence preserved. Native stage closure and original policy restoration were verified separately. This does not establish whole-request coverage or time/token savings.

## 0.8.1 — bounded coordinator reading guidance; no tagged release

- Refined coordinator reading and reporting guidance to select relevant fields, retain private logs by reference and expand incomplete output only where needed. Existing inspection tools and verification gates remain; no automatic context rotation or measured token savings are claimed.

## 0.8.0 — explicit closed coordinator-turn collection; no tagged release

- Added explicit schema2 closed coordinator-turn streaming selection with immutable reviewed prefix, initial/import source anchors and bounded compact evidence; legacy defaults remain. See [the operational contract](runtime/coordinator-collection-flow.md).
- Fixed legacy ownership comparisons that treated null dispatch IDs from different coordinators as the same dispatch. After independent review, one explicitly selected real closed coordinator turn passed clone and actual DB import, append replay, clone restore/reimport and prior-row preservation. Original failures remain preserved. This establishes partial selected-turn collection, not full usage coverage or savings.

## 0.7.0 — explicit single-stage closeout; no tagged release

- Added explicit single-stage closeout to the existing settle helper, retaining native defaults and checked result/design gates. Revalidate registered ownership on fresh work and historical replay; preserve partial progress and bounded release intent. Support the observed official requested-settings location and reject conflicting evidence.
- After independent review, one newly reserved ordinary-required stage completed through the real helper entrypoint. Exact replay made no native calls and preserved DB rows and saved records; original policy restoration was confirmed. The earlier failed technical-stage attempt remains preserved. Other runtime combinations, full usage coverage and time/token savings are not established by this case.

## 0.6.0 — forward operation usage collection; no tagged release

- Added explicit operation-scoped usage opt-in for new registered Orca/Codex starts, pre-invoke readiness checks, original Stop anchoring and later closed-turn collection. Preserve ownership checks and legacy behavior; keep declared source aliases and observed canonical provenance bound in immutable metadata.
- Verified the affected hook and recovery suites (80 distinct methods), reused unchanged guard evidence, and completed four independent synthetic review methods. A real two-turn Mac Orca/Codex operation exercised the account sessions alias: both turns were collected automatically, clone import/replay and actual receipt replay did not duplicate usage, and prior DB rows remained unchanged. Native release and original policy restoration were verified separately.
- Collection requires explicit registration, opt-in and an installed, delivering hook. Historical failures remain preserved; coordinator, approval and unsupported-provider coverage is incomplete. This does not enable all-session collection, install hooks globally or establish token savings.

## 0.5.3 — shared change-quality guidance; no tagged release

- Consolidated quality criteria for PRs, documentation, code, comments, tests and reports in one shared guide, referenced by authoring roles, task templates and submission checks. Preserve necessary contracts and distinguish required corrections from optional style advice.
- Configuration, added local references, release authority and documentation diffs were checked locally. These are instructions within existing review duties; no new automatic gate, AI detector or model invocation was added.

## 0.5.2 — evidence-based design review guidance; no tagged release

- Strengthened next-task design review guidance: derive review criteria from original requirements and current code before evaluating the author's rationale, trace requirements through design and planned verification, and assess important claims with concrete failure scenarios and relevant evidence. Distinguish same-context self-checks from separate review sessions, bound correction reviews to original budgets and affected scope, and reserve other-model/expert reviews for justified needs. No execution schema, native adapter, model default or frozen task history changed; guidance effectiveness and token savings remain unmeasured.
- Connected the shared guide to entry, architect, verifier and coordinator instructions. Configuration, local links and release-version checks were self-checked; no new native design-chain trial or independent behavioral validation is claimed.

## 0.5.1 — preserve continuous approved goals; no tagged release

- Clarified continuous execution of an approved overall goal: stage completion, plan updates and follow-up explanations do not end an actionable implementation request. Continue ready authorized work, preserve explicit report-only/stop requests and genuine blockers, and follow native asynchronous wait requirements without repeated permission prompts. This is guidance, not an automatic resume hook.
- Connected the short entry guidance, coordinator role and shared final-response decision criteria. Local links and boundaries were self-reviewed; actual continuation in an existing app conversation requires separate observation.

## 0.5.0 — instruction-role discovery; no tagged release

- Added optional `request_router.py catalog --include-guidance` to expose instruction-only document roles separately from configured execution profiles. Default output, routing eligibility, models and native execution boundaries remain unchanged.
- Verified 29 focused routing methods, actual catalog/route CLI boundaries and byte-identical default catalog output against the previous committed implementation. Role summaries expose references without loading instruction bodies; malformed references and invented profile fields reject.
- Updated remaining priorities around measurement coverage, real-work efficiency, consumer version adoption and demand-driven supported execution paths. Business-document trials remain deferred to future actual tasks and user-supplied revisions.

## 0.4.0 — business document author and editor; no tagged release

- Added the `office-author` role and discoverable role skill for business spreadsheets, reports and forms. Preserve templates and business rules, remove duplicated explanation and evidence, and verify calculations and rendered output with the environment's available format skill.
- Connected common request guidance, coordinator handoff and external-skill role filtering. Current-AI role application remains separate from native execution stages and model settings; installed format capabilities must be checked in the actual environment.
- Clarified parallel scheduling tradeoffs: bundle small related changes and compatible final reviews, parallelize prepared independent critical-path work, and distinguish shorter elapsed time from increased worker tokens. Existing quotas, frozen plans and required reviews remain intact.
- Role filtering, configuration, links and skill metadata were checked. Actual workbook quality and user revision patterns will be assessed during future authorized document work; no trial workbook, causal savings or app-wide automation is claimed.

## 0.3.0 — explicit local experience recall; no tagged release

- Added optional read-only `recall` API/CLI for a bounded list of pinned experience records. Exact domain/task-type/claim matching, fresh assessment against explicitly allowed summaries, stable ordering and omission counts keep retrieval small and auditable.
- Negative, inconclusive, confounded and incomplete records remain visible. Stored eligibility flags are not trusted, and candidates require current-context review; there is no automatic history search, adoption or execution.
- Verified 26 focused methods, 54 independent cases and nine independent synthetic CLI calls. An existing inconclusive record was actually retrieved without changing its evidence, configuration, ledger or database rows; initial fixture failures remain preserved.
- Confirmed both native closures, collected Stop usage, unchanged-row SQLite replay and exact policy restoration. Actual time/token savings and complete coordinator/approval usage remain unverified.

## 0.2.0 — review-only worker followup selection drafts; no tagged release

- Optional `build_worker` / `--worker` generates a review-only followup selection from one explicitly pinned source and registered operation. It derives assignment/message hashes without importing usage or authorizing native actions; existing coordinator and collection routes remain separate.
- Explicit owned read-only sources may retain provider-created `0644` files and `0755` parents when neither is writable by other users. Metadata/output privacy and all identity, pin and eligibility checks remain strict.
- Verified 60 focused tests, an independent 15-case correction review and equality/immutable replay against one previously reviewed real selection without changing its source permissions or database rows. Initial design and adoption failures remain preserved, alongside the separately approved correction and eight exact native closures with collected Stop usage.
- Actual implementation followed independent design review and a final review of the changed source. Drafting still requires private message review and a separate collection decision; this is not automatic attribution, full coverage or a token-savings claim.

## 0.1.2 — leading empty usage notification compatibility; no tagged release

- Distinguish explicit `token_count.info:null` notifications from malformed counters. Only a leading prefix inside a validated closed turn is skipped before its first real counter; missing usage stays unavailable and existing baseline, increment, subset and ownership checks remain strict.
- Verified 80 focused methods and an independent 24-case review including four actual synthetic CLI runs, retaining initial failures and the targeted timestamp-expectation correction.
- Recovered one previously received worker Stop through clone import/replay/restore and actual import/replay. One usage event and its separate profile observation were added without duplicates or changes to prior records, source or historical failed verdicts.
- All ten registered workers for that selected request now have collected receipts. Four unassociated receipts and coordinator/approval coverage remain unmeasured; this is not complete request coverage or a savings claim.

## 0.1.1 — native default followup profile compatibility; no tagged release

- Explicit worker followup collection preserves observed null requested model/effort as no override, while requiring every explicit request and actual effective/selected-context profile to match expectations.
- Missing or malformed launch proof, native identity mismatches and unknown or mismatched effective/context values still reject before import. Existing schemas, saved measurements and replay checks remain unchanged.
- Verified 45 focused tests and an independent 41-case API/CLI review. A selected closed reply from an existing native-default worker passed clone import/replay/restore and actual import/replay, appending one followup event while preserving original measurements, receipts and prior rows.
- The initial blocked 0.1.0 adoption evidence remains retained. Ten native executions were closed and the original policy restored; one earlier invalid-counter observation remains pending/unmeasured. Collection is partial and explicit, not automatic followup coverage or a token-savings claim.

## 0.1.0 — explicit worker followup usage; no tagged release

- Added optional finite worker selection files for stable original-interval replay and explicitly bound closed followup turns with original assignment/operation/native identity proof.
- Added v4 worker usage, physical-owner conflict checks, legacy/event union, saved recovery validation and bounded immutable metadata-only gap observations in collector CLI JSON.
- Collection remains partial; automatic followup hooks are unsupported. Applied task 0.0.4 and original saved history remain frozen. Independent review and parent adoption/native lifecycle verification are separate requirements.
- Independently rechecked worker-followup recovery and legacy compatibility, retaining initial failures and original measurements. Actual adoption of an existing native-default worker is blocked before database import because its unset requested model/effort is rejected despite matching effective values; compatibility correction remains pending.
- Added explicit `check --prepare-state` for one missing private refresh-state directory, fixed safe reason/hint diagnostics, and current-only local version observations when a version-aware check fails. Existing permissions, history and applied-version declarations are preserved.
- Verified 32 focused refresh/version tests, five independent boundary methods and an owned local prepare/check/read/ack/replay flow. The release-authority smoke test now checks the actual VERSION bytes and hash instead of pinning the initial release number.
- Clarified unknown-version diagnosis and footer reasons, distinguishing legacy task history, current checkout observation, failed checks and actual applied release without rewriting historical records. Source publication does not update other clones or certify other apps' state.

## 0.0.4 — compatible explicit Stop routing and safe reasons; no tagged release

- Optional bounded exact `ignored_session_ids` skips source access for explicitly excluded valid project Stop events; unlisted workers remain strict and excluded usage remains unmeasured.
- Routing stays outside the original six-field measurement binding, preserving saved receipt/recovery replay without rewriting history or relaxing measurement/run/plan checks.
- Stop warnings use fixed safe reason codes even when optional diagnostics are saturated or unavailable; unknown causes remain unknown. Descriptor append persistence and diagnostic capacity remain unchanged.
- This task retains its previously applied 0.0.3 workflow version. Real private routing application and native lifecycle verification remain separate from code checks.
- Verified 152 distinct focused methods and six independent risk groups with 28 CLI children. Applied one explicit coordinator exclusion to the existing private worker collector; a control event returned quiet JSON without source access, per-session artifacts or DB changes.
- Confirmed both registered worker Stop receipts, SQLite import/replay and a closed reviewer's unchanged receipt recovery under the new routing config. A backend's later unbound followup made current dispatch usage unavailable; its replay refusal and original first-turn measurement were preserved. This does not establish complete coordinator or multi-turn usage, or the historical warning's exact cause.

## 0.0.3 — compatible checked-result requirement; no tagged release

- Optional `result_requirement="required"` freezes checked completion at new ordinary Entry/Controller or unplanned Batch admission, retaining omission behavior and historical applied versions.
- Required submissions retain canonical parsed-report and receipt digests atomically; next/Entry/Batch report actual stage proof omissions and block dependent admission.
- Explicit unsupported combinations reject; native defaults, permissions, quotas and independent review gates remain unchanged. This is coordinator assertion consistency, not authentication or an app interceptor.
- Rechecked the original Batch selection under the completion locks and fixed private CLI errors for separate, equals and accepted-prefix option forms; 131 focused methods and 14 independent recheck methods passed.
- Verified fresh required-mode admission through two actual read-only roles: omitted reports reject without changing control records, checked submissions retain proof, and identical replay preserves records. Six exact native closures, registered Stop collection, SQLite import/replay and original-policy restoration were checked separately; app-wide enforcement and token savings remain unverified.

## 0.0.2 — compatible optional result admission; no tagged release

- Added strict machine verdict and separate basis, bound to the original ordinary stage and receipt.
- Added optional Controller CLI/API and unplanned Batch checked completion; invalid/conflicting reports fail before state mutation.
- Preserved pending independent-review criteria at developer handoff while retaining all-criteria pass at final review; verified the real final submission rejection, success and replay paths after independent recheck.
- Preserved no-report behavior and historical 0.0.1 task observations; unsupported extended checked modes reject explicitly.
- Added finite synthetic API/CLI regressions and documented custody, supported scope and separate parent lifecycle checks.

## 0.0.1 — initial release label; no tagged release

- One checkout release authority in [VERSION](VERSION), independent of JSON schema and provider versions.
- Explicit-root local release helper, opt-in release-bound refresh and compact CLI output.
- Applied/current footer guidance; legacy task observations and approvals remain unchanged.
- Documented qualified shared-read timing/token observations and the coordinator result-translation failure; code correction remains a follow-up.

## Release rules

Use normal X.Y.Z (no leading zeros, suffixes or build metadata; each component at most nine digits). During pre-1 development, patch fixes compatible behavior/docs, minor introduces features or intentional breaking changes (describe migration), and major marks a deliberately reviewed stable contract. Never bump per response or task.

Collect pending changes under Unreleased. When preparing a release, choose the next version, move its practical notes into a matching heading and update VERSION together; run affected checks and independent review before requesting publication. A local VERSION is a release label, not proof of a published tag or remote latest. A source commit/push is separate from publishing a tag or release; record each only after confirmed evidence. Commit, push, tag and release publication require their existing explicit authorization. Published tags/releases are immutable: corrections receive a new version. Do not relabel historical tasks or rewrite schema versions.
