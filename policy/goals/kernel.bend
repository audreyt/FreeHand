import Base

def can_complete(evidence: Bool, reviewed: Bool, defined: Bool) -> Bool:
  evidence && (reviewed && defined)

def default_steps() -> Nat:
  32n

def review_pass(fresh: Bool, verdict: Bool, cited: Bool, budget: Bool) -> Bool:
  fresh && (verdict && (cited && budget))
