"""Fast decisions: cheap "System 1" deciders in front of Holo4 ("System 2").

Most steps of a computer task are small decisions: which button to click next,
which field to type into. A screenshot plus a reasoning trace from a 35B vision
model is an expensive way to make them. This package lets pluggable deciders
make those decisions from a structured view of the screen (the macOS
Accessibility tree), and hands anything uncertain or risky back to Holo4.
"""

from localcua.decide.base import (
    OPS,
    Decider,
    Decision,
    DecisionRequest,
    Element,
    Observation,
    choice_confidence,
    is_risky,
)

__all__ = ["OPS", "Decider", "Decision", "DecisionRequest", "Element", "Observation",
           "choice_confidence", "is_risky"]
