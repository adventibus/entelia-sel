/-
  Entelia-SEL — releasing the User executor's ingress record (SEL7.3 I0′; DRAFT for
  entelia-formal, entelia-sel docs/spec/proposals/ingress-record-release.md, approved 2026-12-14)

  A releasing User executor decodes, besides its record, a watermark `low` (a natural number,
  0 before any release) and gives each input an optional order `seq` (the client's). I0′
  replaces I0's first clause (a `dispatched` entry is kept) by:
  * `low` never decreases;
  * an entry whose input is not below the final `low` is kept as I0 says;
  * an entry may be removed only when it is below the final `low` and settled in the view;
  * no entry below the final `low` is created.
  The rest of I0 (accepted entries kept or dispatched; new entries `BoundAuthorized`) and I1–I4
  are unchanged. That `low` rises only through the principal's release is, like admission
  itself, not in committed data (the release is never recorded): it is the program's obligation,
  shown by the witness tests. With `low` always 0, I0′ is I0 (`recordMonotone_of_low_zero`).
-/

import Entelia.SEL.Session

namespace Entelia.SEL

open Entelia.Foundation Entelia.Distributed Entelia.CEM Entelia.Core

set_option linter.unusedSectionVars false

variable {E Msg : Type} [DecidableEq E] [DecidableEq Msg]

local notation "C" => MessageMultiset Msg

namespace UserExecutor

variable {K Usr Cl Q Key Inp Rcpt Act Tgt : Type}

/-- I0′: the watermark in data, the order of an input, and the settled receipts (a reply
    committed: the SEL `done`). -/
structure Releasing (Msg Inp Rcpt : Type) where
  low : MessageMultiset Msg → Nat
  seq : Inp → Option Nat
  settled : Rcpt → Prop

variable (U : UserExecutor E Msg K Usr Cl Q Key Inp Rcpt Act Tgt) (R : Releasing Msg Inp Rcpt)

/-- The input `m` is below the watermark `l`. -/
def BelowLow (l : Nat) (m : Inp) : Prop := ∃ s, R.seq m = some s ∧ s < l

/-- SEL7.3 I0′: the record with releases. -/
def RecordMonotoneReleasing (h : List (CommittedExecution E C)) : Prop :=
  ∀ cm ∈ h, ∀ Λ', commitFinalView cm = some Λ' →
    R.low cm.view.data ≤ R.low Λ'.data ∧ ∀ κ,
      (∀ m r, U.record cm.view.data κ = some (.dispatched m r) →
        U.record Λ'.data κ = some (.dispatched m r) ∨
        (U.record Λ'.data κ = none ∧ BelowLow R (R.low Λ'.data) m ∧ R.settled r)) ∧
      (∀ m, U.record cm.view.data κ = some (.accepted m) →
        U.record Λ'.data κ = some (.accepted m) ∨ ∃ r, U.record Λ'.data κ = some (.dispatched m r)) ∧
      (U.record cm.view.data κ = none → ∀ e, U.record Λ'.data κ = some e →
        ¬ BelowLow R (R.low Λ'.data) e.input ∧
        ∃ u₀, U.principal cm.view.data = some u₀ ∧
          BoundAuthorized U.authorization U.cred U.dec u₀ (U.delegations cm.view.data) e.input)

/-- With the watermark always 0, I0′ is I0. -/
theorem recordMonotone_of_low_zero (h : List (CommittedExecution E C)) (hz : ∀ d, R.low d = 0)
    (hm : RecordMonotoneReleasing U R h) : U.RecordMonotone h := by
  intro cm hcm Λ' hf κ
  obtain ⟨-, hk⟩ := hm cm hcm Λ' hf
  obtain ⟨hd, ha, hn⟩ := hk κ
  refine ⟨fun m r h0 => ?_, ha, fun h0 e he => (hn h0 e he).2⟩
  rcases hd m r h0 with h1 | ⟨-, ⟨s, -, hs⟩, -⟩
  · exact h1
  · rw [hz] at hs
    exact absurd hs (Nat.not_lt_zero s)

/-- A released input is never taken again: below the final watermark, a commit creates no entry. -/
theorem no_entry_created_below (h : List (CommittedExecution E C)) (hm : RecordMonotoneReleasing U R h)
    {cm} (hcm : cm ∈ h) {Λ'} (hf : commitFinalView cm = some Λ') {κ} (h0 : U.record cm.view.data κ = none)
    {e} (he : U.record Λ'.data κ = some e) : ¬ BelowLow R (R.low Λ'.data) e.input :=
  (((hm cm hcm Λ' hf).2 κ).2.2 h0 e he).1

/-- Only settled entries go: an entry removed in a commit was dispatched with a settled receipt. -/
theorem removed_only_settled (h : List (CommittedExecution E C)) (hm : RecordMonotoneReleasing U R h)
    {cm} (hcm : cm ∈ h) {Λ'} (hf : commitFinalView cm = some Λ') {κ m r}
    (h0 : U.record cm.view.data κ = some (.dispatched m r)) (h1 : U.record Λ'.data κ = none) :
    R.settled r := by
  rcases ((hm cm hcm Λ' hf).2 κ).1 m r h0 with h2 | ⟨-, -, hs⟩
  · rw [h1] at h2; cases h2
  · exact hs

end UserExecutor

end Entelia.SEL
