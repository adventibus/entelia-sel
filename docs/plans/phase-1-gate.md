# Phase I gate: status of the completion gate (sel-target.md §13)

What this is: every item of sel-target.md §13 with its current status and evidence. Nothing here
counts as passed until the user accepts it at the gate. Statuses:

- **passed**: verified by a named test or reference scenario, at entelia-sel 16d58d7.
- **partial**: verified in part; the open part is named.
- **open**: not built, or built but with no evidence yet.
- **Phase II**: belongs to packaging (desktop and server); not part of this gate.

Evidence at 16d58d7 (2026-12-14), with entelia `feature/bounded-history` 5712f98 as the Engine
(`cargo test --workspace` passing):
- the full suite with artifacts: 260 passed, 2 skipped, 50 oracle histories conform;
- `deploy/reference` s1–s14 in one fresh run on each of two combinations, all passing except
  s6. s6 failed on a field name in its own stronger check, which now requires a run that
  exits 0 with the right output. After that fix, s1–s3 and s6 were rerun on `reference.yaml`
  and passed; `reference-2.yaml` has not had that rerun yet. In the run before, s6 "passed" on
  `reference-2.yaml` while every command failed: an earlier deployment's runtime container had
  been adopted (fixed, see 16d58d7).
- The two combinations:
  - `reference.yaml`: S3 (MinIO), bwrap, gpt-oss-20b;
  - `reference-2.yaml`: filesystem, container, Qwen3-235B.
- Both use Keycloak 26.4, the gateway, an MCP HTTP server and the model in a container.

| # | Item | Status | Evidence / what is open |
|---|---|---|---|
| 1 | Built from the minimal M0 | passed | every e2e test; s1 |
| 2 | A configurator failing mid-way resumes | passed | test_configurator_resumes_after_each_kind_of_failure, test_engine_restart_during_configuration |
| 3 | Package install and removal independent of registry registration | passed | test_every_package_runs_from_its_own_environment_installed_from_wheels, test_an_independent_package_is_installed_hosted_composed_discovered_and_used, test_a_worker_package_is_composed_into_a_non_root_registry_by_ordinary_executions |
| 4 | Conversation with a real OpenAI-compatible model | passed | s3–s10 on two models; test_gpt_oss_uses_discovered_tools_and_keeps_the_conversation |
| 5 | Dynamic tool discovery and schema-based calls | passed | test_initialization_is_a_graph_and_discovery_builds_the_catalog, test_a_refresh_rediscovers_services_tools_and_skills_between_turns; s5 |
| 6 | A new third-party tool, no agent change | passed | test_a_third_party_tool_is_discovered_and_used; s5 (acme/pdf) |
| 7 | Subagents with limited authority | passed | test_a_subagent_works_with_a_narrowed_workspace_and_its_own_auth_end, test_a_delegation_never_crosses_a_tenant; s7 |
| 8 | Context compaction and long conversations | passed | test_a_long_conversation_of_200_turns_stays_bounded; s10 (bound derived from the limits) |
| 9 | Skills discovered and executed | passed | test_skills_beyond_the_index_are_named_found_and_loaded; s4 |
| 10 | Workflows with user approval | passed | Defined 2026-12-14 (user): both. Per-tool approval: a call of a tool the operator's `approve` names waits for the user's yes through Interaction (test_a_call_the_operator_marks_waits_for_the_users_yes; through the gateway, yes runs once and no never runs: test_a_sandbox_run_waits_for_the_users_approval_through_the_gateway); a Stop while waiting refuses it and a late yes runs nothing. Approved multi-step plans: `plan__propose`, approved once, runs its tools without asking for the rest of the turn; a tool outside it is still asked; a refused plan returns the user's words (test_an_approved_plan_runs_its_tools_without_asking_again_in_that_turn_only); subagents cannot ask and run only the parent's approved plan. Prompts and uncertain effects as before (test_e2e, effect groups) |
| 11 | Cooperative Stop and legal executor ending | passed | test_a_follow_up_waits_and_stop_ends_the_turn_while_late_replies_are_recorded, test_a_stop_reaches_a_running_child_…, test_close_drains_returns_every_end_and_terminates. The Agent's Stop now stops what its turn started (`on_stop`, Sandbox start → cancel), a late start included, also after a Worker recovery at every commit (test_a_stop_cancels_the_runs_its_turn_started); closing a conversation cancels its background run on a real Sandbox while the session goes on (test_closing_a_conversation_cancels_the_runs_its_agent_started); a session's end disposes its Sandbox (test_ending_a_session_disposes_its_sandbox_and_ends_its_started_runs) |
| 12 | Local OIDC and external Keycloak | passed | Dex in the suite (test_users_sign_in_with_id_tokens_and_see_only_their_own); Keycloak on the reference deployment (s2) |
| 13 | Two tenants isolated in data and access | passed | test_a_delegation_never_crosses_a_tenant, test_another_user_cannot_reach_a_sessions_files; s12. Open (C5): tenant from IdP groups |
| 14 | Workspaces kept after the session ends | passed | test_a_sessions_files_and_history_outlive_it_and_a_new_session_reads_them: a command's output (through the Sandbox), a file written through the API and the conversation's archived transcript are kept after the session ends; the ended session reports `ended` and refuses new work; a new session reads all of it through the API and through its Agent's tools. Also test_a_conversations_history_is_its_archived_transcript_read_through_the_api |
| 15 | Filesystem and S3/PVC backends | partial | filesystem and S3: passed (both combinations, test_a_conversation_runs_on_s3_storage_with_no_local_fallback). PVC: Phase II (server) |
| 16 | Sandboxes of different sessions isolated | passed | test_each_session_has_its_own_sandbox, test_bwrap_isolates, test_a_container_isolates_and_sees_the_scope_only |
| 17 | Credential authority, scope and expiry | passed | test_a_reference_is_scoped_and_expires, test_an_expired_credential_reference_is_replaced_and_the_call_sent_again, test_the_flow_refresh_revocation_and_isolation |
| 18 | MCP over stdio and HTTP | passed | test_a_stdio_server_process_is_kept_per_credential, test_a_task_calls_an_mcp_server_over_streamable_http; s5 |
| 19 | Agent Worker failure at the harness's boundaries | passed | test_agent_worker_recovers_at_each_harness_boundary, test_recovery_at_every_commit_boundary_of_a_full_conversation; s8 |
| 20 | Tool Worker failure with uncertain | passed | test_an_uncertain_effect_is_reported_and_never_repeated, test_worker_lost_during_a_nonrepeatable_run; s8 (command ran once, uncertain reported) |
| 21 | State kept across an Engine restart | passed | s11, s13 |
| 22 | Restore checks resource and package compatibility | passed | packages: `entelia-packages check-lock` (formerly `artifacts.py check-lock`) refuses a lock whose packages are not among the artifacts (test_the_lock_admits_compatible_upgrades_only_and_workers_follow_it); Workers leave when their package leaves the lock; s11 restores across an upgrade and is served by the locked version. Resources: checked by the Workers each time they serve, a restored state included: the storage's identity (42) and no fallback (38) |
| 23 | Duplicate requests do not repeat external effects | passed | test_a_repeated_call_acts_once, test_a_used_key_with_another_request_is_a_conflict, test_a_replaced_worker_never_invokes_an_earlier_intent |
| 24 | Repeated answers to a resolved question | passed | test_interaction_asks_once_and_answers_through_iota (asked again: from the record) |
| 25 | The complete user gateway API | passed | completion matrix row D (all listed functions); s2–s14 |
| 26 | The same app on desktop and server | Phase II | |
| 27 | Runtime and packages installed without internet | passed (packages, this platform) | test_every_environment_installs_from_the_artifacts_with_no_network: `artifacts.py wheelhouse` gathers every pinned third-party wheel once; `install --offline` then makes every environment from the artifacts' wheels and the wheelhouse alone, hashes required, inside `bwrap --unshare-net` with an empty uv cache. Open for Phase II: the Engine binary and the Python runtime itself in the delivered bundle, and wheelhouses for the other platforms (macOS, Windows) |
| 28 | Integration with an independent inference process | passed (local process: `transformers serve`) | test_local_inference (opt-in, `ENTELIA_LOCAL_INFERENCE`): Qwen2.5-0.5B-Instruct served on CPU by a separate local OpenAI-compatible process (`transformers serve`), reached as a configured model service by the same `openai-compatible` driver; a turn answered by it; the process killed: the next turn's inference is a transient failure (finding #6), tried again after a backoff, the turn waiting; restarted by the operator's command: the turn completes, nothing recorded as failed. Found on the way: the drivers' transport failures were not all told apart. The Claude SDK's types counted as defects (three tries, then `program_error`), and a non-transient error status was retried as a defect. Now no connection, a timeout or a transient status (529 added) is `Transient`, and another status is `backend_error`. vLLM and llama.cpp's server use the same API and were not run here (no usable GPU driver on this machine) |
| 29 | One Model Worker, two Model executors on different endpoints | passed | test_one_model_worker_serves_executors_on_different_backends |
| 30 | An Agent gets a Model executor from a provider; Agent Worker has no inference access | passed | test_an_agent_provisions_its_own_model, test_the_provider_allows_only_the_policys_backend_and_model_pairs; the reference deployment keeps the key in the model container only (s12) |
| 31 | One Workspace Worker, filesystem and remote storage | passed | test_one_worker_serves_executors_of_different_backends |
| 32 | Workspace and Sandbox share one storage; Sandbox reaches the attached scope only | passed | test_one_bucket_shared_by_two_workers_backends, test_a_run_stays_within_the_bound_scope |
| 33 | A new MCP endpoint connected by an allowed provider request | passed | test_tools_listed_and_called_over_http_with_the_calls_credential, test_unknown_servers_and_transports_are_unresolvable |
| 34 | Two Auth executors with different trust domains | passed | 79f2b4a: an Auth executor names its domain (issuer, policy, credential store); test_two_auth_executors_of_different_trust_domains_never_share_a_credential, test_an_mcp_server_takes_references_of_its_named_trust_domain_only |
| 35 | Credential reference for another issuer, resource or audience refused | passed | references are issuer-bound (79f2b4a): refused across domains even in one shared store; test_a_reference_is_scoped_and_expires (resource), test_the_verifier_admits_only_the_issuers_tokens_for_the_gateway (audience) |
| 36 | Disallowed backend, model, URL or resource refused | passed | test_the_provider_allows_only_the_policys_backend_and_model_pairs, test_allowed_endpoints_match_whole_hosts_and_path_segments, test_an_unknown_resource_is_refused |
| 37 | After Worker replacement, same resource and runtime identity | passed | test_a_replaced_tools_worker_reaches_the_same_bucket_resource, test_the_runtime_identity_is_committed_at_bind_and_disposal_stops_runs |
| 38 | Unreachable or unresolvable backend: no fallback | passed | test_an_unreachable_s3_service_is_unavailable_never_a_fallback, test_an_unresolvable_driver_is_never_answered_nor_intended, test_a_missing_container_runtime_is_an_error_never_the_host |
| 39 | Uncertain non-repeatable operation not run again by another Worker | passed | test_worker_lost_during_a_nonrepeatable_run; s8 |
| 40 | New backend and package need no Engine or Core change | passed | acme/pdf (examples/acme-pdf) built, locked and hosted as the standard packages; the Engine untouched since T0′ |
| 41 | New adapter changes no other executor, Engine or provisioning contract | passed | the S3 and container adapters (storage_contract tests run each backend against the same contract) |
| 42 | Two Workers by different addresses serve the same resource; a different resource refused | passed | a storage carries its identity at its root, written by the deployment tool; Workspace and Sandbox Workers serve a resource only from a storage that says it is that resource. test_a_resource_is_served_by_its_own_identity_never_by_a_name_bound_to_it (127.0.0.1 and localhost; a directory and a link to it; another storage, unstamped or stamped as another, refused), test_a_storage_that_is_not_the_attached_resource_is_not_attached, test_the_identity_entry_is_never_a_users_file |
| 43 | Workspace: filesystem and S3, stable identity, scoped access across replacement | passed | 31, 37; s8 with MinIO killed |
| 44 | Sandbox: local and container runtimes | passed | test_a_persistent_container_runtime_over_s3, test_a_runtime_lost_with_its_worker_is_recreated_and_recorded, test_disposing_a_runtime_ends_its_started_runs; both combinations |
| 45 | Shared storage without shared authority; unsupported pair refused | passed | test_a_scope_on_s3_is_copied_in_and_nothing_else, test_an_attachment_that_cannot_be_materialized_is_refused_before_running |
| 46 | MCP at run time over stdio and Streamable HTTP, with auth and recovery | passed | 18, 33; test_an_mcp_server_behind_oauth_is_authorized_by_the_user_and_no_secret_is_committed, test_a_session_is_kept_per_credential_and_reopened_when_the_server_forgets_it |
| 47 | Auth stores selected per trusted configuration | passed | per trust domain: policy and credential store (79f2b4a); OpenBao and local stores (test_references_and_secrets_live_in_openbao). The identity store is the gateway's (OIDC issuer per deployment) |
| 48 | Per package: several targets, dynamic provisioning, independent deployment, no fallback, effect recovery | passed | 29, 31, 38, 44; effect classes (test_a_tool_has_one_effect_class, test_tool_records_follow_the_configured_class) |
| 49 | Adding an adapter changes no Engine, Core or unrelated executor | passed | 41 |
| 50 | Tools through descriptions and schemas, no hardcoded names | passed | test_a_third_party_tool_is_discovered_and_used; s5 with a real model |
| 51 | Agent initialization recovers at every boundary; no inference before InitReady | passed | test_initialization_is_a_graph_…, test_the_workspace_is_required_for_readiness, test_agent_worker_recovers_at_each_harness_boundary |
| 52 | Skills without hardcoded paths or loading every skill | passed | 9 |
| 53 | Bounded long conversations; transcript reachable; compaction survives failures | passed | 8; test_context_is_bounded_archive_before_discard_and_compaction_its_own_commits; history through the API |
| 54 | Restore leaves no unresolved artifact reference; no overwrite | passed | test_a_restore_never_overwrites_the_archived_transcript; archive per session (18bce7e) |
| 55 | Journal growth measured | measured | test_a_200_turn_conversation_measures_the_complete_durable_state; s10, s14 (about 23 KB per record; store unbounded without I0′). Replay time not yet measured |
| 56 | Construction checks on the Agent | passed | test_the_declared_construction, test_declared_contracts; oracle over 50 histories |

## Open before the gate, in order

1. Item 14: one targeted test.
2. Item 11: the Agent's Stop cancels the runs it started (C3).
3. Item 28: a local inference server.
4. Item 55: replay time.
5. Item 10: what "workflow" means needs pinning down with the user.
6. Matrix E: Workers on another machine (needs a machine), the CLI and Console as clients.

Decisions of 2026-12-14 (user):
- I0′ approved, ordered keys and a watermark (`docs/spec/proposals/ingress-record-release.md` §2).
- Workers across machines: no second host yet; the item stays open.
- The Engine's bounded-retention spec is to be drafted for review (entelia
  `docs/plans/history-lifecycle.md` §6).
