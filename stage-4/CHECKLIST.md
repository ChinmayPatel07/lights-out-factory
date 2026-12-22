# Stage 4 acceptance checklist

Items 1-37 cite stage-1.md, 38-59 stage-2.md (S2), 60-71 stage-3.md (S3); they still apply (items 4, 70 and 71 are restated for stage 4 by 98 and 99). Items 73 on cite stage-4.md (S4). DECISIONS.md (D-n) settles ambiguities.

## Delivery, limits, durability
1. [§2] HTTP service with `Dockerfile` and `RUN.md`; one documented command builds and starts it, no manual setup.
2. [§2] Listens on `0.0.0.0:$PORT`; works with only `-e PORT` and a port mapping; no outbound network at run time (all dependencies installed at build).
3. [§2] 2 vCPU / 3 GiB; first healthy `GET /health` within 60 s of start.
4. [§2] Up to 50 concurrent requests, each answered within 1 s (10 s for reset/import) at full data volume: 20 teams, 300 deployments, 100 packages, 3,000 releases, 600 advisories, 30 packages per deployment, 180 days.
5. [§2] State survives a container restart including SIGKILL: every response already sent stays true afterwards.
6. [§1] All rules hold under concurrent requests and retries (no lost or double effects).

## Days, versions, names
7. [§3] Every state-changing request carries integer `day` >= 0; the service never uses its clock. `day` below the highest accepted -> `409 stale_time`, nothing changes. Highest day rises only on 200/201.
8. [§3] Windows: day `d` is in the windows when `d mod 7` is one of them.
9. [§3] Versions: `MAJOR.MINOR.PATCH`, each at most 9 digits, no leading zero, nothing else (no trailing newline, no non-ASCII digits); numeric component order; anything else -> `422`.
10. [§3] Ranges: `introduced`/`fixed` version or null, half-open; when both set `introduced` < `fixed` else `422`.
11. [§3] Package names `^[a-z0-9][a-z0-9-]{0,63}$`; ids `^[A-Za-z0-9_.:-]{1,64}$` (full match); ordering is plain string order.

## Runtime contract and callers
12. [§4] `GET /health` -> 200 when ready, no token.
13. [§4] Errors are `{"error":{"code","message"}}`; malformed body, missing field, wrong type (booleans are not integers), out of range, unknown field at any depth -> `422 validation_failed`; unknown id in path -> `404 not_found`. No 500s or non-JSON error bodies.
14. [§4] Check order, first failure wins: token, caller permission, path ids, body, repeated key, `stale_time`, state.
15. [§4] `POST /_test/reset` replaces all state -> 204; invalid body -> 422 changing nothing; ids and tokens unique non-empty strings; criticality int 1..5; windows non-empty distinct ints 0..6; each deployment's team listed. Afterwards highest day 0, no releases, advisories, scans, plans (or stored retry responses, D-6).
16. [§5] Bearer token required except `/health` and `/_test/*`: missing/unknown -> `401 unauthenticated`; known but not allowed -> `403 forbidden`.
17. [§5] Permission table: feed publishes releases, advisories, exploited flags; scanner reports scans; team reads own deployments and exposures; ops plans, changes, new tokens, reads every deployment, exposure, advisory and the summary. Another team's deployment -> 404 to a team.
18. [§5] `POST /tokens` (ops): exactly one of `role` (`feed`|`scanner`) or `team_id`, plus `token`, `day`; else 422. Unknown team 404; a token any caller holds or ever held -> `409 token_taken`; old token then unknown; 200 echo without the token.

## Releases and advisories
19. [§6] `POST /releases` -> 201 `{"release":{package,version,day}}`; same package+version again -> `409 already_released`.
20. [§7] `POST /advisories`: 1..10 ranges, severity int 0..100, likelihood int 0..1000, package need not exist -> 201 with `published_day`, `exploited_day: null`; known id -> `409 already_exists`.
21. [§7] `POST /advisories/{id}/exploited` -> 200 with `exploited_day`; again -> `409 already_exploited`; unknown id -> 404. `GET /advisories/{id}` (ops) -> `{"advisory":{...}}`.

## Deployments and scans
22. [§8] Scan replaces everything the deployment runs (empty list = nothing) -> 200 `{"deployment":...}`; package twice -> 422; unreleased package/version -> `409 unknown_release`, nothing changes.
23. [§8] `GET /deployments/{id}` (own team, ops): all fields, `packages` in package order, `last_scan_day` null before first scan.
24. [§8] `POST /deployments/{id}/changes` (ops): `day` and at least one of `criticality`, `windows`; new values apply from then on to record, weights and later plans; fix-by days of open exposures unchanged.
25. [§1.1] Only a scan changes what a deployment runs.

## Exposures, plans, summary
26. [§1.2, §9] Exposure exists exactly while the running version is inside a range; opens on the day of the scan or publication that makes it hold; closes when it stops; reopening is a new exposure; a version change that stays inside keeps `opened_day`.
27. [§9, §1.5] Fields and `fix_by` = opened_day + 7/30/90/180 by severity (>=90, >=70, >=40, else), set at opening, never changed; `exploited` iff flagged; `overdue` iff highest day > fix_by.
28. [§9] `GET /exposures`: order by deployment_id then advisory_id; team sees only its own; `deployment_id`, `limit` 1..500 default 100, `after`; `has_more`; 404/422 cases as written.
29. [§10] `POST /plans` (ops): `slots` int 0..1000 -> 201 echoing day, slots, upgrades `{deployment_id,package,version}`; second plan for a day -> `409 already_planned`; planning changes nothing that runs.
30. [§1.3] Every upgrade: deployment windowed on that day, package it runs, released version newer than running; at most `slots`; at most one per deployment and package.
31. [§1.4] Fewer than `slots` upgrades only when no further allowed upgrade would close an open exposure.
32. [§11] `GET /summary` (ops): day, open_exposures, overdue, exploited_open, risk = sum of criticality x severity x (10 if exploited) x (5 if day > fix_by), at the highest accepted day; exact integer arithmetic.

## Retries and state transfer
33. [§12] The seven POSTs require `Idempotency-Key` of 1..200 chars else 422.
34. [§12] Keys scoped to the caller (survive token change); same key + same body -> first status and body, no effect, including stored refusals; same key with other body or path -> `409 idempotency_key_reuse`; replay recognised before `stale_time`, and after restart.
35. [§13] `GET /_test/export` returns a JSON document (within 1 s at full volume) holding everything listed; `POST /_test/import` -> 204 and behaves as the exporter did; a document the service did not produce (including an altered one) -> 422 changing nothing.

## Outcome and quality
36. [§11, §14] The planner gives a quarter's loss clearly below the §14 starting policy on several simulator seeds, within the time limit, never breaking rules 30-31. Numbers recorded in `docs/OPTIMIZATION.md`.
37. [mandate] Readable, small modules; no dead code; no special-casing of test inputs; `harness run --stage 1` (host and isolated) prints `claimed stage: 1`.

## Stage 2 — ecosystems (S2 "Ecosystems", "Versions")
38. [S2 Ecosystems] Ecosystems `plain`, `wren`, `heron`, `crane`; a package is (ecosystem, name). `ecosystem` optional on releases, advisories, scan entries and yanks, default `plain`; any other value (incl. null, "") -> 422. Every record naming a package carries `ecosystem`.
39. [S2 Ecosystems] Duplicate check in a scan is per (ecosystem, name); deployment `packages` ordered by ecosystem name, then package name.
40. [S2 Ecosystems] `GET /exposures?ecosystem=` filters; any other value -> 422; combines with deployment_id, limit, after, team scope.
41. [S2 Versions] Text longer than 64 chars or not a version of the package's ecosystem -> 422 (releases, range bounds, scans, yanks); ASCII, full match.
42. [S2 plain] As §3.
43. [S2 wren] Grammar and order as written; build metadata ignored; a NUMERIC pre-release identifier is NEWER than an alphanumeric one (opposite of common practice); shorter identifier prefix is older.
44. [S2 heron] Epoch, 1-5 release numbers (zero-padded), one suffix; dev < a < b < rc < none < post, then suffix number.
45. [S2 crane] Epoch, upstream, revision (default 0); run-by-run comparison; `~` < end of run < letters < `.` < `+`; digit runs <= 9 digits, leading zeros allowed, compared as numbers.
46. [S2 Versions] "Same version" (neither older) applies everywhere: already_released, unknown_release, yank lookup, introduced < fixed, ranges, plan rules.
47. [S2 Versions] Records keep the text of the request that gave it: releases, ranges, scanned versions (deployment and exposure), upgrades as the plan wrote them.

## Stage 2 — plans, yanks, freezes
48. [S2 Plans] Upgrades of one wren/heron/crane package to the same version share one slot; each plain upgrade takes one; upgrades take <= `slots` slots; one per deployment and package.
49. [S2 Plans] Slots used < `slots` only when no further allowed upgrade would close an open exposure (incl. free riders on an existing slot).
50. [S2 Yanked] `POST /yanks` (feed, Idempotency-Key) -> 200 naming the release as released; never released -> 409 unknown_release; already yanked -> 409 already_yanked. No later plan upgrades to a yanked release; scans may still report it; re-releasing it is already_released.
51. [S2 Freezes] `POST /freezes` (team own, ops; Idempotency-Key) -> 201; `from` >= `day`, `until` >= `from` else 422; unknown or other team's deployment -> 404. Frozen on every day from..until of every freeze: no upgrade in that day's plan.
52. [S2 Upgrades] `/_test/import` accepts a stage-1 export: everything in `plain`, the quarter continues, completed responses repeat exactly. Stage-2 export/import round-trips yanks, freezes, ecosystems.

## Stage 2 — dashboard
53. [S2 Dashboard] `GET /dashboard`, no token, served by the service, loads nothing from another host.
54. [S2 Dashboard] Every `data-testid` in the table exists with the stated behaviour; open and refresh (keeps token and filter); the five summary fields as plain decimal integers; select values "", plain, wren, heron, crane.
55. [S2 Dashboard] `exposures` children are exactly the rows: first 50 of `GET /exposures` for the chosen ecosystem, in order; package "eco name", version, due = fix_by, state exploited > overdue > open.
56. [S2 Dashboard] `dashboard-error` visible with a message for a non-ops token and no part of the fleet shown; hidden/absent otherwise; no summary-* or exposure-* visible before a successful open.
57. [App quality] Coherent, responsive (narrow phone to wide desktop), keyboard reachable, readable contrast; distinct empty, loading, error states; screenshots in docs/screenshots/.

## Stage 2 — outcome and checks
58. [S2 A starting policy, §14] Planner loses clearly less than the stage-2 starting policy on several world_2 seeds; rules 48-49 never broken; time limits of item 4 hold (incl. 50 concurrent plans on different days).
59. [mandate] `harness run --stage 2` host and isolated prints `claimed stage: 2`; stage-1/ unchanged since f36bda5.

## Stage 3 — requirements and via (S3 "Requirements", "Top-level packages")
60. [S3 Requirements] A release may carry `requires`: at most 10 of {package, range{introduced,fixed}}, same ecosystem, not itself, each package once, range as §3 in the ecosystem's order; the package need not exist; else 422. Release records always show `requires` ([] when none).
61. [S3 Requirements] A package requires what the release of the running version (same version) lists; the requirement holds when the required package runs inside the range.
62. [S3 Top-level] Every exposure has `via`: names of the top-level running packages that reach the exposed package through requirements among running packages (itself if top-level), sorted, unique, [] if none.

## Stage 3 — plans (S3 "Plans")
63. [S3 Plans] After a deployment's upgrades in a plan are applied together, every requirement of and on an upgraded package holds (including against packages not upgraded or not running).
64. [S3 Plans] Slots used < `slots` only when no set of upgrades of one deployment that rule 3 allows to be added together (slot sharing counted, one per package) would close an open exposure.

## Stage 3 — reading the past (S3 "Reading the past")
65. [S3 Past] `as_of` on /exposures and /summary: integer 0..highest day, else 422, checked after limit and after.
66. [S3 Past] With as_of: exposures open at the end of that day with that day's version and via; exploited iff exploited_day <= as_of; overdue iff as_of > fix_by; summary day = as_of with weights on that day (criticality of that day); deployment_id, limit, after, ecosystem and team scope work as without.
67. [S3 Past] `GET /deployments/{id}?as_of`: criticality, windows, packages and last_scan_day as at the end of that day.
68. [S3 Past] History survives restart and export/import; days may be sparse or huge.

## Stage 3 — upgrades, outcome, checks
69. [S3 Upgrades] Import accepts stage-2 (and still stage-1) exports: releases require nothing, ecosystems kept, completed responses repeat byte for byte; afterwards `as_of` below the document's highest day -> 422 (also after re-export/import from stage 3).
70. [S3 A starting policy] Planner loses clearly less than the stage-3 starting policy on several seeds of every world_3 profile (standard, shared, staggered); rules 63-64 never broken.
71. [§2] Item 4 time limits hold at full volume for every request, incl. plans with requirements, as_of reads and 50 concurrent requests.

## Stage 4 — amendments, withdrawals, flags
73. [S4 Amendments] `POST /advisories/{id}/amendments` (feed): body `day` plus at least one of `ranges` (as §7: 1-10 ranges) and `severity` (integer 0-100); 200 `{"advisory": ...}` whose `ranges`/`severity` are the new values; unchanged fields keep their value.
74. [S4 Amendments, §4] Validation: neither `ranges` nor `severity`, `null` values, bad ranges or severity, an unknown field, a bad `day` -> 422; unknown advisory in the path -> 404; wrong token 401/403 (feed only).
75. [S4 Amendments] `POST /advisories/{id}/withdrawal` (feed): body `day` only (anything else 422), 200 `{"advisory": ...}`; from then on the advisory exposes nothing.
76. [S4 Amendments] Amending, withdrawing or flagging (§7) a withdrawn advisory is `409 withdrawn` (also a second withdrawal).
77. [S4 Amendments] Every advisory record (create, GET, amendment, withdrawal, flag responses, export/import) shows current `ranges` and `severity` and always `amended_day` (day of last amendment or null) and `withdrawn_day` (or null).
78. [§4, §12, S4] The new POSTs (amendments, withdrawal, acceptances) and the flag with `since` take the §4 check order (token, caller, path ids, body, repeated key, `stale_time`, state) and an `Idempotency-Key` as in §12 (missing/invalid 422; repeat with the same body returns the first response, also after a restart; same key different body/path `409 idempotency_key_reuse`).
79. [S4 Exploits found late] Flag with `since`: integer 0..flag's `day` else 422; `since` < `published_day` -> `409 before_publication`; `exploited_day` becomes `since` (without it the flag's `day`); an already flagged advisory is still `409 already_exploited`.

## Stage 4 — exposures over time, late scans
80. [S4 Exposures over time] Requests are ordered by `day`, requests with the same `day` by the order accepted; everything below is evaluated in that order.
81. [S4 Exposures over time] At a moment a deployment runs what its last scan up to that moment reported; an advisory has the `ranges`/`severity` of its last amendment up to that moment (or as published) and covers nothing before its publication or after its withdrawal.
82. [S4 Exposures over time, §9] An exposure runs from the moment rule 2 starts to hold until it stops; `opened_day` is the day of its first moment; one that closes (amendment, withdrawal, scan) and holds again is a new exposure with a new `opened_day`; an amendment that widens ranges opens exposures on the amendment's day.
83. [S4 Exposures over time] `fix_by` = `opened_day` + days of the severity the advisory has on the day read (highest accepted day, or `as_of`): 7/30/90/180 as §9; a severity amendment moves it; reads before the amendment still show the old value.
84. [S4 Exposures over time, S3 Past] Everything read (`/exposures`, `/summary`, `/deployments/{id}` and all of them with `as_of`) shows each day as known now: a late scan, an amendment or a withdrawal changes exposures, `version`, `via`, `opened_day`, `fix_by`, packages and counts of the days it covers; the sample's late scan (d1 dated 6 received on day 20) gives `opened_day` 6.
85. [S4 Late scans] A scan's `day` may be up to 14 lower than the highest accepted `day` (14 lower is accepted, 15 lower is `409 stale_time` changing nothing); every other request keeps §3's rule; a late scan does not raise the highest accepted day.
86. [S4 Late scans] A scan with a lower `day` than another scan of the same deployment changes what it runs only until the later scan; `last_scan_day` is the highest scan `day` of the deployment; a late scan after a later one leaves `GET` of the deployment unchanged except for the past.

## Stage 4 — reading what was known
87. [S4 Reading what was known] `known` with `as_of` on `/exposures` and `/summary`: integer from `as_of` up to the highest accepted `day`, else 422; `known` without `as_of` -> 422; checked after `as_of`.
88. [S4 Reading what was known] With `known`: day `as_of` as known at the end of day `known`, as if the only requests made were those accepted before the first accepted request with a `day` greater than `known` (so a late scan accepted afterwards is not in it); all other parameters (deployment_id, limit, after, ecosystem, team scope) work as without.
89. [S4 Reading what was known, §2] `known` reads give the same answers after a restart (also SIGKILL) and after export/import, and for sparse and huge days.

## Stage 4 — accepted risk, failed upgrades
90. [S4 Accepted risk] `POST /acceptances` (team own, ops): `deployment_id`, `advisory_id`, `until` (integer >= `day`), `day`; 201 `{"acceptance": {deployment_id, advisory_id, from: day, until}}`; unknown deployment or another team's to a team -> 404; no open exposure of that deployment to that advisory (incl. unknown advisory) -> `409 not_exposed`; `until` < `day` and other bad values 422.
91. [S4 Accepted risk] An exposure is accepted on a day when an acceptance of its deployment and advisory has `from` <= day <= `until`; every exposure record carries `accepted_until` (highest `until` among those covering the day read, else null), also with `as_of` and `known`; on a day accepted it is not `overdue` and weighs 0.
92. [S4 Accepted risk, §11] `/summary` on any day: accepted exposures stay in `open_exposures` and `exploited_open` (D-30), are not in `overdue`, and weigh 0 in `risk`; the weight of the day uses the severity of that day (item 83).
93. [S4 Accepted risk, §1] Rule 4 does not count an exposure accepted on the plan's day; rules 3, 63 and 64 still hold; a plan may still upgrade an accepted exposure's package.
94. [S4 Upgrades that fail] What a deployment runs changes only through scans (a plan changes nothing); a plan that was not carried out leaves exposures open without any error.

## Stage 4 — transfer, planner, checks
95. [S4 Upgrades, §13] Import accepts a stage-3 export (and still stage-2 and stage-1): advisories never amended or withdrawn, no acceptances, the quarter continues where the export left it; a response completed before the export repeats byte for byte; afterwards a scan dated before the highest `day` the document records is `409 stale_time`, and `known` below that day is 422 (D-27).
96. [§13, S4] A stage-4 export/import round trip (and a restart) keeps amendments, withdrawals, `since` flags, late scans and their order, acceptances, completed responses and the order needed for `known`; nothing else changes; reset clears it all.
97. [S2 Dashboard] Dashboard still meets 53-57 with the new fields (an accepted exposure shows its acceptance and is not shown overdue).
98. [§2, S3] Item 4 and 71 hold at full volume for the new requests: amendments and withdrawals of advisories running on 300 deployments, late scans of 30-package deployments, `known` and `as_of` reads, acceptances, plans, export/import; 50 in flight, each answered within 1 s (10 s reset/import, 60 s start).
99. [S4 A starting policy] Planner loses clearly less than the stage-4 starting policy on several seeds of every world_4 profile (standard, shared, staggered, interrupted); rules 63, 64 and 93 never broken.
100. [mandate] `harness run --stage 4` host and isolated prints `claimed stage: 4`; stage-1/, stage-2/ and stage-3/ unchanged since f36bda5, 6882916 and 3214bb2 (stage-3's last accepted commit).
