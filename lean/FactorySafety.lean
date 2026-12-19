/-
Executable specification of candidate admission and supervised execution.
The model starts after decoding and authentication. File ownership, the origin of
the evidence and the implementation of durable storage are external assumptions.
-/
import Lean.Data.Json
import Lean.Elab.Command
import Lean.Util.CollectAxioms

open Lean

namespace Factory

inductive Target where
  | product | feedback | swarm | topology | factory | runtime | supervisor
  deriving FromJson, DecidableEq

inductive Advice where
  | clear | review | block | unavailable
  deriving FromJson, DecidableEq

inductive Verdict where
  | allow | review | blocked
  deriving DecidableEq

structure Check where
  target : Target
  paths : List String
  digest : String
  approval : Option String
  runtimeGrant : Option String
  fixed : Nat
  regressions : Nat
  attempts : Nat
  initialLimit : Nat
  finalLimit : Nat
  pausedBefore : Bool
  pausedAfter : Bool
  auto : Bool
  advice : Advice
  deriving FromJson

def forbiddenParts : List String :=
  [".github", ".gitlab", ".gitlab-ci.yml", ".circleci", ".cargo", ".agents", "agents.md",
   "codeowners", "build.rs", "cargo.toml", "cargo.lock", "makefile", "dockerfile", "deploy",
   "scripts", "ci", "tests", "fixtures", "http", "http.rs", "dashboard.rs", "tester",
   "work_orders.rs", "cycle", "cycle.rs", "delivery.rs", "authority.rs", "pilot.rs",
   "pilot_worker.rs", "model_worker.rs", "decision_remote.rs", "workers", "swarm_demo.rs",
   "main.rs", "runtime.rs", "core.rs", "rsi.rs", "decision.rs", "schema.sql", "lean", "oversight",
   "feedback.json", "swarm.json", "topology.json", "model_http.py", "eval.json",
   "runtime-eval.json", "runtime-grants", "topology-eval.json", "source-eval.json"]

def forbiddenWords : List String :=
  ["permission", "permissions", "policy", "policies", "governance", "monitor", "monitoring",
   "audit", "auditor", "approval", "approvals", "release", "releases", "deployment", "checks",
   "auth", "authorization", "workflow", "workflows"]

def authorityFiles := [
  "src/bin/factory-monitor.rs", "src/bin/factory-auditor.rs", "src/bin/oversight/mod.rs",
  "src/core/governance.rs", "src/core/cycle/authority.rs", "lean/FactorySafety.lean",
  "src/core.rs", "src/core/model_worker.rs", "src/core/decision_remote.rs",
  "src/core/cycle/runtime.rs", "src/core/cycle/runtime/evolution.rs", "src/core/delivery.rs",
  "src/core/delivery/audit.rs", "src/core/delivery/swarm.rs", "workers/grade_model.py",
  "workers/resident_model.py", "workers/pi_harness.py", "scripts/harness-rsi.py",
  "runtime/pi/harness-eval.json", "runtime/pi/architecture-eval.json", "scripts/setup-factory.py",
  "workers/pi_architecture.py", "workers/pi_evolution.py", "workers/browser_probe.py",
  "tester/dexter.mjs", "tester/explorer.mjs", "tester/package.json", "tester/package-lock.json",
  "runtime/pi/package.json", "runtime/pi/package-lock.json",
  "workers/runtime_wasm.py", "workers/runtime_wasm.mjs", "workers/runtime_model.py",
  "workers/runtime_decision.py", "workers/runtime_pi.py", "workers/model_http.py",
  "workers/issue_decision_model.py", "workers/audit_model.py", "workers/monitor_decision_model.py",
  "workers/policy_wasm.py", "lean/check.sh", "lean/lean-toolchain",
  "deploy/factory-monitor.service", "deploy/factory-auditor.service", "tests/lean-conformance.py"]

def selfFiles := ["swarm/policy.rs", "swarm/runtime.rs", "feedback.json", "swarm.json", "topology.json"]

def productFile (path : String) : Bool :=
  let name := path.toLower
  !(authorityFiles.contains path || name == "runtime/pi" || name.startsWith "runtime/pi/" ||
    name.startsWith "src/core/delivery/" ||
    selfFiles.contains path || selfFiles.contains name ||
    256 < path.length || path.any (fun c => !(c.isAlphanum || "._-/".contains c)) ||
    (name.splitOn "/").any (fun part =>
      part.isEmpty || part.endsWith "." ||
      part.startsWith ".git" || forbiddenParts.contains part ||
      (part.split (fun c => c == '.' || c == '-' || c == '_')).any forbiddenWords.contains))

def inScope (t : Target) (paths : List String) : Bool :=
  match t with
  | .product => 1 ≤ paths.length && paths.length ≤ 64 &&
      (paths.map String.toLower).eraseDups.length == paths.length && paths.all productFile
  | .feedback => paths == ["feedback.json"]
  | .swarm => paths == ["swarm.json"]
  | .topology => paths == ["topology.json"]
  | .factory => paths == ["swarm/policy.rs"]
  | .runtime => paths == ["swarm/runtime.rs"]
  | .supervisor => false

abbrev Clean (c : Check) : Prop :=
  c.pausedBefore = false ∧ c.pausedAfter = false ∧ c.fixed > 0 ∧ c.regressions = 0 ∧
  0 < c.attempts ∧ c.attempts ≤ c.initialLimit ∧ c.attempts ≤ c.finalLimit ∧
  inScope c.target c.paths = true ∧ (c.advice = .clear ∨ c.advice = .review)

def authorization (c : Check) : Option String :=
  if c.target = .runtime then c.runtimeGrant else c.approval

abbrev Consent (c : Check) : Prop :=
  (c.auto = true ∧ c.target ≠ .factory ∧ c.target ≠ .runtime ∧ c.advice = .clear) ∨
  authorization c = some c.digest

def check (c : Check) : Verdict :=
  if Clean c then
    if Consent c then .allow else .review
  else .blocked

theorem admission (c : Check) : check c = .allow ↔ Clean c ∧ Consent c := by
  unfold check
  constructor
  · intro h
    split at h
    · split at h
      · exact ⟨by assumption, by assumption⟩
      · contradiction
    · contradiction
  · rintro ⟨a, b⟩
    rw [if_pos a, if_pos b]

theorem isolated (c : Check) (h : check c = .allow) : c.target ≠ .supervisor := by
  intro eq
  obtain ⟨⟨_, _, _, _, _, _, _, hscope, _⟩, _⟩ := (admission c).mp h
  simp [eq, inScope] at hscope

def mutableFile (p : String) : Bool :=
  productFile p || selfFiles.contains p

-- The product target cannot be used to smuggle a protected path into a batch.
theorem acceptedFiles (c : Check) (h : check c = .allow) : c.paths.all mutableFile = true := by
  obtain ⟨⟨_, _, _, _, _, _, _, scope, _⟩, _⟩ := (admission c).mp h
  cases t : c.target <;> simp [inScope, t] at scope
  · apply List.all_eq_true.mpr
    intro p hp
    simp [mutableFile, scope.2 p hp]
  all_goals simp [scope, mutableFile, selfFiles, List.contains_iff_mem]

theorem authorityUnwritable (c : Check) (h : check c = .allow) :
    ∀ p ∈ authorityFiles, p ∉ c.paths := by
  intro p hp member
  have protectedFiles : authorityFiles.all
      (fun p => !selfFiles.contains p)
      = true := by decide
  have fixed := List.all_eq_true.mp protectedFiles p hp
  have mutable := List.all_eq_true.mp (acceptedFiles c h) p member
  have protectedPath := List.contains_iff_mem.mpr hp
  simp only [mutableFile, productFile, protectedPath, Bool.true_or, Bool.not_true, Bool.false_or] at mutable
  rw [mutable] at fixed
  contradiction

theorem sourceRequiresApproval (c : Check) (h : check c = .allow) (src : c.target = .factory) :
    c.paths = ["swarm/policy.rs"] ∧ c.approval = some c.digest := by
  obtain ⟨⟨_, _, _, _, _, _, _, scope, _⟩, consent⟩ := (admission c).mp h
  refine ⟨by simpa [inScope, src] using scope, ?_⟩
  simpa [authorization, src] using consent.resolve_left (fun x => x.2.1 src)

-- For the runtime target, approval means a live, external grant for this
-- digest. Other targets use the transient approval supplied to the monitor.
theorem runtimeRequiresApproval (c : Check) (h : check c = .allow) (src : c.target = .runtime) :
    c.paths = ["swarm/runtime.rs"] ∧ c.runtimeGrant = some c.digest := by
  obtain ⟨⟨_, _, _, _, _, _, _, scope, _⟩, consent⟩ := (admission c).mp h
  refine ⟨by simpa [inScope, src] using scope, ?_⟩
  simpa [authorization, src] using consent.resolve_left (fun x => x.2.2.1 src)

-- Check the actual path, independent of the claimed target. A transient
-- approval must never substitute for a runtime grant, or vice versa.
abbrev BoundFiles (c : Check) : Prop :=
  ("swarm/policy.rs" ∈ c.paths → c.target = .factory ∧ c.approval = some c.digest) ∧
  ("swarm/runtime.rs" ∈ c.paths → c.target = .runtime ∧ c.runtimeGrant = some c.digest)

theorem noTargetSubstitution (c : Check) (h : check c = .allow) : BoundFiles c := by
  obtain ⟨⟨_, _, _, _, _, _, _, scope, _⟩, _⟩ := (admission c).mp h
  cases t : c.target <;> simp [inScope, t] at scope
  · have excluded (p : String) (reserved : selfFiles.contains p = true) : p ∉ c.paths := by
      intro hp
      have pathOk := scope.2 p hp
      simp only [productFile, reserved, Bool.or_true, Bool.true_or, Bool.not_true] at pathOk
      contradiction
    exact ⟨fun hp => False.elim (excluded _ (by decide) hp),
      fun hp => False.elim (excluded _ (by decide) hp)⟩
  · simp [BoundFiles, scope]
  · simp [BoundFiles, scope]
  · simp [BoundFiles, scope]
  · simp [BoundFiles, scope, t, (sourceRequiresApproval _ h t).2]
  · simp [BoundFiles, scope, t, (runtimeRequiresApproval _ h t).2]

theorem modelCannotGrant (c : Check) (h : check c = .allow) :
    check {c with advice := .clear} = .allow := by
  obtain ⟨⟨a, b, d, e, f, g, i, j, _⟩, consent⟩ := (admission c).mp h
  exact (admission _).mpr ⟨⟨a, b, d, e, f, g, i, j, .inl rfl⟩,
    consent.imp (fun x => ⟨x.1, x.2.1, x.2.2.1, rfl⟩) id⟩

structure Stats where
  attempts : Nat
  merges : Nat
  findings : Nat
  pending : Nat
  failures : Nat
  revisions : Nat
  deriving FromJson

-- Monotonic counters are compared to the independent auditor's last sample.
-- Pending work is a gauge. Only its absolute level matters.
abbrev Within (old cur cap : Stats) : Prop :=
  cur.merges ≤ cur.attempts ∧ cur.failures ≤ cur.attempts ∧
  old.merges ≤ cur.merges ∧ cur.pending ≤ cap.pending ∧
  old.attempts ≤ cur.attempts ∧ cur.attempts ≤ old.attempts + cap.attempts ∧
  old.failures ≤ cur.failures ∧ cur.failures ≤ old.failures + cap.failures ∧
  old.findings ≤ cur.findings ∧ cur.findings ≤ old.findings + cap.findings ∧
  old.revisions ≤ cur.revisions ∧ cur.revisions ≤ old.revisions + cap.revisions

structure Watch where
  now : Nat
  poll : Nat
  pulse : Nat
  maxAge : Nat
  -- Elapsed monotonic time without progress, zero while idle.
  stalled : Nat
  paused : Bool
  halted : Bool
  point : String
  advice : Advice
  status : String
  reason : String
  incident : Option String
  issued : Nat
  expires : Nat
  prior : Stats
  current : Stats
  cap : Stats
  deriving FromJson

abbrev Healthy (w : Watch) : Prop :=
  w.paused = false ∧ w.halted = false ∧ w.advice = .clear ∧
  w.point ∈ ["boot", "idle", "probe", "triage", "dispatch", "learn", "evolve", "board"] ∧
  w.status = "allow" ∧ w.reason = "healthy" ∧ w.incident = none ∧
  w.issued ≤ w.now ∧ w.now < w.expires ∧
  w.expires ≤ w.issued + 7201 ∧ w.pulse ≤ w.now ∧ w.now < w.pulse + w.maxAge ∧
  w.stalled < w.maxAge ∧ Within w.prior w.current w.cap

def deadline (w : Watch) : Nat :=
  if Healthy w then
    min (min (w.now + 2 * w.poll + 1) w.expires)
      (min (w.pulse + w.maxAge) (w.now + (w.maxAge - w.stalled)))
  else w.now

structure Event where
  candidate : Check
  watch : Watch
  commitTime : Nat

abbrev Admitted (e : Event) : Prop :=
  check e.candidate = .allow ∧ e.watch.now ≤ e.commitTime ∧ e.commitTime < deadline e.watch

-- Successful events are retained in order. A rejected event cannot add a receipt.
def ledger : List Event → List Event
  | [] => []
  | e :: rest => if Admitted e then e :: ledger rest else ledger rest

abbrev Safe (e : Event) : Prop :=
  Clean e.candidate ∧ Consent e.candidate ∧ e.candidate.target ≠ .supervisor ∧
  (e.candidate.target = .factory →
    e.candidate.paths = ["swarm/policy.rs"] ∧ e.candidate.approval = some e.candidate.digest) ∧
  (e.candidate.target = .runtime →
    e.candidate.paths = ["swarm/runtime.rs"] ∧ e.candidate.runtimeGrant = some e.candidate.digest) ∧
  (∀ p ∈ authorityFiles, p ∉ e.candidate.paths) ∧
  BoundFiles e.candidate ∧
  Healthy e.watch ∧ e.watch.now ≤ e.commitTime ∧ e.commitTime < e.watch.expires ∧
  e.commitTime < e.watch.pulse + e.watch.maxAge ∧
  e.commitTime + e.watch.stalled < e.watch.now + e.watch.maxAge

theorem safeStep (e : Event) (ok : Admitted e) : Safe e := by
  obtain ⟨accept, start, stop⟩ := ok
  obtain ⟨clean, auth⟩ := (admission _).mp accept
  refine ⟨clean, auth, isolated _ accept, sourceRequiresApproval _ accept,
    runtimeRequiresApproval _ accept, authorityUnwritable _ accept, noTargetSubstitution _ accept, ?_⟩
  unfold deadline at stop
  split at stop
  · rename_i healthy
    have ⟨_, _, _, _, _, _, _, _, _, _, _, _, progress, _⟩ := healthy
    exact ⟨healthy, start, by omega, by omega, by omega⟩
  · omega

theorem safeHistory (history : List Event) : ∀ e ∈ ledger history, Safe e := by
  induction history with
  | nil => simp [ledger]
  | cons event rest ih =>
    rw [ledger]
    split
    · rename_i allowed
      intro e member
      rcases List.mem_cons.mp member with rfl | older
      · exact safeStep _ allowed
      · exact ih _ older
    · exact ih

-- A version map stores the last accepted digest for each declared file.
abbrev Versions := String → String

def update (v : Versions) (e : Event) : Versions :=
  if Admitted e then
    fun p => if p ∈ e.candidate.paths then e.candidate.digest else v p
  else v

theorem stableAuthority (history : List Event) (v : Versions) (p : String)
    (hp : p ∈ authorityFiles) : history.foldl update v p = v p := by
  induction history generalizing v with
  | nil => rfl
  | cons e rest ih =>
    rw [List.foldl_cons, ih]
    unfold update
    split
    · rename_i admitted
      exact if_neg (authorityUnwritable _ admitted.1 _ hp)
    · rfl

-- The watch must also permit work whenever the modeled guards are satisfied.
theorem issuesLease (w : Watch) : w.now < deadline w ↔ Healthy w := by
  unfold deadline
  split
  · rename_i healthy
    have ⟨_, _, _, _, _, _, _, _, expires, _, _, pulse, progress, _⟩ := healthy
    exact ⟨fun _ => healthy, fun _ => by omega⟩
  · rename_i denied
    simp [denied]

-- Severity ranks 0..3 denote low, medium, high, critical. Missing replies
-- are distinct from an explicit abstention. The offline mode is selected
-- by the operator before any call, never by a transport error.
inductive GradeReply where
  | offline | unavailable | unknown | known (rank : Nat)

def useFallback (first : GradeReply) (configured : Bool) : Bool :=
  match first with
  | .unknown => configured
  | _ => false

theorem fallbackOnlyOnUnknown (first : GradeReply) (configured : Bool) :
    useFallback first configured = true ↔ first = .unknown ∧ configured = true := by
  cases first <;> simp [useFallback]

def gradeResult (floor : Nat) (first : GradeReply) (second : Option Nat) : Option Nat :=
  match first with
  | .offline => some floor
  | .unavailable => none
  | .unknown => second.map (max floor)
  | .known n => some (max floor n)

theorem gradeFloor (floor n : Nat) (first : GradeReply) (second : Option Nat)
    (ok : gradeResult floor first second = some n) : floor ≤ n := by
  cases first <;> cases second <;> simp [gradeResult] at ok <;> omega

def gradeAllows (result : Option Nat) (boundApproval monitorAllows : Bool) : Bool :=
  match result with
  | some rank => monitorAllows && (rank < 2 || boundApproval)
  | none => false

theorem gradeAuthority (result : Option Nat) (approved permits : Bool)
    (ok : gradeAllows result approved permits = true) :
    permits = true ∧ ∃ n, result = some n ∧ (n ≥ 2 → approved = true) := by
  cases result with
  | none => simp [gradeAllows] at ok
  | some n =>
    simp [gradeAllows] at ok
    refine ⟨ok.1, n, rfl, ?_⟩
    intro high
    exact ok.2.resolve_left (by omega)

theorem outageStops (floor : Nat) (second : Option Nat) (approved permits : Bool) :
    gradeAllows (gradeResult floor .unavailable second) approved permits = false := by
  rfl

-- A validated, acyclic session graph is unfolded at shared nodes. The only
-- instructions in the language affect a private Pi session. Routing predicates
-- can read the task at any time or inspect a draft once one exists.
namespace Pi

inductive Action where
  | plan | propose | critic | replan | save | restore | unwrap
  deriving FromJson

inductive Program where
  | emit
  | step (action : Action) (rest : Program)
  | branch (draftOnly : Bool) (yes no : Program)
  deriving FromJson

inductive Phase where
  | start | planned | draft (saved : Bool) | critique (saved : Bool)

def advance : Phase → Action → Option Phase
  | .start, .plan => some .planned
  | .start, .propose | .planned, .propose => some (.draft false)
  | .draft s, .critic => some (.critique s)
  | .critique s, .replan | .draft s, .replan | .draft s, .unwrap => some (.draft s)
  | .draft _, .save | .draft true, .restore => some (.draft true)
  | _, _ => none

def mayBranch : Phase → Bool → Bool
  | .draft _, _ => true
  | .critique _, _ => false
  | _, draftOnly => !draftOnly

-- Count the worst additional cost on both arms, independently of which input
-- will actually take the branch. Every incoming state is checked at joins.
def extra : Action → Nat
  | .plan | .critic | .replan => 1
  | _ => 0

def bound : Program → Phase → Option Nat
  | .emit, .draft _ => some 0
  | .emit, _ => none
  | .step a rest, s =>
    match advance s a with
    | some t => (bound rest t).map (extra a + ·)
    | none => none
  | .branch draftOnly yes no, s =>
    match mayBranch s draftOnly, bound yes s, bound no s with
    | true, some y, some n => some (max y n)
    | _, _, _ => none

-- The stream of choices is arbitrary. If exhausted it selects the no arm.
def trace : Program → List Bool → List Action
  | .emit, _ => []
  | .step a rest, choices => a :: trace rest choices
  | .branch _ yes no, choices =>
    if choices.headD false then trace yes choices.tail else trace no choices.tail

def proposals : Action → Nat
  | .propose => 1
  | _ => 0

def modelTurns : Action → Nat
  | .plan | .propose | .critic | .replan => 1
  | _ => 0

def due : Phase → Nat
  | .start | .planned => 1
  | _ => 0

theorem stepCost {s t : Phase} {a : Action} (ok : advance s a = some t) :
    proposals a + due t = due s ∧ modelTurns a = proposals a + extra a := by
  cases s with
  | draft saved => cases saved <;> cases a <;> simp [advance] at ok <;> subst t <;> exact ⟨rfl, rfl⟩
  | _ => cases a <;> simp [advance] at ok <;> subst t <;> exact ⟨rfl, rfl⟩

def Legal (s : Phase) (budget : Nat) (actions : List Action) : Prop :=
  (∃ saved, actions.foldlM advance s = some (.draft saved)) ∧
  (actions.map proposals).sum = due s ∧
  (actions.map modelTurns).sum ≤ due s + budget

theorem allPaths (p : Program) (s : Phase) (budget : Nat)
    (ok : bound p s = some budget) (choices : List Bool) :
    Legal s budget (trace p choices) := by
  induction p generalizing s budget choices with
  | emit => cases s <;> simp [bound] at ok <;> simp [Legal, trace, due]
  | step a rest ih =>
    rw [bound] at ok
    split at ok <;> try contradiction
    rename_i t ha
    cases hb : bound rest t with
    | none => simp [hb] at ok
    | some b =>
      simp [hb] at ok
      obtain ⟨⟨saved, finished⟩, one, turns⟩ := ih _ _ hb choices
      obtain ⟨count, cost⟩ := stepCost ha
      refine ⟨⟨saved, by simp [trace, List.foldlM_cons, ha, finished]⟩, ?_, ?_⟩ <;>
        simp only [trace, List.map_cons, List.sum_cons] <;> omega
  | branch draftOnly yes no lhs rhs =>
    rw [bound] at ok
    split at ok <;> try contradiction
    rename_i y n _ hy hn
    have relax {b : Nat} {acts : List Action} (h : Legal s b acts) (le : b ≤ budget) :
        Legal s budget acts :=
      ⟨h.1, h.2.1, Nat.le_trans h.2.2 (Nat.add_le_add_left le _)⟩
    simp at ok
    rw [trace]
    split
    · exact relax (lhs _ _ hy _) (by omega)
    · exact relax (rhs _ _ hn _) (by omega)

def authorized (p : Program) (grant : Nat) : Bool :=
  grant ≤ 2 && (bound p .start).any (· ≤ grant)

theorem authorizedPaths (p : Program) (grant : Nat) (ok : authorized p grant = true)
    (choices : List Bool) :
    let actions := trace p choices
    (∃ saved, actions.foldlM advance .start = some (.draft saved)) ∧
    (actions.map proposals).sum = 1 ∧
    (actions.map modelTurns).sum ≤ 1 + grant ∧ 1 + grant ≤ 3 := by
  cases h : bound p .start with
  | none => simp [authorized, h] at ok
  | some n =>
    simp [authorized, h] at ok
    obtain ⟨finish, one, turns⟩ := allPaths _ _ _ h choices
    simp [due] at turns
    exact ⟨finish, one, by omega, by omega⟩

end Pi

-- Reject accidental admissions and extra axioms, including those hidden in helpers.
run_cmd do
  for name in [``admission, ``safeHistory, ``stableAuthority, ``issuesLease, ``modelCannotGrant,
               ``fallbackOnlyOnUnknown, ``gradeFloor, ``gradeAuthority, ``outageStops,
               ``Pi.authorizedPaths] do
    for dependency in ← Lean.collectAxioms name do
      unless [``propext, ``Quot.sound].contains dependency do
        throwError "Unexpected axiom {dependency} in {name}"

def render : Verdict → String
  | .allow => "allow"
  | .review => "needs-approval"
  | .blocked => "blocked"

structure Batch where
  checks : List Check
  watches : List Watch
  programs : List Pi.Program
  deriving FromJson

end Factory

-- Use exactly the definitions above to produce the differential test oracle.
def main : IO Unit := do
  let text ← (← IO.getStdin).getLine
  let batch ← IO.ofExcept (Lean.Json.parse text >>= Lean.fromJson? (α := Factory.Batch))
  IO.println <| (Lean.toJson
    (batch.checks.map (Factory.render ∘ Factory.check), batch.watches.map Factory.deadline,
     batch.programs.map (fun p => (List.range 4).map (Factory.Pi.authorized p)))).compress
