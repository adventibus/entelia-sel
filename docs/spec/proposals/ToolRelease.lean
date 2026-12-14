/-
  Entelia-SEL — releasing Tool record entries (SEL4 T0′; DRAFT for entelia-formal,
  entelia-sel docs/spec/proposals/tool-record-release.md, approved 2026-12-14)

  A releasing Tool decodes, besides its state `(s, rec)`, a bound `low(c̄)` per service end (none
  until the caller releases), and reads `release(b)` messages. T0′ replaces T0:
  * `low` never decreases, and it changes on `c̄` only in a commit that reads a `release(b')`
    through `c̄`, to `b'`;
  * at or above the final `low`, the laws of T0 hold unchanged;
  * below it, no entry is created and no entry becomes another; an entry may be removed.
  With no release ever read, T0′ is T0 (`recordMonotone_of_release_never`).
-/

import Entelia.SEL.Tool
import Entelia.SEL.Registry

namespace Entelia.SEL

open Entelia.Foundation Entelia.Distributed Entelia.CEM Entelia.Core

set_option linter.unusedSectionVars false

variable {E Msg : Type} [DecidableEq E] [DecidableEq Msg]

local notation "C" => MessageMultiset Msg

namespace Tool

variable {S Key Req Res : Type} [LT Key] [LE Key]

/-- T0′: how a Tool's data gives its release bounds, and the release message. -/
structure Releasing (E Msg Key : Type) where
  low : MessageMultiset Msg → Endpoint E → Option Key
  release : Msg → Option Key

/-- `κ` is below the bound `l`. -/
def Below (l : Option Key) (κ : Key) : Prop := ∃ b, l = some b ∧ κ < b

variable (T : Tool E Msg S Key Req Res) (R : Releasing E Msg Key)

/-- The release bound of `c̄` at the end of a commit (none if the commit ends the executor). -/
def finalLow (cm : CommittedExecution E C) (cb : Endpoint E) : Option Key :=
  (commitFinalView cm).bind fun Λ => R.low Λ.data cb

/-- The T0 laws for one `(c̄, κ)` of commit `k` (as in `RecordMonotone`). -/
def KeptAsT0 (h : List (CommittedExecution E C)) (k : Nat) (st st' : State S E Key Req Res)
    (cb : Endpoint E) (κ : Key) : Prop :=
  (∀ q r, st.record cb κ = some (.done q r) → st'.record cb κ = some (.done q r)) ∧
  (∀ q, st.record cb κ = some (.intent q) →
    st'.record cb κ = some (.intent q) ∨ ∃ r, st'.record cb κ = some (.done q r)) ∧
  (st.record cb κ = none → ∀ e, st'.record cb κ = some e →
    ∃ ro, ReadOccurrence h ro cb ∧ T.protocol.call ro.message = some (κ, e.request) ∧ ro.step.1 ≤ k)

/-- SEL4 T0′: the record with releases. -/
def RecordMonotoneReleasing (h : List (CommittedExecution E C)) : Prop :=
  ∀ (k : Nat) cm st st', h[k]? = some cm → T.viewState cm = some st → T.finalState cm = some st' →
    ∀ cb,
      (∀ b, R.low cm.view.data cb = some b → ∃ b', finalLow R cm cb = some b' ∧ b ≤ b') ∧
      (finalLow R cm cb ≠ R.low cm.view.data cb →
        ∃ b' μ, finalLow R cm cb = some b' ∧ ReadsMessage cm cb μ ∧ R.release μ = some b') ∧
      ∀ κ,
        (¬ Below (finalLow R cm cb) κ → KeptAsT0 T h k st st' cb κ) ∧
        (Below (finalLow R cm cb) κ →
          (st.record cb κ = none → st'.record cb κ = none) ∧
          (∀ e, st'.record cb κ = some e → st.record cb κ = some e))

/-- With no release bound anywhere, T0′ is T0. -/
theorem recordMonotone_of_release_never (h : List (CommittedExecution E C))
    (hnone : ∀ (d : C) cb, R.low d cb = none) (hm : RecordMonotoneReleasing T R h) :
    T.RecordMonotone h := by
  intro k cm st st' hk hv hf cb κ
  have hb : ¬ Below (finalLow R cm cb) κ := by
    rintro ⟨b, hb, -⟩
    simp [finalLow, hnone] at hb
  exact ((hm k cm st st' hk hv hf cb).2.2 κ).1 hb

/-- No re-introduction below the bound: below the final `low`, a commit creates no entry, so a
    released key never gets a new `intent` or `done` (with T2, never runs again). -/
theorem no_entry_created_below (h : List (CommittedExecution E C)) (hm : RecordMonotoneReleasing T R h)
    {k : Nat} {cm st st'} (hk : h[k]? = some cm) (hv : T.viewState cm = some st)
    (hf : T.finalState cm = some st') {cb : Endpoint E} {κ : Key} (hκ : Below (finalLow R cm cb) κ)
    (h0 : st.record cb κ = none) : st'.record cb κ = none :=
  (((hm k cm st st' hk hv hf cb).2.2 κ).2 hκ).1 h0

end Tool

end Entelia.SEL
