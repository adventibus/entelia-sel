/-
  Entelia-SEL — reclaiming the Tool record of closed ends (SEL4 T0″; DRAFT for entelia-formal,
  entelia-sel docs/spec/proposals/tool-record-closed.md, proposed 2026-12-15, NOT approved)

  T0′ (`ToolRelease.lean`) lets an entry go only below its end's release bound, and a bound never
  goes. A caller end whose channel has been closed can never deliver a message again (CEM: a
  closed channel is gone, and its name is never reused). T0″ adds, for such an end only:
  * its settled entries (`done`; never an `intent`, whose effect is not yet known) may be removed;
  * its release bound may be removed;
  * no entry is created for it and no entry of it becomes another.
  For an end never closed, T0″ is T0′ (`releasing_of_never_closed`).
-/

import Entelia.SEL.ToolRelease

namespace Entelia.SEL

open Entelia.Foundation Entelia.Distributed Entelia.CEM Entelia.Core

set_option linter.unusedSectionVars false

variable {E Msg : Type} [DecidableEq E] [DecidableEq Msg]

local notation "C" => MessageMultiset Msg

namespace Tool

variable {S Key Req Res : Type} [LT Key] [LE Key]

/-- The channel of `cb` was closed by one of the commits `0 … k` of `h`. -/
def ClosedBy (h : List (CommittedExecution E C)) (k : Nat) (cb : Endpoint E) : Prop :=
  ∃ (j : Nat) (cmj : CommittedExecution E C) (i : Nat),
    j ≤ k ∧ h[j]? = some cmj ∧ cmj.steps[i]? = some (LocalStep.close cb.channel)

variable (T : Tool E Msg S Key Req Res) (R : Releasing E Msg Key)

/-- An entry that may be reclaimed: its effect is known (`done`), never an `intent`. -/
def Settled (e : Entry Req Res) : Prop := ∀ q, e ≠ .intent q

/-- SEL4 T0″: T0′ for ends whose channel is open; for a closed one, settled entries and the bound
    may go, nothing is created and nothing changes. -/
def RecordMonotoneClosing (h : List (CommittedExecution E C)) : Prop :=
  ∀ (k : Nat) cm st st', h[k]? = some cm → T.viewState cm = some st → T.finalState cm = some st' →
    ∀ cb,
      (¬ ClosedBy h k cb →
        (∀ b, R.low cm.view.data cb = some b → ∃ b', finalLow R cm cb = some b' ∧ b ≤ b') ∧
        (finalLow R cm cb ≠ R.low cm.view.data cb →
          ∃ b' μ, finalLow R cm cb = some b' ∧ ReadsMessage cm cb μ ∧ R.release μ = some b') ∧
        ∀ κ,
          (¬ Below (finalLow R cm cb) κ → KeptAsT0 T h k st st' cb κ) ∧
          (Below (finalLow R cm cb) κ →
            (st.record cb κ = none → st'.record cb κ = none) ∧
            (∀ e, st'.record cb κ = some e → st.record cb κ = some e))) ∧
      (ClosedBy h k cb →
        (finalLow R cm cb = none ∨ finalLow R cm cb = R.low cm.view.data cb) ∧
        ∀ κ,
          (st.record cb κ = none → st'.record cb κ = none) ∧
          (∀ e, st'.record cb κ = some e → st.record cb κ = some e) ∧
          (∀ e, st.record cb κ = some e → st'.record cb κ = none → Settled e))

/-- For an end whose channel no commit up to `k` closed, T0″ gives exactly the T0′ laws. -/
theorem releasing_of_never_closed (h : List (CommittedExecution E C))
    (hm : RecordMonotoneClosing T R h) (hopen : ∀ k cb, ¬ ClosedBy h k cb) :
    RecordMonotoneReleasing T R h := by
  intro k cm st st' hk hv hf cb
  exact (hm k cm st st' hk hv hf cb).1 (hopen k cb)

/-- After its channel is closed, no entry of the end is created: a key of a closed end never gets
    a new `intent` or `done` (with T2, its effect never runs again). -/
theorem no_entry_created_after_close (h : List (CommittedExecution E C))
    (hm : RecordMonotoneClosing T R h) {k : Nat} {cm st st'} (hk : h[k]? = some cm)
    (hv : T.viewState cm = some st) (hf : T.finalState cm = some st') {cb : Endpoint E}
    (hc : ClosedBy h k cb) {κ : Key} (h0 : st.record cb κ = none) : st'.record cb κ = none :=
  (((hm k cm st st' hk hv hf cb).2 hc).2 κ).1 h0

/-- An `intent` of a closed end is never removed: an effect whose outcome is unknown stays
    recorded (T3 can still answer it `uncertain` if its key were ever read again; it cannot be). -/
theorem intent_kept_after_close (h : List (CommittedExecution E C))
    (hm : RecordMonotoneClosing T R h) {k : Nat} {cm st st'} (hk : h[k]? = some cm)
    (hv : T.viewState cm = some st) (hf : T.finalState cm = some st') {cb : Endpoint E}
    (hc : ClosedBy h k cb) {κ : Key} {q : Req} (hi : st.record cb κ = some (.intent q)) :
    st'.record cb κ ≠ none := by
  intro hnone
  exact ((((hm k cm st st' hk hv hf cb).2 hc).2 κ).2.2 _ hi hnone) q rfl

end Tool

end Entelia.SEL
