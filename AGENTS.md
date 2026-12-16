# Repository rules (`entelia-sel`)

The workspace rules in `../CLAUDE.md` also apply (branches, versions, releases). Until the user
says otherwise this repository has no `main`, no tags and no releases: work goes through
`feature/*`, `fix/*`, `docs/*`, `chore/*` into `develop`.

- **Programs only.** Everything here is ordinary programs on `entelia`'s public API and SDK. No
  Engine change, no store shortcut, no privileged path. If a contract seems unrealizable on the
  Engine, stop and report it; do not work around it.
- **Formal baseline.** The semantics are `adventibus/entelia-formal` `v0.1.2` (`1912d7b`;
  `spec/sel.md` for SEL), complete and frozen. Do not redesign them here.
- **No SEL in the SDK.** SEL concepts live here, never in `entelia`. What `entelia` provides
  (`entelia.packages`, `entelia-worker`, `entelia.testing`) is generic.
- **Packages stay independent.** No package imports another package; types are created by name.
  The shared library names no program.
- **Security obligations** (`docs/spec/security.md`): secrets and external tokens stay out of
  committed data and journal payloads; credential references are distinct from secret material;
  no claim of exactly-once execution or external rollback.
- **Check locally.** The whole suite passes against an `entelia-server` and `oracle-check` built
  from the `entelia` commit this depends on.
